#!/usr/bin/env python3
"""One-time import of voice-assistant history into knowledge.db.

Two sources, neither of which is a Claude Code transcript:
  1. Omnigent conversations  (~/.omnigent/chat.db)  -> session 'omnigent-<conv id>'
     voice/Telegram turns that went to the Omnigent brain.
  2. omnivoice turn log      (omnigent-voice/voice/events.jsonl, route=local)
     -> session 'omnivoice-<YYYY-MM-DD>'; turns answered by the local model,
     which never reached Omnigent. OFF by default (--include-local): graded
     2026-12-15 as kitchen chatter + speech-to-text misfires, no work content.

Each unit is rendered as a plain "Kailen: / Assistant:" transcript and run
through the same LLMExtractor + filters as the session cron. Rows are
back-dated to the conversation's date (so the CLAUDE.md "recent" block is not
flooded and the graph gets the right reference time). Idempotent: a unit
recorded in session_progress is skipped on re-runs (--force to redo).

Usage: import_voice_history.py [--dry-run] [--limit N] [--force] [--include-local]
"""
import argparse
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# voice turns are short and dense - smaller chunks recover more items per call
os.environ.setdefault("OLLAMA_EXTRACT_CHUNK", "6000")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_manager import (  # noqa: E402
    KNOWLEDGE_DB, KnowledgeExtractor, LLMExtractor, init_knowledge_db)

CHAT_DB = Path.home() / ".omnigent/chat.db"
EVENTS = Path.home() / "projects/omnigent-voice/voice/events.jsonl"
PROJECT = "voice"
MIN_CHARS = 400  # skip "Reply READY" pings and one-liners

_VOICE_PREFIX = re.compile(r"^Kailen just said this out loud to you:\s*", re.I)
_VOICE_SUFFIX = re.compile(r"\n+You are his voice assistant.*$", re.S)
_NOISE = re.compile(r"^(\[System:|Spec validation run|You are Kailen's live voice|"
                    r"Reply READY|Reply with exactly|say ok\b)", re.I)


def _text(content):
    if isinstance(content, str):
        return content
    out = []
    for c in content or []:
        if isinstance(c, dict) and c.get("text"):
            out.append(c["text"])
    return "\n".join(out)


def omnigent_units():
    con = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT conversation_id, created_at, type, data FROM conversation_items "
        "ORDER BY conversation_id, position").fetchall()
    con.close()
    convs = defaultdict(list)
    for cid, ts, typ, data in rows:
        convs[cid].append((ts, typ, data))
    for cid, items in convs.items():
        lines = []
        for ts, typ, data in items:
            try:
                d = json.loads(data)
            except ValueError:
                continue
            if typ == "message":
                t = _text(d.get("content")).strip()
                if not t or _NOISE.match(t):
                    continue
                if d.get("role") == "user":
                    t = _VOICE_SUFFIX.sub("", _VOICE_PREFIX.sub("", t)).strip()
                    lines.append(f"Kailen: {t}")
                else:
                    lines.append(f"Assistant: {t}")
            elif typ == "function_call":
                args = (d.get("arguments") or "")[:200]
                lines.append(f"[tool {d.get('name')} {args}]")
            elif typ == "function_call_output":
                out = d.get("output")
                out = out if isinstance(out, str) else json.dumps(out)
                lines.append(f"[result {out[:300]}]")
        if not any(l.startswith("Kailen:") for l in lines):
            continue
        yield f"omnigent-{cid}", min(i[0] for i in items), "\n".join(lines)


def omnivoice_units():
    days = defaultdict(list)
    with open(EVENTS) as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if (e.get("kind") != "turn" or e.get("outcome") != "reply"
                    or e.get("route") != "local" or not (e.get("text") or "").strip()):
                continue
            day = datetime.fromtimestamp(e["t"], timezone.utc).strftime("%Y-%m-%d")
            days[day].append((e["t"], e["text"].strip(), (e.get("reply") or "").strip()))
    for day, turns in sorted(days.items()):
        lines = []
        for _, said, reply in sorted(turns):
            lines.append(f"Kailen: {said}")
            if reply:
                lines.append(f"Assistant: {reply}")
        yield f"omnivoice-{day}", turns[0][0], "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--include-local", action="store_true")
    a = ap.parse_args()

    units = [u for u in list(omnigent_units()) + (list(omnivoice_units()) if a.include_local else [])
             if len(u[2]) >= MIN_CHARS]
    units.sort(key=lambda u: u[1])
    conn = init_knowledge_db(KNOWLEDGE_DB)
    done = {r[0] for r in conn.execute(
        "SELECT session_id FROM session_progress WHERE session_id LIKE 'omni%'")}
    todo = [u for u in units if a.force or u[0] not in done]
    if a.limit:
        todo = todo[:a.limit]
    print(f"units {len(units)} ({sum(len(u[2]) for u in units)/1e6:.2f} MB) | "
          f"already done {len(units) - len([u for u in units if u[0] not in done])} | "
          f"to process {len(todo)}", flush=True)
    if a.dry_run:
        for sid, ts, text in todo[:10]:
            print(f"  {sid} {datetime.fromtimestamp(ts, timezone.utc):%Y-%m-%d} {len(text)} chars")
        return

    llm = LLMExtractor()
    if not llm.available():
        sys.exit("Ollama not available")
    ke = KnowledgeExtractor(conn)
    nf = nd = 0
    for i, (sid, ts, text) in enumerate(todo, 1):
        when = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        res = llm.extract(text) or {}
        fixes = [f for f in res.get("fixes") or [] if isinstance(f, dict)][-25:]
        decs = [d for d in res.get("decisions") or [] if isinstance(d, dict)][-25:]
        issues = [str(o).strip() for o in res.get("open_issues") or [] if str(o).strip()][-10:]
        ke.store_knowledge(sid, PROJECT, {
            "fixes_structured": fixes, "decisions_structured": decs,
            "summary": (res.get("summary") or "").strip(),
            "open_issues": "\n".join(f"- {o}" for o in issues),
            "files_touched": [], "next_steps": [], "done": [], "fixes": []})
        for t in ("fixes", "decisions", "context_snapshots"):
            col = "created_at" if t != "context_snapshots" else None
            if col:
                conn.execute(f"UPDATE {t} SET created_at=? WHERE session_id=?", (when, sid))
        conn.execute(
            "INSERT OR REPLACE INTO session_progress (session_id, processed_bytes, file_size, updated_at) "
            "VALUES (?, ?, ?, datetime('now'))", (sid, len(text), len(text)))
        conn.commit()
        nf += len(fixes); nd += len(decs)
        print(f"[{i}/{len(todo)}] {sid[:30]} {when[:10]} {len(text)}ch -> "
              f"{len(fixes)} fixes, {len(decs)} decisions", flush=True)
    print(f"DONE: {len(todo)} units, {nf} fixes, {nd} decisions")


if __name__ == "__main__":
    main()
