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
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import hashlib

# Paths
CLAUDE_DIR = Path.home() / ".claude"
PROJECT_DIR = Path.home() / "projects/claude-session-manager"
KNOWLEDGE_DB = PROJECT_DIR / "knowledge.db"
CONTEXT_DIR = PROJECT_DIR / "context-chains"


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

    conn.commit()
    return conn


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
        """Extract knowledge from a session file."""
        results = {
            'fixes': [],
            'decisions': [],
            'learnings': [],
            'files_touched': set(),
            'summary': '',
        }

        messages = []
        summaries = []

        with open(session_file, 'r', encoding='utf-8') as f:
            for line in f:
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
                                            # Track files being edited
                                            tool_input = c.get('input', {})
                                            if 'file_path' in tool_input:
                                                results['files_touched'].add(tool_input['file_path'])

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

        # Use summaries as the session summary
        results['summary'] = ' | '.join(summaries[:10]) if summaries else ''
        results['files_touched'] = list(results['files_touched'])

        return results

    def store_knowledge(self, session_id: str, project: str, extracted: Dict):
        """Store extracted knowledge in the database."""
        cursor = self.conn.cursor()

        # Store fixes
        for fix in extracted['fixes'][:20]:  # Limit to avoid noise
            cursor.execute("""
                INSERT INTO knowledge (session_id, project, category, title, content, keywords)
                VALUES (?, ?, 'fix', ?, ?, ?)
            """, (session_id, project, fix[:100], fix, self._extract_keywords(fix)))

        # Store decisions
        for decision in extracted['decisions'][:10]:
            cursor.execute("""
                INSERT INTO knowledge (session_id, project, category, title, content, keywords)
                VALUES (?, ?, 'decision', ?, ?, ?)
            """, (session_id, project, decision[:100], decision, self._extract_keywords(decision)))

        # Store learnings
        for learning in extracted['learnings'][:10]:
            cursor.execute("""
                INSERT INTO knowledge (session_id, project, category, title, content, keywords)
                VALUES (?, ?, 'learning', ?, ?, ?)
            """, (session_id, project, learning[:100], learning, self._extract_keywords(learning)))

        # Store context snapshot
        cursor.execute("""
            INSERT OR REPLACE INTO context_snapshots
            (session_id, project, summary, active_files, recent_changes)
            VALUES (?, ?, ?, ?, ?)
        """, (
            session_id,
            project,
            extracted['summary'],
            json.dumps(extracted['files_touched']),
            json.dumps(extracted['fixes'][:5])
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
            FROM knowledge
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
                "UPDATE knowledge SET access_count = access_count + 1, last_accessed = ? WHERE id = ?",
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
