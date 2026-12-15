#!/usr/bin/env python3
"""
Context Manager - Intelligent session knowledge extraction and chaining.

Solves the problem of:
1. Bloated sessions causing performance issues
2. Lost context requiring re-explanation
3. Repeated mistakes due to forgotten learnings

Architecture:
- Extract key decisions, fixes, and learnings from sessions
- Store in searchable knowledge base
- Chain sessions with compressed context
- Auto-inject relevant context into new sessions
"""

import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import hashlib

# Paths
CLAUDE_DIR = Path.home() / ".claude"
PROJECT_DIR = Path.home() / "projects/claude-session-manager"
KNOWLEDGE_DB = PROJECT_DIR / "knowledge.db"
CONTEXT_DIR = PROJECT_DIR / "context-chains"

# Ollama config for LLM-based extraction (graceful fallback if unavailable).
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_EXTRACT_MODEL = os.environ.get("OLLAMA_EXTRACT_MODEL", "numind/nuextract3:Q4_K_M")
# 2026-12-15 (owner): no fallback by default. The qwen3-4b fallback loaded ~8 GB
# every time nuextract hit the timeout; nuextract now gets enough time instead.
# Re-enable with OLLAMA_EXTRACT_FALLBACK=qwen3:4b-instruct-2507-q4_K_M
OLLAMA_EXTRACT_FALLBACK = os.environ.get("OLLAMA_EXTRACT_FALLBACK", "")
# Per-call timeout (s). CPU-pinned nuextract needed >120s on a full chunk.
OLLAMA_EXTRACT_TIMEOUT = int(os.environ.get("OLLAMA_EXTRACT_TIMEOUT", "600"))
# Chunk size (chars) per model call, measured AFTER noise stripping. Every chunk
# goes to the model; nothing is dropped (the old code sent only the LAST 10,000).
# Benchmarked 2026-12-15 on cleaned text (GPU): 6k=91s/noisy+misread options as
# decisions, 9k=71s/some false items, 12k=48s/most accurate, 18k=33s/drops most
# items. 12,000 is the accuracy/efficiency point.
OLLAMA_EXTRACT_CHUNK = int(os.environ.get("OLLAMA_EXTRACT_CHUNK", "12000"))
# Primary stays warm across a batch (calls are seconds apart) then unloads after
# this idle window; the fallback ALWAYS uses "0" (unload instantly after firing)
# so it never lingers co-resident with the primary and inflates VRAM.
OLLAMA_PRIMARY_KEEP_ALIVE = os.environ.get("OLLAMA_PRIMARY_KEEP_ALIVE", "2m")


def init_knowledge_db(db_path: Path) -> sqlite3.Connection:
    """Initialize the knowledge database."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    # Knowledge entries - distilled learnings from sessions
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS knowledge (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            project TEXT,
            category TEXT,
            title TEXT,
            content TEXT,
            keywords TEXT,
            importance INTEGER DEFAULT 5,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            last_accessed TEXT,
            access_count INTEGER DEFAULT 0
        )
    """)

    # Decisions - specific choices made and why
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            project TEXT,
            decision TEXT,
            reasoning TEXT,
            alternatives TEXT,
            outcome TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Fixes - problems solved and solutions
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS fixes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            project TEXT,
            problem TEXT,
            root_cause TEXT,
            solution TEXT,
            prevention TEXT,
            files_affected TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Session chains - linking sessions with context
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS session_chains (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chain_id TEXT,
            session_id TEXT,
            sequence_num INTEGER,
            context_summary TEXT,
            handoff_notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Context snapshots - compressed session state
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS context_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT UNIQUE,
            project TEXT,
            summary TEXT,
            active_files TEXT,
            recent_changes TEXT,
            open_issues TEXT,
            next_steps TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Create indexes
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_project ON knowledge(project)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_keywords ON knowledge(keywords)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fixes_project ON fixes(project)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_decisions_project ON decisions(project)")

    # 2026-12-05 INCREMENTAL EXTRACTION (owner: "fix it so it isn't chewing
    # through the already processed sections of the files"): JSONL session
    # files are append-only, so a byte-offset checkpoint per session lets each
    # pass process ONLY newly appended lines. Kills the 30-min full-file
    # re-parse + re-LLM of active sessions (the 15-core nuextract grind).
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS session_progress (
            session_id TEXT PRIMARY KEY,
            processed_bytes INTEGER NOT NULL DEFAULT 0,
            file_size INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT
        )
    """)
    # content-hash columns + unique indexes turn fixes/decisions inserts into
    # idempotent INSERT OR IGNORE (replaces the DELETE-everything pattern that
    # forced full re-extraction to avoid duplicates).
    for tbl in ('fixes', 'decisions'):
        _ensure_column(conn, tbl, 'content_hash', 'TEXT')
        cursor.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS ux_{tbl}_hash ON {tbl}(session_id, content_hash)")

    # Lightweight additive migrations: older knowledge.db files predate some
    # columns. Add them if missing so INSERTs below don't fail.
    _ensure_column(conn, 'context_snapshots', 'done', 'TEXT')

    conn.commit()
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str):
    """Add a column to a table if it does not already exist (additive only)."""
    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({table})")
    existing = {row[1] for row in cur.fetchall()}
    if column not in existing:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        conn.commit()



# --- 2026-12-15 MERGE QUALITY (owner: "make the merge fixes") ---------------
# Graded against a known session, the per-chunk merge kept: the same fix twice
# in different words, a stale value beside its later correction (9,000 vs
# 12,000-char chunks), causes that just restate the problem, trivia ("re-ran
# the script"), and figures paired with the wrong ID (139000 credited with
# 138992's 3,004/3,000). These helpers are shared by the merge in
# LLMExtractor.extract and the supersede step in store_knowledge.
_STOP = set("""a an the is was were be been being am are to of in on for with at by from
as it its this that these those and or but if then than so not no into onto via per
we i you he she they them our your their my me us do does did done has have had
will would can could should may might must shall up out over under just also only
now new all any each every some more most less very when while during after before
because since until about again""".split())


def _toks(text: str) -> set:
    return {(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
            for w in re.findall(r"[a-z0-9][a-z0-9_.\-]*", (text or "").lower())
            if w not in _STOP and len(w) > 1}


def _overlap(a: str, b: str) -> float:
    """Overlap coefficient of content words (|A&B| / min(|A|,|B|)); robust to
    one phrasing being much shorter than the other."""
    ta, tb = _toks(a), _toks(b)
    if len(ta) < 2 or len(tb) < 2:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def _same_text(a: str, b: str) -> bool:
    """True when b only restates a (the 'cause' that repeats the problem)."""
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    if not a or not b:
        return False
    return (a in b or b in a or
            __import__("difflib").SequenceMatcher(None, a, b).ratio() > 0.75 or
            _overlap(a, b) >= 0.8)


_SPECIFIC = re.compile(r"\d|[A-Za-z]+[_./\\][A-Za-z0-9]|[a-z][A-Z]|\b[A-Z]{2,}\b|['\"`]")
_GENERIC_ACT = re.compile(r"^\s*(re-?ran|re-?running|re-?run|retri(ed|ng)|tr(ied|y) again|"
                          r"fix(ed)?( the)? (it|bug|error|issue|script|build error)|"
                          r"clear(ed)? (it|them)( safely)?|checked|investigat)", re.I)


def _trivial(item_text: str, action: str) -> bool:
    """Generic, unspecific housekeeping ('Re-running the script')."""
    return bool(_GENERIC_ACT.search(action or "")) and not _SPECIFIC.search(item_text or "")


def _nums(text: str) -> list:
    return [n.replace(",", "") for n in re.findall(r"\d[\d,]{3,}", text or "")
            if len(n.replace(",", "")) >= 4]


def _figures_grounded(item_text: str, chunk: str, window: int = 300) -> bool:
    """Every 4+ digit figure in the item must appear in its source chunk, and
    when an item pairs 2+ figures (an ID with a result) they must sit within
    `window` chars of each other there - catches cross-entity mix-ups."""
    ns = list(dict.fromkeys(_nums(item_text)))
    if not ns:
        return True
    flat = chunk.replace(",", "")
    pos = {}
    for n in ns:
        hits = [m.start() for m in re.finditer(r"(?<!\d)%s(?!\d)" % re.escape(n), flat)]
        if not hits:
            return False
        pos[n] = hits
    if len(ns) < 2:
        return True
    anchor, rest = ns[0], ns[1:]
    for p in pos[anchor]:
        if all(any(abs(q - p) <= window for q in pos[n]) for n in rest):
            return True
    return False


def _fix_key(f: dict) -> str:
    return f"{f.get('problem', '')} {f.get('solution', '')}"


def _dec_key(d: dict) -> str:
    return d.get("decision", "") or ""


def clean_items(items: list, kind: str, chunk: str = "") -> list:
    """Normalize + filter one chunk's fixes/decisions (kind 'fix'|'decision')."""
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        it = {k: (v.strip() if isinstance(v, str) else v) for k, v in it.items()}
        if kind == "fix":
            p, c, sol = it.get("problem", ""), it.get("root_cause", ""), it.get("solution", "")
            if not sol:
                continue
            if c and (_same_text(p, c) or _same_text(sol, c)):
                it["root_cause"] = ""          # cause restating the problem/fix
            if p and len(_toks(sol) - _toks(p)) <= 1:
                continue                        # "X failure -> X fix": no content
            if _trivial(_fix_key(it), sol):
                continue
            text = " ".join(str(it.get(k) or "") for k in ("problem", "root_cause", "solution"))
        else:
            d, r = it.get("decision", ""), it.get("reasoning", "")
            if not d:
                continue
            if r and _same_text(d, r):
                it["reasoning"] = ""
            if _trivial(d, d):
                continue
            text = f"{d} {it.get('reasoning') or ''}"
        if chunk and not _figures_grounded(text, chunk):
            continue
        out.append(it)
    return out


def merge_latest(items: list, kind: str) -> list:
    """Collapse near-duplicates; the LATER item wins (a later chunk/run
    supersedes an earlier value) and takes the later position."""
    key = _fix_key if kind == "fix" else _dec_key
    out = []
    for it in items:
        out = [o for o in out if _overlap(key(o), key(it)) < 0.6]
        out.append(it)
    return out


class LLMExtractor:
    """LLM enrichment of session knowledge via a local Ollama model.

    Uses /api/chat with grammar-constrained JSON (EXTRACT_SCHEMA) so output is
    reliably parseable for any model. A gate falls back to a second model on any
    parse failure / empty response, and finally returns None (graceful) if both
    fail - callers then keep the task-parsed signals and write no garbage.
    """

    # JSON schema used for Ollama `format` (grammar-constrained decoding) to
    # guarantee valid JSON regardless of model quirks.
    EXTRACT_SCHEMA = {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            # 2026-12-15: maxItems stops runaway lists (115 "open issues" from
            # 36k chars); required sub-fields stop empty {files_affected}-only
            # fixes and empty decisions.
            "open_issues": {"type": "array", "maxItems": 8, "items": {"type": "string"}},
            "fixes": {"type": "array", "maxItems": 8, "items": {"type": "object", "properties": {
                "problem": {"type": "string"}, "root_cause": {"type": "string"},
                "solution": {"type": "string"}, "files_affected": {"type": "string"}},
                "required": ["problem", "solution"]}},
            "decisions": {"type": "array", "maxItems": 8, "items": {"type": "object", "properties": {
                "decision": {"type": "string"}, "reasoning": {"type": "string"}},
                "required": ["decision"]}},
        },
        "required": ["summary", "fixes", "decisions"],
    }

    SYS_INSTRUCTION = (
        "You are a structured work-log extractor. Fill the JSON schema from the "
        "session transcript. Be TERSE: 'summary' is ONE sentence (max ~25 words) "
        "with no preamble and no 'The user/session...' framing. Each fix/decision "
        "field is a short clause (max ~15 words); omit root_cause/reasoning if not "
        "clearly stated. 'open_issues' are short phrases. Include only items "
        "supported by the transcript; never invent. Prefer fewer, high-signal "
        "entries over many low-value ones."
    )

    def __init__(self, model: str = OLLAMA_EXTRACT_MODEL,
                 fallback: str = OLLAMA_EXTRACT_FALLBACK,
                 url: str = OLLAMA_URL, timeout: int = OLLAMA_EXTRACT_TIMEOUT):
        self.model = model
        self.fallback = fallback
        self.url = url
        self.timeout = timeout

    def available(self) -> bool:
        try:
            req = urllib.request.Request(f"{self.url}/api/tags", method="GET")
            urllib.request.urlopen(req, timeout=4).read()
            return True
        except Exception:
            return False

    def _chat(self, model: str, transcript: str, keep_alive: str = "2m") -> Optional[Dict]:
        """One constrained-generation attempt; returns parsed dict or None."""
        body = json.dumps({
            "model": model,
            "format": self.EXTRACT_SCHEMA,
            "stream": False,
            # 2026-12-15: nuextract3 "thinks" by default; on some chunks it spent
            # the whole num_predict budget thinking and returned EMPTY content
            # (session 3e3d8954 chunk 2). Off: 817 vs 1,484 tokens, 37s vs 127s.
            "think": False,
            "keep_alive": keep_alive,
            # 2026-10-21: extraction pinned to CPU by default (num_gpu=0).
            # GPU bursts from this every-30-min cron were causing USB mouse
            # jank on the workstation (GPU power/PCIe transients). 30-core
            # CPU chews a 3GB Q4 fine; background job so speed is irrelevant.
            # Restore GPU: OLLAMA_EXTRACT_NUM_GPU=99
            # num_predict: safety stop for runaway output (normal ~1,100 tokens).
            "options": {"temperature": 0.2, "num_ctx": 8192, "num_predict": 3000,
                        "num_gpu": int(os.environ.get("OLLAMA_EXTRACT_NUM_GPU", "0"))},
            "messages": [
                {"role": "system", "content": self.SYS_INSTRUCTION},
                {"role": "user", "content":
                    f"Transcript:\n\"\"\"\n{transcript}\n\"\"\"\nReturn the JSON now."},
            ],
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.url}/api/chat", data=body,
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = (data.get("message") or {}).get("content", "")
        # Strip any stray reasoning traces before extracting JSON.
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL)
        match = re.search(r"\{.*\}", content, re.DOTALL)
        if not match:
            return None
        try:
            return json.loads(match.group(0))
        except Exception:
            return None

    # Injected harness noise: auto-recall hook blocks, environment notices and
    # system reminders. ~60% of a busy session's text; never real work.
    _NOISE_HDR = re.compile(r"^(UserPromptSubmit hook additional context:|Unified-brain auto-recall"
                            r"|Documents & memory:|Knowledge-graph facts|# Environment update)")
    _NOISE_ITEM = re.compile(r"^\s*- (\[(memory|vault|ai-memory|code|intel|graph:[^\]]*|person|ai-stack)\]"
                             r"|Primary working directory:)")

    @classmethod
    def clean(cls, text: str) -> str:
        out, skipping = [], False
        for line in text.splitlines():
            if cls._NOISE_HDR.match(line):
                skipping = True
                continue
            if skipping and (cls._NOISE_ITEM.match(line) or not line.strip()):
                continue
            skipping = False
            out.append(line)
        return re.sub(r"<system-reminder>.*?</system-reminder>", "", "\n".join(out), flags=re.S)

    @staticmethod
    def _chunks(text: str, size: int):
        """Split on line boundaries into pieces of at most ~size chars."""
        out, cur, n = [], [], 0
        for line in text.splitlines():
            while len(line) > size:          # one giant line: hard-split it
                if cur:
                    out.append("\n".join(cur)); cur, n = [], 0
                out.append(line[:size]); line = line[size:]
            if n + len(line) + 1 > size and cur:
                out.append("\n".join(cur)); cur, n = [], 0
            cur.append(line); n += len(line) + 1
        if cur:
            out.append("\n".join(cur))
        return [c for c in out if c.strip()]

    def _one(self, chunk: str) -> Optional[Dict]:
        # The primary gets 2 attempts: at temperature 0.2 it occasionally emits
        # invalid JSON on a chunk that parses fine on a re-run (2026-12-15), and
        # one bad chunk would otherwise fail the whole session.
        for mdl, keep_alive in ((self.model, OLLAMA_PRIMARY_KEEP_ALIVE),
                                (self.model, OLLAMA_PRIMARY_KEEP_ALIVE),
                                (self.fallback, "0")):
            if not mdl:
                continue
            try:
                parsed = self._chat(mdl, chunk, keep_alive=keep_alive)
            except Exception as e:  # noqa: BLE001
                print(f"  extract: {mdl} failed on {len(chunk)} chars: {str(e)[:80]}")
                parsed = None
            if isinstance(parsed, dict) and parsed:
                return parsed
        return None

    def extract(self, transcript: str) -> Optional[Dict]:
        """Run EVERY chunk of the new text through the model and merge.

        Returns the merged dict, None for empty input. Raises RuntimeError if
        any chunk fails, so the caller does NOT advance the byte checkpoint and
        the same text is retried next run instead of being silently skipped.
        """
        if not transcript or not transcript.strip():
            return None
        merged = {"summary": "", "fixes": [], "decisions": [], "open_issues": []}
        sums = []
        transcript = self.clean(transcript)
        if not transcript.strip():
            return None
        for chunk in self._chunks(transcript, OLLAMA_EXTRACT_CHUNK):
            r = self._one(chunk)
            if r is None:
                raise RuntimeError("LLM extraction failed on a chunk; checkpoint held for retry")
            if (r.get("summary") or "").strip():
                sums.append(r["summary"].strip())
            # filter + ground each item against ITS chunk, then merge
            merged["fixes"].extend(clean_items(r.get("fixes"), "fix", chunk))
            merged["decisions"].extend(clean_items(r.get("decisions"), "decision", chunk))
            merged["open_issues"].extend(r.get("open_issues") or [])
        merged["fixes"] = merge_latest(merged["fixes"], "fix")
        merged["decisions"] = merge_latest(merged["decisions"], "decision")
        merged["open_issues"] = list(dict.fromkeys(
            str(o).strip() for o in merged["open_issues"] if str(o).strip()))
        merged["summary"] = " ".join(sums[-3:])
        return merged


class KnowledgeExtractor:
    """Extract structured knowledge from session conversations."""

    # Patterns to identify important content
    FIX_PATTERNS = [
        r'(?:fixed|resolved|solved)\s+(?:the\s+)?(.+?)(?:by|with|using)\s+(.+)',
        r'(?:the\s+)?(?:issue|problem|bug)\s+was\s+(.+)',
        r'root\s+cause[:\s]+(.+)',
        r'solution[:\s]+(.+)',
    ]

    DECISION_PATTERNS = [
        r'(?:decided|chose|selected|went with)\s+(.+?)(?:because|since|due to)\s+(.+)',
        r'(?:using|chose)\s+(.+?)\s+(?:instead of|over|rather than)\s+(.+)',
    ]

    LEARNING_PATTERNS = [
        r'(?:learned|discovered|found out|realized)\s+(?:that\s+)?(.+)',
        r'(?:important|note|remember)[:\s]+(.+)',
        r'(?:always|never|must|should)\s+(.+)',
    ]

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def extract_from_session(self, session_file: Path, project: str = 'general') -> Dict:
        """Extract knowledge from a session file — INCREMENTALLY.

        2026-12-05: processes only bytes appended since the last pass
        (session JSONL files are append-only). Unchanged files return
        {'_unchanged': True} without touching the LLM at all; the regex
        pass and the nuextract call see only new lines. The byte offset
        advances to the last complete newline so a partially-written
        final line is picked up on the next pass.
        """
        # ---- incremental gate ----
        try:
            file_size = session_file.stat().st_size
        except OSError:
            return {'_unchanged': True}
        prow = self.conn.execute(
            "SELECT processed_bytes FROM session_progress WHERE session_id = ?",
            (session_file.stem,)).fetchone()
        processed_bytes = prow[0] if prow else 0
        if file_size <= processed_bytes:
            # nothing new (or truncated/rotated file - treat smaller files as
            # fully processed to avoid re-chewing; a rotated file gets a new
            # session id anyway)
            if prow and file_size < processed_bytes:
                self.conn.execute(
                    "UPDATE session_progress SET processed_bytes=?, file_size=? WHERE session_id=?",
                    (file_size, file_size, session_file.stem))
                self.conn.commit()
            return {'_unchanged': True}

        # read ONLY the new bytes; keep complete lines (the final partial
        # line stays unprocessed until the writer finishes it)
        with open(session_file, 'rb') as f:
            f.seek(processed_bytes)
            new_raw = f.read(file_size - processed_bytes)
        last_nl = new_raw.rfind(b'\n')
        if last_nl < 0:
            return {'_unchanged': True}  # no complete new line yet
        new_bytes = processed_bytes + last_nl + 1
        new_text = new_raw[:last_nl + 1].decode('utf-8', errors='replace')

        results = {
            'fixes': [],
            'decisions': [],
            'learnings': [],
            'files_touched': set(),
            'summary': '',
            # Objective done / not-done / blocked signals parsed from the
            # harness task tools (TaskCreate / TaskUpdate). These are far
            # higher quality than the regex fragments below.
            'done': [],        # TaskUpdate -> status=completed
            'next_steps': [],  # TaskCreate + TaskUpdate -> pending/in_progress
            'blocked': [],     # TaskUpdate -> status=blocked
            'open_issues': '',
            # LLM-enriched structured fields (populated by LLMExtractor).
            'llm_summary': '',
            'llm_open_issues': [],
            'fixes_structured': [],      # [{problem, root_cause, solution, files_affected}]
            'decisions_structured': [],  # [{decision, reasoning}]
        }

        messages = []
        summaries = []

        # taskId -> subject map. TaskCreate returns the assigned numeric id in
        # its tool_result ("Task #N created successfully: <subject>"); we
        # correlate via tool_use_id. TaskUpdate almost always carries only
        # {taskId, status}, so without this map completed tasks would have no
        # label and the daily "done" list would be empty.
        task_map: Dict[str, str] = {}
        pending_creates: Dict[str, str] = {}  # tool_use_id -> subject

        for line in new_text.splitlines():
                try:
                    data = json.loads(line.strip())
                    msg_type = data.get('type')

                    if msg_type == 'summary':
                        summaries.append(data.get('summary', ''))

                    elif msg_type == 'assistant':
                        msg = data.get('message', {})
                        if isinstance(msg, dict):
                            content = msg.get('content', [])
                            if isinstance(content, list):
                                for c in content:
                                    if isinstance(c, dict):
                                        if c.get('type') == 'text':
                                            messages.append(c.get('text', ''))
                                        elif c.get('type') == 'tool_use':
                                            tool_input = c.get('input', {}) or {}
                                            tool_name = c.get('name', '')

                                            # Track files being edited
                                            if 'file_path' in tool_input:
                                                results['files_touched'].add(tool_input['file_path'])

                                            # Track task completion (objective done /
                                            # not-done / blocked signal from the harness
                                            # task tools - this is what feeds the daily
                                            # activity log).
                                            if tool_name == 'TaskUpdate':
                                                status = (tool_input.get('status') or '').lower()
                                                task_id = str(tool_input.get('taskId') or '')
                                                label = (tool_input.get('subject')
                                                         or tool_input.get('activeForm')
                                                         or tool_input.get('description') or '').strip()
                                                # Enrich the map when a subject is present
                                                if label and task_id:
                                                    task_map[task_id] = label
                                                # Resolve bare {taskId, status} updates
                                                if not label and task_id and task_id in task_map:
                                                    label = task_map[task_id]
                                                if label:
                                                    if status == 'completed':
                                                        results['done'].append(label)
                                                    elif status == 'blocked':
                                                        results['blocked'].append(label)
                                                    elif status in ('pending', 'in_progress'):
                                                        results['next_steps'].append(f"[{status}] {label}")
                                            elif tool_name == 'TaskCreate':
                                                label = (tool_input.get('subject')
                                                         or tool_input.get('activeForm') or '').strip()
                                                if label:
                                                    toolu_id = c.get('id')
                                                    if toolu_id:
                                                        pending_creates[toolu_id] = label
                                                    results['next_steps'].append(f"[pending] {label}")

                    elif msg_type == 'user':
                        # Resolve TaskCreate results to populate task_map.
                        msg = data.get('message', {})
                        if isinstance(msg, dict):
                            content = msg.get('content', [])
                            if isinstance(content, list):
                                for c in content:
                                    if isinstance(c, dict) and c.get('type') == 'tool_result':
                                        toolu_id = c.get('tool_use_id')
                                        if toolu_id in pending_creates:
                                            raw = c.get('content', '')
                                            txt = raw if isinstance(raw, str) else json.dumps(raw)
                                            m = re.search(r'Task #(\d+)', txt)
                                            subject = pending_creates.pop(toolu_id, '')
                                            if m and subject:
                                                task_map[m.group(1)] = subject

                except json.JSONDecodeError:
                    continue

        # Extract patterns from messages
        full_text = '\n'.join(messages)

        for pattern in self.FIX_PATTERNS:
            for match in re.finditer(pattern, full_text, re.IGNORECASE):
                results['fixes'].append(match.group(0))

        for pattern in self.DECISION_PATTERNS:
            for match in re.finditer(pattern, full_text, re.IGNORECASE):
                results['decisions'].append(match.group(0))

        for pattern in self.LEARNING_PATTERNS:
            for match in re.finditer(pattern, full_text, re.IGNORECASE):
                results['learnings'].append(match.group(0))

        # LLM enrichment: clean structured summary / fixes / decisions /
        # open_issues from a local Ollama model. Falls back silently to the
        # regex + task signals above if Ollama is unavailable.
        llm = LLMExtractor()
        if llm.available():
            llm_res = llm.extract(full_text)
            if isinstance(llm_res, dict):
                results['llm_summary'] = (llm_res.get('summary') or '').strip()
                # 2026-12-15: keep the LATEST items after the merge (the old
                # [:10] kept the earliest and dropped later, more current ones)
                results['fixes_structured'] = [
                    f for f in (llm_res.get('fixes') or []) if isinstance(f, dict)
                ][-25:]
                results['decisions_structured'] = [
                    d for d in (llm_res.get('decisions') or []) if isinstance(d, dict)
                ][-25:]
                results['llm_open_issues'] = [
                    str(o).strip() for o in (llm_res.get('open_issues') or []) if str(o).strip()
                ][-10:]

        # Summary: prefer the LLM summary, fall back to raw session summaries.
        results['summary'] = results['llm_summary'] or (
            ' | '.join(summaries[:10]) if summaries else ''
        )
        results['files_touched'] = list(results['files_touched'])

        # Deduplicate the task signals (preserving order); a task that was
        # completed should not also appear as pending.
        results['done'] = list(dict.fromkeys(results['done']))[:20]
        done_set = set(results['done'])
        results['next_steps'] = [
            n for n in dict.fromkeys(results['next_steps'])
            if n.split('] ', 1)[-1].strip() not in done_set
        ][:20]
        results['blocked'] = list(dict.fromkeys(results['blocked']))[:20]
        issue_lines = [f"- {b}" for b in results['blocked']] + [
            f"- {o}" for o in results['llm_open_issues']
        ]
        results['open_issues'] = '\n'.join(dict.fromkeys(issue_lines)) if issue_lines else ''

        # ---- merge task signals with the previous snapshot (incremental view
        # is per-pass; done/next_steps must stay cumulative per session) ----
        try:
            prev = self.conn.execute(
                "SELECT done, next_steps FROM context_snapshots WHERE session_id = ?",
                (session_file.stem,)).fetchone()
            if prev:
                prev_done = json.loads(prev[0] or '[]')
                prev_next = (prev[1] or '').split('\n') if prev[1] else []
                done_set = set(prev_done)
                results['done'] = list(dict.fromkeys(prev_done + results['done']))[:40]
                newly_done = {n.split('] ', 1)[-1].strip() for n in results['next_steps']
                              if n.split('] ', 1)[-1].strip() in done_set}
                results['next_steps'] = [
                    n for n in dict.fromkeys(results['next_steps'] + prev_next)
                    if n.split('] ', 1)[-1].strip() not in done_set
                ][:40]
        except Exception:
            pass

        # ---- advance the byte checkpoint (AFTER successful extraction) ----
        self.conn.execute("""
            INSERT OR REPLACE INTO session_progress
            (session_id, processed_bytes, file_size, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
        """, (session_file.stem, new_bytes, file_size))
        self.conn.commit()

        return results

    def store_knowledge(self, session_id: str, project: str, extracted: Dict):
        """Store extracted knowledge (incremental-safe: no full-session wipes).

        2026-12-05: with byte-offset extraction the dict contains ONLY this
        pass's new findings - the old DELETE-everything pattern would destroy
        prior rows. Rows are now INSERT OR IGNORE keyed on a content hash, so
        re-delivered duplicates are no-ops and history accumulates. The
        context snapshot stays INSERT OR REPLACE (one scalar row per session,
        merged cumulatively by the caller)."""
        if extracted.get('_unchanged'):
            return
        cursor = self.conn.cursor()

        # 2026-12-15 SUPERSEDE: an item that restates one already stored for
        # this SESSION (earlier run, earlier wording or stale value) replaces
        # that row instead of sitting beside it - later run wins.
        def _supersede(table, keycols, newkey):
            for rid, *vals in cursor.execute(
                    f"SELECT id, {', '.join(keycols)} FROM {table} WHERE session_id = ?",
                    (session_id,)).fetchall():
                if _overlap(' '.join(v or '' for v in vals), newkey) >= 0.6:
                    cursor.execute(f"DELETE FROM {table} WHERE id = ?", (rid,))

        # Structured fixes (LLM-extracted) -> dedicated `fixes` table.
        for fix in extracted.get('fixes_structured', []):
            _supersede('fixes', ['problem', 'solution'], _fix_key(fix))
            files = fix.get('files_affected', '')
            if isinstance(files, list):
                files = ', '.join(str(f) for f in files)
            row = (
                (fix.get('problem') or '')[:500],
                (fix.get('root_cause') or '')[:500],
                (fix.get('solution') or '')[:1000],
                str(files)[:300],
            )
            cursor.execute("""
                INSERT OR IGNORE INTO fixes (session_id, project, problem, root_cause,
                                   solution, files_affected, content_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (session_id, project) + row +
                (hashlib.sha1('|'.join(row).encode()).hexdigest(),))

        # Structured decisions (LLM-extracted) -> dedicated `decisions` table.
        for dec in extracted.get('decisions_structured', []):
            _supersede('decisions', ['decision'], _dec_key(dec))
            row = (
                (dec.get('decision') or '')[:500],
                (dec.get('reasoning') or '')[:500],
            )
            cursor.execute("""
                INSERT OR IGNORE INTO decisions (session_id, project, decision, reasoning, content_hash)
                VALUES (?, ?, ?, ?, ?)
            """, (session_id, project) + row +
                (hashlib.sha1('|'.join(row).encode()).hexdigest(),))

        # recent_changes: prefer clean structured fix problems, fall back to regex.
        recent = [f.get('problem', '') for f in extracted.get('fixes_structured', [])[:5]
                  if f.get('problem')] or extracted.get('fixes', [])[:5]

        # Store context snapshot (summary / open_issues / next_steps / done,
        # which ContextInjector.get_project_context already reads).
        cursor.execute("""
            INSERT OR REPLACE INTO context_snapshots
            (session_id, project, summary, active_files, recent_changes,
             open_issues, next_steps, done)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            session_id,
            project,
            extracted.get('summary', ''),
            json.dumps(extracted.get('files_touched', [])),
            json.dumps(recent),
            extracted.get('open_issues', ''),
            '\n'.join(extracted.get('next_steps', [])),
            json.dumps(extracted.get('done', [])),
        ))

        self.conn.commit()

    def _extract_keywords(self, text: str) -> str:
        """Extract keywords from text for searching."""
        # Simple keyword extraction - remove common words
        stopwords = {'the', 'a', 'an', 'is', 'was', 'were', 'be', 'been', 'being',
                    'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would',
                    'could', 'should', 'may', 'might', 'must', 'shall', 'can',
                    'to', 'of', 'in', 'for', 'on', 'with', 'at', 'by', 'from',
                    'that', 'this', 'it', 'and', 'or', 'but', 'if', 'then'}

        words = re.findall(r'\b\w+\b', text.lower())
        keywords = [w for w in words if w not in stopwords and len(w) > 2]
        return ' '.join(set(keywords))


class ContextChain:
    """Manage session chaining with compressed context."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def create_chain(self, project: str) -> str:
        """Create a new session chain for a project."""
        chain_id = f"{project}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        return chain_id

    def add_to_chain(self, chain_id: str, session_id: str, context_summary: str, handoff_notes: str):
        """Add a session to a chain."""
        cursor = self.conn.cursor()

        # Get next sequence number
        cursor.execute(
            "SELECT MAX(sequence_num) FROM session_chains WHERE chain_id = ?",
            (chain_id,)
        )
        result = cursor.fetchone()
        seq_num = (result[0] or 0) + 1

        cursor.execute("""
            INSERT INTO session_chains (chain_id, session_id, sequence_num, context_summary, handoff_notes)
            VALUES (?, ?, ?, ?, ?)
        """, (chain_id, session_id, seq_num, context_summary, handoff_notes))

        self.conn.commit()

    def get_chain_context(self, chain_id: str, max_entries: int = 5) -> str:
        """Get compressed context from a chain for continuing work."""
        cursor = self.conn.cursor()

        cursor.execute("""
            SELECT session_id, context_summary, handoff_notes
            FROM session_chains
            WHERE chain_id = ?
            ORDER BY sequence_num DESC
            LIMIT ?
        """, (chain_id, max_entries))

        rows = cursor.fetchall()
        if not rows:
            return ""

        context_parts = []
        for session_id, summary, notes in reversed(rows):
            context_parts.append(f"[Session {session_id[:8]}]\n{summary}\nHandoff: {notes}")

        return "\n\n".join(context_parts)


class ContextInjector:
    """Search and inject relevant context for new sessions."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def search_knowledge(self, query: str, project: Optional[str] = None, limit: int = 10) -> List[Dict]:
        """Search knowledge base for relevant entries."""
        cursor = self.conn.cursor()

        # Build search query
        keywords = query.lower().split()
        keyword_conditions = ' OR '.join(['keywords LIKE ?' for _ in keywords])
        params = [f'%{kw}%' for kw in keywords]

        sql = f"""
            SELECT id, project, category, title, content, importance, access_count
            FROM knowledge_legacy
            WHERE ({keyword_conditions})
        """

        if project:
            sql += " AND project = ?"
            params.append(project)

        sql += " ORDER BY importance DESC, access_count DESC LIMIT ?"
        params.append(limit)

        cursor.execute(sql, params)

        results = []
        for row in cursor.fetchall():
            results.append({
                'id': row[0],
                'project': row[1],
                'category': row[2],
                'title': row[3],
                'content': row[4],
                'importance': row[5],
                'access_count': row[6],
            })

            # Update access count
            cursor.execute(
                "UPDATE knowledge_legacy SET access_count = access_count + 1, last_accessed = ? WHERE id = ?",
                (datetime.now().isoformat(), row[0])
            )

        self.conn.commit()
        return results

    def get_project_context(self, project: str) -> str:
        """Get full context for a project to inject into a new session."""
        cursor = self.conn.cursor()

        # Get recent fixes
        cursor.execute("""
            SELECT content FROM knowledge
            WHERE project = ? AND category = 'fix'
            ORDER BY created_at DESC LIMIT 5
        """, (project,))
        fixes = [row[0] for row in cursor.fetchall()]

        # Get key decisions
        cursor.execute("""
            SELECT content FROM knowledge
            WHERE project = ? AND category = 'decision'
            ORDER BY importance DESC LIMIT 5
        """, (project,))
        decisions = [row[0] for row in cursor.fetchall()]

        # Get learnings
        cursor.execute("""
            SELECT content FROM knowledge
            WHERE project = ? AND category = 'learning'
            ORDER BY importance DESC LIMIT 5
        """, (project,))
        learnings = [row[0] for row in cursor.fetchall()]

        # Get latest snapshot
        cursor.execute("""
            SELECT summary, active_files, open_issues, next_steps
            FROM context_snapshots
            WHERE project = ?
            ORDER BY created_at DESC LIMIT 1
        """, (project,))
        snapshot = cursor.fetchone()

        # Build context string
        context = f"# Project Context: {project}\n\n"

        if snapshot:
            context += f"## Latest Status\n{snapshot[0]}\n\n"
            if snapshot[2]:  # open_issues
                context += f"## Open Issues\n{snapshot[2]}\n\n"
            if snapshot[3]:  # next_steps
                context += f"## Next Steps\n{snapshot[3]}\n\n"

        if fixes:
            context += "## Recent Fixes (Don't repeat these mistakes)\n"
            for fix in fixes:
                context += f"- {fix}\n"
            context += "\n"

        if decisions:
            context += "## Key Decisions Made\n"
            for decision in decisions:
                context += f"- {decision}\n"
            context += "\n"

        if learnings:
            context += "## Important Learnings\n"
            for learning in learnings:
                context += f"- {learning}\n"

        return context

    def generate_handoff_notes(self, session_file: Path) -> str:
        """Generate handoff notes for continuing in a new session."""
        # Read the last N messages from the session
        messages = []
        with open(session_file, 'r', encoding='utf-8') as f:
            lines = f.readlines()
            for line in lines[-100:]:  # Last 100 lines
                try:
                    data = json.loads(line.strip())
                    if data.get('type') == 'user':
                        msg = data.get('message', {})
                        if isinstance(msg, dict):
                            content = msg.get('content', '')
                            if isinstance(content, str):
                                messages.append(f"User: {content[:200]}")
                    elif data.get('type') == 'assistant':
                        msg = data.get('message', {})
                        if isinstance(msg, dict):
                            content = msg.get('content', [])
                            if isinstance(content, list):
                                for c in content:
                                    if isinstance(c, dict) and c.get('type') == 'text':
                                        messages.append(f"Assistant: {c.get('text', '')[:200]}")
                except:
                    pass

        # Get summaries
        summaries = []
        with open(session_file, 'r', encoding='utf-8') as f:
            for line in f:
                try:
                    data = json.loads(line.strip())
                    if data.get('type') == 'summary':
                        summaries.append(data.get('summary', ''))
                except:
                    pass

        handoff = "## Session Handoff Notes\n\n"

        if summaries:
            handoff += "### Work Completed\n"
            for s in summaries[-10:]:
                handoff += f"- {s}\n"
            handoff += "\n"

        if messages:
            handoff += "### Recent Conversation Context\n"
            handoff += "...\n"
            for msg in messages[-10:]:
                handoff += f"{msg}\n"

        return handoff


def create_context_file(project: str, output_dir: Path = None) -> Path:
    """Create a context file for a project that can be used in CLAUDE.md or injected."""
    conn = init_knowledge_db(KNOWLEDGE_DB)
    injector = ContextInjector(conn)

    context = injector.get_project_context(project)

    if output_dir is None:
        output_dir = CONTEXT_DIR

    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / f"{project}-context.md"

    with open(output_file, 'w') as f:
        f.write(context)

    conn.close()
    return output_file


def process_session_for_knowledge(session_file: Path, project: str = 'general'):
    """Process a session and extract knowledge to the database."""
    conn = init_knowledge_db(KNOWLEDGE_DB)
    extractor = KnowledgeExtractor(conn)

    session_id = session_file.stem
    extracted = extractor.extract_from_session(session_file, project)
    extractor.store_knowledge(session_id, project, extracted)

    conn.close()
    return extracted


def main():
    import argparse

    parser = argparse.ArgumentParser(description='Context Manager - Session knowledge extraction and chaining')
    parser.add_argument('command', choices=['extract', 'search', 'context', 'handoff', 'chain'],
                        help='Command to execute')
    parser.add_argument('--session', '-s', help='Session ID')
    parser.add_argument('--project', '-p', help='Project name')
    parser.add_argument('--query', '-q', help='Search query')
    parser.add_argument('--output', '-o', help='Output directory')
    parser.add_argument('--limit', '-l', type=int, default=10, help='Limit results')

    args = parser.parse_args()

    KNOWLEDGE_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = init_knowledge_db(KNOWLEDGE_DB)

    if args.command == 'extract':
        if not args.session:
            print("Error: --session required")
            return

        # Find session file
        session_file = None
        for f in (CLAUDE_DIR / "projects" / "-home-kkman").glob(f"{args.session}*.jsonl"):
            session_file = f
            break

        if not session_file:
            print(f"Session not found: {args.session}")
            return

        project = args.project or 'general'
        extractor = KnowledgeExtractor(conn)
        extracted = extractor.extract_from_session(session_file, project)
        extractor.store_knowledge(args.session, project, extracted)

        print(f"Extracted from {args.session}:")
        print(f"  Fixes: {len(extracted['fixes'])}")
        print(f"  Decisions: {len(extracted['decisions'])}")
        print(f"  Learnings: {len(extracted['learnings'])}")
        print(f"  Files touched: {len(extracted['files_touched'])}")

    elif args.command == 'search':
        if not args.query:
            print("Error: --query required")
            return

        injector = ContextInjector(conn)
        results = injector.search_knowledge(args.query, args.project, args.limit)

        print(f"\nSearch results for '{args.query}':")
        for r in results:
            print(f"\n[{r['category'].upper()}] {r['title']}")
            print(f"  Project: {r['project']}")
            print(f"  {r['content'][:200]}...")

    elif args.command == 'context':
        if not args.project:
            print("Error: --project required")
            return

        injector = ContextInjector(conn)
        context = injector.get_project_context(args.project)

        if args.output:
            output_file = Path(args.output) / f"{args.project}-context.md"
            output_file.parent.mkdir(parents=True, exist_ok=True)
            with open(output_file, 'w') as f:
                f.write(context)
            print(f"Context written to: {output_file}")
        else:
            print(context)

    elif args.command == 'handoff':
        if not args.session:
            print("Error: --session required")
            return

        # Find session file
        session_file = None
        for f in (CLAUDE_DIR / "projects" / "-home-kkman").glob(f"{args.session}*.jsonl"):
            session_file = f
            break

        if not session_file:
            print(f"Session not found: {args.session}")
            return

        injector = ContextInjector(conn)
        handoff = injector.generate_handoff_notes(session_file)
        print(handoff)

    elif args.command == 'chain':
        # List existing chains or show chain info
        cursor = conn.cursor()
        cursor.execute("""
            SELECT chain_id, COUNT(*) as sessions, MAX(created_at)
            FROM session_chains
            GROUP BY chain_id
            ORDER BY MAX(created_at) DESC
        """)

        print("\nSession Chains:")
        for row in cursor.fetchall():
            print(f"  {row[0]}: {row[1]} sessions (last: {row[2]})")

    conn.close()


if __name__ == '__main__':
    main()
