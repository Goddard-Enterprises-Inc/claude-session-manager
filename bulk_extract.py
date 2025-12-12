#!/usr/bin/env python3
"""
Bulk extract knowledge from ALL sessions.
Run this once to build up the initial knowledge base.
"""

import json
import sqlite3
from pathlib import Path
import sys

PROJECT_DIR = Path.home() / "projects/claude-session-manager"
sys.path.insert(0, str(PROJECT_DIR))

from context_manager import init_knowledge_db, KnowledgeExtractor, KNOWLEDGE_DB
from auto_inject_context import (
    get_file_hash, load_hash_cache, save_hash_cache,
    session_needs_processing, mark_session_processed,
    SESSIONS_DB, update_claude_md
)


def bulk_extract(force: bool = False, min_size_kb: int = 50):
    """Extract knowledge from all sessions."""

    if not SESSIONS_DB.exists():
        print("Sessions DB not found. Run: csm scan")
        return

    hash_cache = load_hash_cache()

    sessions_conn = sqlite3.connect(SESSIONS_DB)
    cursor = sessions_conn.cursor()

    # Get ALL sessions above minimum size
    cursor.execute("""
        SELECT session_id, file_path, topics, file_size
        FROM sessions
        WHERE file_size > ?
        ORDER BY file_size DESC
    """, (min_size_kb * 1024,))

    rows = cursor.fetchall()
    sessions_conn.close()

    print(f"Found {len(rows)} sessions to process")

    knowledge_conn = init_knowledge_db(KNOWLEDGE_DB)
    extractor = KnowledgeExtractor(knowledge_conn)

    processed = 0
    skipped = 0
    errors = 0

    for i, (session_id, file_path, topics_json, file_size) in enumerate(rows):
        file_path = Path(file_path)
        if not file_path.exists():
            continue

        # Check if needs processing
        if not force and not session_needs_processing(file_path, hash_cache):
            skipped += 1
            continue

        # Detect project from topics
        topics = json.loads(topics_json) if topics_json else []
        project = topics[0] if topics else 'general'

        print(f"[{i+1}/{len(rows)}] Processing {session_id[:12]}... ({file_size/1024:.0f}KB, {project})")

        try:
            extracted = extractor.extract_from_session(file_path, project)
            extractor.store_knowledge(session_id, project, extracted)
            mark_session_processed(session_id, file_path, hash_cache)
            processed += 1

            if extracted['fixes']:
                print(f"    -> {len(extracted['fixes'])} fixes, {len(extracted['learnings'])} learnings")

        except Exception as e:
            print(f"    -> ERROR: {e}")
            errors += 1

        # Save cache periodically
        if processed % 10 == 0:
            save_hash_cache(hash_cache)

    save_hash_cache(hash_cache)
    knowledge_conn.close()

    print(f"\nComplete: Processed {processed}, Skipped {skipped}, Errors {errors}")
    return processed, skipped, errors


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Bulk extract knowledge from all sessions')
    parser.add_argument('--force', '-f', action='store_true', help='Force re-extraction')
    parser.add_argument('--min-kb', type=int, default=50, help='Minimum session size in KB')
    parser.add_argument('--update-claude', action='store_true', help='Also update CLAUDE.md')

    args = parser.parse_args()

    processed, skipped, errors = bulk_extract(force=args.force, min_size_kb=args.min_kb)

    if args.update_claude and processed > 0:
        print("\nUpdating CLAUDE.md...")
        update_claude_md()


if __name__ == '__main__':
    main()
