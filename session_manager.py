#!/usr/bin/env python3
"""
Claude Code Session Manager
Parses and catalogs all Claude Code sessions with summaries of work done.
"""

__version__ = "0.95.0"

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import argparse
import re

# Configuration
CLAUDE_DIR = Path.home() / ".claude"
PROJECTS_DIR = CLAUDE_DIR / "projects"
SESSIONS_DB = Path.home() / "projects/claude-session-manager/sessions.db"


def init_database(db_path: Path) -> sqlite3.Connection:
    """Initialize SQLite database for session storage."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            project_path TEXT,
            file_path TEXT,
            file_size INTEGER,
            modified_date TEXT,
            summary_count INTEGER,
            user_message_count INTEGER,
            assistant_message_count INTEGER,
            first_summary TEXT,
            all_summaries TEXT,
            first_user_message TEXT,
            topics TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS session_topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            topic TEXT,
            FOREIGN KEY (session_id) REFERENCES sessions(session_id)
        )
    """)

    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_session_modified ON sessions(modified_date)
    """)

    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_topics ON session_topics(topic)
    """)

    conn.commit()
    return conn


def extract_topics_from_summaries(summaries: List[str]) -> List[str]:
    """Extract key topics from session summaries using keyword matching."""
    topics = set()

    # Define topic patterns
    topic_patterns = {
        'clickhouse': r'\bclickhouse\b',
        'postgresql': r'\bpostgres(?:ql)?\b',
        'database': r'\bdatabase\b|\bdb\b|\bsql\b',
        'api': r'\bapi\b|\bendpoint\b|\brest\b',
        'authentication': r'\bauth(?:entication)?\b|\blogin\b|\bidentity\b',
        'docker': r'\bdocker\b|\bcontainer\b',
        'blazor': r'\bblazor\b|\.net\b',
        'python': r'\bpython\b|\bpy\b',
        'cloudflare': r'\bcloudflare\b|\btunnel\b',
        'ollama': r'\bollama\b|\bllm\b|\bqwen\b',
        'btrfs': r'\bbtrfs\b|\braid\b|\bscrub\b',
        'deployment': r'\bdeploy\b|\bproduction\b|\brdn2020\b',
        'geo': r'\bgeo\b|\bdma\b|\bzip\s*code\b',
        'counts': r'\bcounts\b',
        'zenith': r'\bzenith\b',
        'myadcampaigns': r'\bmyadcampaigns\b|\bad\s*copy\b',
        'debugging': r'\bdebug\b|\bfix\b|\berror\b|\bbug\b',
        'configuration': r'\bconfig\b|\bsettings\b|\bsetup\b',
        'testing': r'\btest\b|\bverify\b',
        'ui': r'\bui\b|\bfrontend\b|\bcomponent\b|\bdashboard\b',
        'permissions': r'\bpermission\b|\baccess\b|\brights\b',
        'import': r'\bimport\b|\bingest\b|\bload\b',
        'monitoring': r'\bmonitor\b|\bhealth\b|\bstatus\b',
    }

    combined_text = ' '.join(summaries).lower()

    for topic, pattern in topic_patterns.items():
        if re.search(pattern, combined_text, re.IGNORECASE):
            topics.add(topic)

    return sorted(list(topics))


def parse_session_file(file_path: Path) -> Dict:
    """Parse a session JSONL file and extract metadata."""
    summaries = []
    user_messages = []
    assistant_messages = []

    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            for line in f:
                try:
                    data = json.loads(line.strip())
                    msg_type = data.get('type')

                    if msg_type == 'summary':
                        summary = data.get('summary', '')
                        if summary:
                            summaries.append(summary)

                    elif msg_type == 'user':
                        msg = data.get('message', {})
                        if isinstance(msg, dict):
                            content = msg.get('content', '')
                            if isinstance(content, list):
                                for c in content:
                                    if isinstance(c, dict) and c.get('type') == 'text':
                                        text = c.get('text', '')
                                        if text and not text.startswith('[Request interrupted'):
                                            user_messages.append(text[:500])
                            elif isinstance(content, str) and content:
                                if not content.startswith('[Request interrupted'):
                                    user_messages.append(content[:500])

                    elif msg_type == 'assistant':
                        assistant_messages.append(1)  # Just count

                except json.JSONDecodeError:
                    continue

    except Exception as e:
        print(f"Error parsing {file_path}: {e}")
        return None

    topics = extract_topics_from_summaries(summaries + user_messages[:20])

    return {
        'summaries': summaries,
        'user_messages': user_messages,
        'user_message_count': len(user_messages),
        'assistant_message_count': len(assistant_messages),
        'topics': topics,
    }


def scan_sessions(conn: sqlite3.Connection, force_rescan: bool = False) -> int:
    """Scan all session files and update database."""
    cursor = conn.cursor()
    sessions_found = 0

    # Get existing sessions if not forcing rescan
    existing = set()
    if not force_rescan:
        cursor.execute("SELECT session_id, file_size FROM sessions")
        existing = {row[0]: row[1] for row in cursor.fetchall()}

    # Scan project directories
    for project_dir in PROJECTS_DIR.iterdir():
        if not project_dir.is_dir():
            continue

        project_path = project_dir.name.replace('-', '/')

        for session_file in project_dir.glob("*.jsonl"):
            session_id = session_file.stem
            file_size = session_file.stat().st_size
            modified_date = datetime.fromtimestamp(session_file.stat().st_mtime).isoformat()

            # Skip if unchanged
            if session_id in existing and existing[session_id] == file_size and not force_rescan:
                continue

            print(f"Processing: {session_id} ({file_size / 1024:.1f} KB)")

            parsed = parse_session_file(session_file)
            if not parsed:
                continue

            # Insert or update session
            cursor.execute("""
                INSERT OR REPLACE INTO sessions
                (session_id, project_path, file_path, file_size, modified_date,
                 summary_count, user_message_count, assistant_message_count,
                 first_summary, all_summaries, first_user_message, topics)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                session_id,
                project_path,
                str(session_file),
                file_size,
                modified_date,
                len(parsed['summaries']),
                parsed['user_message_count'],
                parsed['assistant_message_count'],
                parsed['summaries'][0] if parsed['summaries'] else '',
                json.dumps(parsed['summaries'][:50]),  # Store first 50 summaries
                parsed['user_messages'][0] if parsed['user_messages'] else '',
                json.dumps(parsed['topics']),
            ))

            # Update topics table
            cursor.execute("DELETE FROM session_topics WHERE session_id = ?", (session_id,))
            for topic in parsed['topics']:
                cursor.execute(
                    "INSERT INTO session_topics (session_id, topic) VALUES (?, ?)",
                    (session_id, topic)
                )

            sessions_found += 1

    conn.commit()
    return sessions_found


def list_sessions(conn: sqlite3.Connection, limit: int = 20, topic: Optional[str] = None) -> List[Dict]:
    """List sessions, optionally filtered by topic."""
    cursor = conn.cursor()

    if topic:
        cursor.execute("""
            SELECT s.session_id, s.project_path, s.modified_date, s.first_summary,
                   s.user_message_count, s.topics, s.file_size
            FROM sessions s
            JOIN session_topics t ON s.session_id = t.session_id
            WHERE t.topic = ?
            ORDER BY s.modified_date DESC
            LIMIT ?
        """, (topic.lower(), limit))
    else:
        cursor.execute("""
            SELECT session_id, project_path, modified_date, first_summary,
                   user_message_count, topics, file_size
            FROM sessions
            ORDER BY modified_date DESC
            LIMIT ?
        """, (limit,))

    sessions = []
    for row in cursor.fetchall():
        sessions.append({
            'session_id': row[0],
            'project_path': row[1],
            'modified_date': row[2],
            'first_summary': row[3],
            'user_message_count': row[4],
            'topics': json.loads(row[5]) if row[5] else [],
            'file_size': row[6],
        })

    return sessions


def search_sessions(conn: sqlite3.Connection, query: str, limit: int = 20) -> List[Dict]:
    """Search sessions by summary or user message content."""
    cursor = conn.cursor()

    cursor.execute("""
        SELECT session_id, project_path, modified_date, first_summary,
               user_message_count, topics, file_size, all_summaries
        FROM sessions
        WHERE first_summary LIKE ? OR all_summaries LIKE ? OR first_user_message LIKE ?
        ORDER BY modified_date DESC
        LIMIT ?
    """, (f'%{query}%', f'%{query}%', f'%{query}%', limit))

    sessions = []
    for row in cursor.fetchall():
        sessions.append({
            'session_id': row[0],
            'project_path': row[1],
            'modified_date': row[2],
            'first_summary': row[3],
            'user_message_count': row[4],
            'topics': json.loads(row[5]) if row[5] else [],
            'file_size': row[6],
        })

    return sessions


def get_session_detail(conn: sqlite3.Connection, session_id: str) -> Optional[Dict]:
    """Get detailed information about a specific session."""
    cursor = conn.cursor()

    cursor.execute("""
        SELECT session_id, project_path, file_path, modified_date,
               summary_count, user_message_count, assistant_message_count,
               first_summary, all_summaries, first_user_message, topics, file_size
        FROM sessions
        WHERE session_id = ? OR session_id LIKE ?
    """, (session_id, f'{session_id}%'))

    row = cursor.fetchone()
    if not row:
        return None

    return {
        'session_id': row[0],
        'project_path': row[1],
        'file_path': row[2],
        'modified_date': row[3],
        'summary_count': row[4],
        'user_message_count': row[5],
        'assistant_message_count': row[6],
        'first_summary': row[7],
        'all_summaries': json.loads(row[8]) if row[8] else [],
        'first_user_message': row[9],
        'topics': json.loads(row[10]) if row[10] else [],
        'file_size': row[11],
    }


def get_topic_stats(conn: sqlite3.Connection) -> List[Tuple[str, int]]:
    """Get statistics on topics across all sessions."""
    cursor = conn.cursor()
    cursor.execute("""
        SELECT topic, COUNT(*) as count
        FROM session_topics
        GROUP BY topic
        ORDER BY count DESC
    """)
    return cursor.fetchall()


def print_session(session: Dict, verbose: bool = False):
    """Pretty print a session summary."""
    print(f"\n{'='*60}")
    print(f"Session: {session['session_id']}")
    print(f"Modified: {session['modified_date']}")
    print(f"Size: {session.get('file_size', 0) / 1024:.1f} KB")
    print(f"Messages: {session['user_message_count']} user messages")
    print(f"Topics: {', '.join(session['topics']) if session['topics'] else 'None detected'}")
    print(f"Summary: {session['first_summary'][:100]}..." if session['first_summary'] else "No summary")

    if verbose and 'all_summaries' in session:
        print(f"\nAll Summaries ({len(session['all_summaries'])}):")
        for i, s in enumerate(session['all_summaries'][:10], 1):
            print(f"  {i}. {s}")
        if len(session['all_summaries']) > 10:
            print(f"  ... and {len(session['all_summaries']) - 10} more")


def main():
    parser = argparse.ArgumentParser(description='Claude Code Session Manager')
    parser.add_argument('--version', '-V', action='version', version=f'%(prog)s {__version__}')
    parser.add_argument('command', choices=['scan', 'list', 'search', 'detail', 'topics', 'stats',
                                            'splittable', 'analyze-split', 'split',
                                            'extract', 'knowledge', 'context', 'handoff'],
                        help='Command to execute')
    parser.add_argument('--query', '-q', help='Search query or session ID')
    parser.add_argument('--topic', '-t', help='Filter by topic')
    parser.add_argument('--limit', '-l', type=int, default=20, help='Limit results')
    parser.add_argument('--verbose', '-v', action='store_true', help='Verbose output')
    parser.add_argument('--force', '-f', action='store_true', help='Force rescan all sessions')
    parser.add_argument('--output', '-o', help='Output directory for split sessions')
    parser.add_argument('--min-kb', type=int, default=100, help='Minimum session size in KB')
    parser.add_argument('--min-segment', type=int, default=5, help='Minimum messages per segment')
    parser.add_argument('--dry-run', '-n', action='store_true', help='Analyze without writing')

    args = parser.parse_args()

    # Initialize database
    SESSIONS_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = init_database(SESSIONS_DB)

    if args.command == 'scan':
        print("Scanning Claude Code sessions...")
        count = scan_sessions(conn, force_rescan=args.force)
        print(f"\nProcessed {count} sessions")

        # Show stats
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM sessions")
        total = cursor.fetchone()[0]
        print(f"Total sessions in database: {total}")

    elif args.command == 'list':
        sessions = list_sessions(conn, limit=args.limit, topic=args.topic)
        print(f"\nRecent Sessions (showing {len(sessions)}):")
        for s in sessions:
            print_session(s, verbose=args.verbose)

    elif args.command == 'search':
        if not args.query:
            print("Error: --query required for search")
            return
        sessions = search_sessions(conn, args.query, limit=args.limit)
        print(f"\nSearch Results for '{args.query}' ({len(sessions)} found):")
        for s in sessions:
            print_session(s, verbose=args.verbose)

    elif args.command == 'detail':
        if not args.query:
            print("Error: --query (session ID) required for detail")
            return
        session = get_session_detail(conn, args.query)
        if session:
            print_session(session, verbose=True)
        else:
            print(f"Session not found: {args.query}")

    elif args.command == 'topics':
        topics = get_topic_stats(conn)
        print("\nTopic Statistics:")
        print("-" * 40)
        for topic, count in topics:
            print(f"  {topic}: {count} sessions")

    elif args.command == 'stats':
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*), SUM(file_size), SUM(user_message_count) FROM sessions")
        row = cursor.fetchone()
        print("\nSession Statistics:")
        print("-" * 40)
        print(f"  Total Sessions: {row[0]}")
        print(f"  Total Size: {row[1] / (1024*1024):.1f} MB")
        print(f"  Total User Messages: {row[2]}")

        # Recent activity
        cursor.execute("""
            SELECT DATE(modified_date), COUNT(*)
            FROM sessions
            GROUP BY DATE(modified_date)
            ORDER BY DATE(modified_date) DESC
            LIMIT 7
        """)
        print("\nRecent Activity:")
        for date, count in cursor.fetchall():
            print(f"  {date}: {count} sessions")

    elif args.command in ('splittable', 'analyze-split', 'split'):
        # Import splitter module
        from session_splitter import (
            analyze_all_sessions, split_session, print_segment_analysis
        )

        home_project_dir = PROJECTS_DIR / "-home-kkman"
        output_dir = Path(args.output) if args.output else Path.home() / "projects/claude-session-manager/split-sessions"

        if args.command == 'splittable':
            print("Analyzing sessions for potential splitting...")
            results = analyze_all_sessions(home_project_dir, min_size_kb=args.min_kb)

            print(f"\nFound {len(results)} sessions with multiple projects:")
            for session_id, segments in sorted(results.items(), key=lambda x: -len(x[1])):
                projects = set(s['project'] for s in segments)
                total_msgs = sum(s['message_count'] for s in segments)
                print(f"\n  {session_id}")
                print(f"    Projects: {', '.join(sorted(projects))}")
                print(f"    Segments: {len(segments)}, Total messages: {total_msgs}")

        elif args.command == 'analyze-split':
            if not args.query:
                print("Error: --query (session ID) required for analyze-split")
                return

            # Find session file
            session_file = None
            for f in home_project_dir.glob(f"{args.query}*.jsonl"):
                session_file = f
                break

            if not session_file:
                print(f"Session not found: {args.query}")
                return

            results = split_session(session_file, output_dir,
                                   min_segment_size=args.min_segment, dry_run=True)
            print_segment_analysis(args.query, results)

        elif args.command == 'split':
            if not args.query:
                print("Error: --query (session ID) required for split")
                return

            # Find session file
            session_file = None
            for f in home_project_dir.glob(f"{args.query}*.jsonl"):
                session_file = f
                break

            if not session_file:
                print(f"Session not found: {args.query}")
                return

            results = split_session(session_file, output_dir,
                                   min_segment_size=args.min_segment, dry_run=args.dry_run)

            if args.dry_run:
                print("\n[DRY RUN] Would create the following segments:")
            else:
                print(f"\nCreated {len(results)} split sessions in {output_dir}:")

            print_segment_analysis(args.query, results)

    elif args.command in ('extract', 'knowledge', 'context', 'handoff'):
        # Import context manager
        from context_manager import (
            init_knowledge_db, KnowledgeExtractor, ContextInjector,
            KNOWLEDGE_DB
        )

        knowledge_conn = init_knowledge_db(KNOWLEDGE_DB)
        home_project_dir = PROJECTS_DIR / "-home-kkman"

        if args.command == 'extract':
            if not args.query:
                print("Error: --query (session ID) required for extract")
                conn.close()
                return

            # Find session file
            session_file = None
            for f in home_project_dir.glob(f"{args.query}*.jsonl"):
                session_file = f
                break

            if not session_file:
                print(f"Session not found: {args.query}")
                conn.close()
                return

            project = args.topic or 'general'
            extractor = KnowledgeExtractor(knowledge_conn)
            extracted = extractor.extract_from_session(session_file, project)
            extractor.store_knowledge(args.query, project, extracted)

            print(f"Extracted from {args.query}:")
            print(f"  Fixes: {len(extracted['fixes'])}")
            print(f"  Decisions: {len(extracted['decisions'])}")
            print(f"  Learnings: {len(extracted['learnings'])}")
            print(f"  Files touched: {len(extracted['files_touched'])}")

        elif args.command == 'knowledge':
            if not args.query:
                print("Error: --query required for knowledge search")
                conn.close()
                return

            injector = ContextInjector(knowledge_conn)
            results = injector.search_knowledge(args.query, args.topic, args.limit)

            print(f"\nKnowledge search for '{args.query}':")
            for r in results:
                print(f"\n[{r['category'].upper()}] {r['title']}")
                print(f"  Project: {r['project']}")
                print(f"  {r['content'][:200]}...")

        elif args.command == 'context':
            if not args.topic:
                print("Error: --topic (project name) required for context")
                conn.close()
                return

            injector = ContextInjector(knowledge_conn)
            context = injector.get_project_context(args.topic)

            if args.output:
                output_file = Path(args.output) / f"{args.topic}-context.md"
                output_file.parent.mkdir(parents=True, exist_ok=True)
                with open(output_file, 'w') as f:
                    f.write(context)
                print(f"Context written to: {output_file}")
            else:
                print(context)

        elif args.command == 'handoff':
            if not args.query:
                print("Error: --query (session ID) required for handoff")
                conn.close()
                return

            # Find session file
            session_file = None
            for f in home_project_dir.glob(f"{args.query}*.jsonl"):
                session_file = f
                break

            if not session_file:
                print(f"Session not found: {args.query}")
                conn.close()
                return

            injector = ContextInjector(knowledge_conn)
            handoff = injector.generate_handoff_notes(session_file)
            print(handoff)

        knowledge_conn.close()

    conn.close()


if __name__ == '__main__':
    main()
