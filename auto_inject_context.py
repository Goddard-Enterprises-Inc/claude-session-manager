#!/usr/bin/env python3
"""
Auto-Inject Context into CLAUDE.md

Runs automatically (via cron/systemd) to keep context fresh.
Injects a managed section into ~/.claude/CLAUDE.md that Claude Code
reads at session start.

This is completely automatic - no manual commands needed.

Uses file hashing to skip unchanged sessions - safe to run every 30 minutes.
"""

import json
import sqlite3
import re
import hashlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict, Optional

# Paths
CLAUDE_MD = Path.home() / ".claude" / "CLAUDE.md"
PROJECT_DIR = Path.home() / "projects/claude-session-manager"
KNOWLEDGE_DB = PROJECT_DIR / "knowledge.db"
SESSIONS_DB = PROJECT_DIR / "sessions.db"
HASH_CACHE = PROJECT_DIR / "session_hashes.json"

# Markers for the auto-injected section
START_MARKER = "<!-- AUTO-CONTEXT-START -->"
END_MARKER = "<!-- AUTO-CONTEXT-END -->"


def get_file_hash(file_path: Path) -> str:
    """Get a fast hash of a file using size + mtime + first/last bytes."""
    stat = file_path.stat()
    # Use size + mtime + sample of content for fast hash
    hash_input = f"{stat.st_size}:{stat.st_mtime}"

    # Add first and last 1KB for content verification
    with open(file_path, 'rb') as f:
        first_chunk = f.read(1024)
        f.seek(max(0, stat.st_size - 1024))
        last_chunk = f.read(1024)

    hash_input += hashlib.md5(first_chunk + last_chunk).hexdigest()
    return hashlib.md5(hash_input.encode()).hexdigest()


def load_hash_cache() -> Dict[str, str]:
    """Load the hash cache from disk."""
    if HASH_CACHE.exists():
        try:
            with open(HASH_CACHE, 'r') as f:
                return json.load(f)
        except:
            pass
    return {}


def save_hash_cache(cache: Dict[str, str]):
    """Save the hash cache to disk."""
    with open(HASH_CACHE, 'w') as f:
        json.dump(cache, f)


def session_needs_processing(session_file: Path, hash_cache: Dict[str, str]) -> bool:
    """Check if a session file has changed since last processing."""
    session_id = session_file.stem
    current_hash = get_file_hash(session_file)

    if session_id in hash_cache and hash_cache[session_id] == current_hash:
        return False  # No change

    return True


def mark_session_processed(session_id: str, session_file: Path, hash_cache: Dict[str, str]):
    """Mark a session as processed with its current hash."""
    hash_cache[session_id] = get_file_hash(session_file)


def get_recent_fixes(conn: sqlite3.Connection, limit: int = 15) -> List[Dict]:
    """Get the most important/recent fixes."""
    cursor = conn.cursor()
    cursor.execute("""
        SELECT DISTINCT content, project, created_at
        FROM knowledge
        WHERE category = 'fix'
        ORDER BY access_count DESC, created_at DESC
        LIMIT ?
    """, (limit,))

    fixes = []
    seen = set()
    for row in cursor.fetchall():
        # Dedupe similar fixes
        short = row[0][:50].lower()
        if short not in seen:
            seen.add(short)
            fixes.append({
                'content': row[0],
                'project': row[1],
                'created_at': row[2]
            })
    return fixes[:10]


def get_key_decisions(conn: sqlite3.Connection, limit: int = 10) -> List[Dict]:
    """Get key decisions made."""
    cursor = conn.cursor()
    cursor.execute("""
        SELECT DISTINCT content, project
        FROM knowledge
        WHERE category = 'decision'
        ORDER BY importance DESC, created_at DESC
        LIMIT ?
    """, (limit,))

    decisions = []
    seen = set()
    for row in cursor.fetchall():
        short = row[0][:50].lower()
        if short not in seen:
            seen.add(short)
            decisions.append({
                'content': row[0],
                'project': row[1]
            })
    return decisions[:7]


def get_critical_learnings(conn: sqlite3.Connection, limit: int = 10) -> List[Dict]:
    """Get critical learnings that prevent repeated mistakes."""
    cursor = conn.cursor()
    cursor.execute("""
        SELECT DISTINCT content, project
        FROM knowledge
        WHERE category = 'learning'
        AND (
            content LIKE '%always%' OR
            content LIKE '%never%' OR
            content LIKE '%must%' OR
            content LIKE '%important%' OR
            content LIKE '%critical%'
        )
        ORDER BY access_count DESC, created_at DESC
        LIMIT ?
    """, (limit,))

    learnings = []
    seen = set()
    for row in cursor.fetchall():
        short = row[0][:50].lower()
        if short not in seen:
            seen.add(short)
            learnings.append({
                'content': row[0],
                'project': row[1]
            })
    return learnings[:7]


def get_project_specific_context() -> Dict[str, str]:
    """Get condensed context for each major project."""
    projects = {
        'counts': 'Blazor/.NET 8, PostgreSQL port 5433, ClickHouse, DMA lookup',
        'myadcampaigns': 'Python Flask, production at mac.rdn2020.com, GEO extraction',
        'zenith': 'FastAPI MCP server, Qdrant vectors, autonomous coding',
        'clickhouse': 'Data imports use JSONEachRow, state-level optimization tables',
        'cloudflare': 'Tunnel config at ~/.cloudflared/config.yml, Ollama on port 11434',
    }
    return projects


def get_common_mistakes() -> List[str]:
    """Hardcoded list of the most common repeated mistakes."""
    return [
        "Cloudflare API returns 502: Check ~/.cloudflared/config.yml port - Ollama is 11434 NOT 8000",
        "Cloudflare blocks curl: Add User-Agent header to bypass bot protection",
        "PostgreSQL Counts DB: Port is 5433, not 5432",
        "ClickHouse imports: Use JSONEachRow format, not CSV/TSV",
        "Production deploy: Must restart IIS app pool after file copy",
        "API timeout: Default 60s timeout, increase for long LLM calls",
    ]


def generate_context_section() -> str:
    """Generate the auto-injected context section."""

    lines = [
        START_MARKER,
        "",
        "# Session Knowledge Base (Auto-Updated)",
        f"_Last updated: {datetime.now().strftime('%Y-%m-%d %H:%M')}_",
        "",
        "## STOP - Check Before Debugging",
        "These are mistakes that have been made before. Check if your issue matches:",
        ""
    ]

    # Add common mistakes
    for mistake in get_common_mistakes():
        lines.append(f"- {mistake}")

    lines.append("")

    # Try to get dynamic content from knowledge DB
    if KNOWLEDGE_DB.exists():
        try:
            conn = sqlite3.connect(KNOWLEDGE_DB)

            # Recent fixes
            fixes = get_recent_fixes(conn)
            if fixes:
                lines.append("## Recent Fixes (Don't Repeat These)")
                for fix in fixes[:7]:
                    # Clean up the fix text
                    text = fix['content'].replace('\n', ' ').strip()
                    if len(text) > 150:
                        text = text[:150] + "..."
                    lines.append(f"- [{fix['project']}] {text}")
                lines.append("")

            # Key decisions
            decisions = get_key_decisions(conn)
            if decisions:
                lines.append("## Key Decisions Made")
                for dec in decisions[:5]:
                    text = dec['content'].replace('\n', ' ').strip()
                    if len(text) > 150:
                        text = text[:150] + "..."
                    lines.append(f"- [{dec['project']}] {text}")
                lines.append("")

            conn.close()
        except Exception as e:
            lines.append(f"<!-- Knowledge DB error: {e} -->")
            lines.append("")

    # Project quick reference
    lines.append("## Project Quick Reference")
    for project, desc in get_project_specific_context().items():
        lines.append(f"- **{project}**: {desc}")
    lines.append("")

    # Search command reminder
    lines.append("## Need More Context?")
    lines.append("```bash")
    lines.append("csm knowledge -q \"your issue here\"  # Search past fixes")
    lines.append("csm context -t <project>            # Full project context")
    lines.append("```")
    lines.append("")
    lines.append(END_MARKER)

    return "\n".join(lines)


def update_claude_md():
    """Update CLAUDE.md with the auto-injected context section."""

    if not CLAUDE_MD.exists():
        print(f"CLAUDE.md not found at {CLAUDE_MD}")
        return False

    # Read current content
    with open(CLAUDE_MD, 'r') as f:
        content = f.read()

    # Generate new context section
    new_section = generate_context_section()

    # Check if markers exist
    if START_MARKER in content and END_MARKER in content:
        # Replace existing section
        pattern = re.compile(
            re.escape(START_MARKER) + r'.*?' + re.escape(END_MARKER),
            re.DOTALL
        )
        new_content = pattern.sub(new_section, content)
    else:
        # Append new section at the end
        new_content = content.rstrip() + "\n\n" + new_section + "\n"

    # Write back
    with open(CLAUDE_MD, 'w') as f:
        f.write(new_content)

    print(f"Updated {CLAUDE_MD}")
    return True


def extract_from_recent_sessions(hours: int = 24, force: bool = False):
    """
    Auto-extract knowledge from sessions modified in the last N hours.
    Uses hash cache to skip unchanged sessions.

    Returns: (processed_count, skipped_count)
    """
    import sys
    sys.path.insert(0, str(PROJECT_DIR))

    from context_manager import init_knowledge_db, KnowledgeExtractor

    if not SESSIONS_DB.exists():
        return 0, 0

    # Load hash cache
    hash_cache = load_hash_cache()

    sessions_conn = sqlite3.connect(SESSIONS_DB)
    cursor = sessions_conn.cursor()

    cutoff = (datetime.now() - timedelta(hours=hours)).isoformat()

    cursor.execute("""
        SELECT session_id, file_path, topics
        FROM sessions
        WHERE modified_date > ?
        AND file_size > 50000
        ORDER BY modified_date DESC
        LIMIT 20
    """, (cutoff,))

    rows = cursor.fetchall()
    sessions_conn.close()

    if not rows:
        return 0, 0

    knowledge_conn = init_knowledge_db(KNOWLEDGE_DB)
    extractor = KnowledgeExtractor(knowledge_conn)

    extracted_count = 0
    skipped_count = 0

    for session_id, file_path, topics_json in rows:
        file_path = Path(file_path)
        if not file_path.exists():
            continue

        # Check if session has changed since last processing
        if not force and not session_needs_processing(file_path, hash_cache):
            skipped_count += 1
            continue

        # Detect project from topics
        topics = json.loads(topics_json) if topics_json else []
        project = topics[0] if topics else 'general'

        try:
            extracted = extractor.extract_from_session(file_path, project)
            extractor.store_knowledge(session_id, project, extracted)
            extracted_count += 1

            # Mark as processed
            mark_session_processed(session_id, file_path, hash_cache)

        except Exception as e:
            print(f"Error extracting {session_id}: {e}")

    # Save updated hash cache
    save_hash_cache(hash_cache)

    knowledge_conn.close()
    return extracted_count, skipped_count


def main():
    import argparse

    parser = argparse.ArgumentParser(description='Auto-inject context into CLAUDE.md')
    parser.add_argument('--extract', action='store_true',
                        help='Also extract from recent sessions first')
    parser.add_argument('--hours', type=int, default=48,
                        help='Hours to look back for session extraction (default: 48)')
    parser.add_argument('--force', '-f', action='store_true',
                        help='Force re-extraction even if session unchanged')
    parser.add_argument('--dry-run', '-n', action='store_true',
                        help='Print what would be injected without writing')
    parser.add_argument('--quiet', '-q', action='store_true',
                        help='Minimal output (for cron)')

    args = parser.parse_args()

    # Optionally extract from recent sessions first
    if args.extract:
        processed, skipped = extract_from_recent_sessions(args.hours, force=args.force)
        if not args.quiet:
            print(f"Processed: {processed} sessions, Skipped (unchanged): {skipped}")
        elif processed > 0:
            print(f"Extracted from {processed} new/changed sessions")

    if args.dry_run:
        print("\n" + "="*60)
        print("Would inject the following into CLAUDE.md:")
        print("="*60 + "\n")
        print(generate_context_section())
    else:
        update_claude_md()
        if not args.quiet:
            print("CLAUDE.md updated")


if __name__ == '__main__':
    main()
