#!/usr/bin/env python3
"""
Auto Context Injector

Automatically detects what project you're working in and generates
relevant context that can be injected into Claude Code sessions.

Usage:
  1. Run at session start: auto_context.py inject
  2. Run periodically: auto_context.py update
  3. Generate CLAUDE.md snippet: auto_context.py snippet
"""

import json
import os
import sys
from pathlib import Path
from datetime import datetime
import subprocess

# Add project dir to path
PROJECT_DIR = Path.home() / "projects/claude-session-manager"
sys.path.insert(0, str(PROJECT_DIR))

from context_manager import init_knowledge_db, ContextInjector, KNOWLEDGE_DB

# Project detection from working directory
PROJECT_PATHS = {
    'counts': ['Counts', 'counts'],
    'myadcampaigns': ['myadcampaigns', 'myadcampaign'],
    'zenith': ['goddardent-zenith', 'zenith'],
    'gemonitor': ['gemonitor', 'goddardent-monitor'],
    'cloudflare': ['.cloudflared'],
}


def detect_project_from_cwd() -> str:
    """Detect project from current working directory."""
    cwd = os.getcwd().lower()

    for project, paths in PROJECT_PATHS.items():
        for path in paths:
            if path.lower() in cwd:
                return project

    return 'general'


def get_recent_session_context(project: str, limit: int = 3) -> str:
    """Get context from recent sessions for this project."""
    import sqlite3

    sessions_db = PROJECT_DIR / "sessions.db"
    if not sessions_db.exists():
        return ""

    conn = sqlite3.connect(sessions_db)
    cursor = conn.cursor()

    # Get recent sessions for this project
    cursor.execute("""
        SELECT session_id, first_summary, all_summaries
        FROM sessions
        WHERE topics LIKE ?
        ORDER BY modified_date DESC
        LIMIT ?
    """, (f'%{project}%', limit))

    context_parts = []
    for row in cursor.fetchall():
        session_id, first_summary, all_summaries = row
        if first_summary:
            context_parts.append(f"- {first_summary}")

    conn.close()

    if context_parts:
        return "## Recent Work\n" + "\n".join(context_parts)
    return ""


def generate_auto_context() -> str:
    """Generate context based on current project detection."""
    project = detect_project_from_cwd()

    if not KNOWLEDGE_DB.exists():
        return f"# Project: {project}\n\nNo knowledge base found. Run: csm extract -q <session-id> -t {project}"

    conn = init_knowledge_db(KNOWLEDGE_DB)
    injector = ContextInjector(conn)

    # Get project-specific context
    context = injector.get_project_context(project)

    # Add recent session context
    recent = get_recent_session_context(project)
    if recent:
        context += f"\n\n{recent}"

    conn.close()

    return context


def generate_claude_md_snippet() -> str:
    """Generate a snippet that can be added to CLAUDE.md for auto-context."""
    project = detect_project_from_cwd()

    snippet = f"""
# Auto-Injected Project Context ({project})
# Generated: {datetime.now().isoformat()}

<project-context>
{generate_auto_context()}
</project-context>

## Quick Commands
- `csm knowledge -q "<issue>"` - Search past fixes
- `csm context -t {project}` - Full project context
- `csm handoff -q <session-id>` - Continue from session
"""
    return snippet


def inject_context_to_file(output_file: Path = None):
    """Inject context to a file that can be read by Claude Code."""
    context = generate_auto_context()

    if output_file is None:
        # Default to project-specific context file
        project = detect_project_from_cwd()
        output_file = PROJECT_DIR / "context-chains" / f"{project}-auto-context.md"

    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, 'w') as f:
        f.write(f"# Auto-Generated Context\n")
        f.write(f"# Generated: {datetime.now().isoformat()}\n")
        f.write(f"# Project: {detect_project_from_cwd()}\n\n")
        f.write(context)

    return output_file


def main():
    import argparse

    parser = argparse.ArgumentParser(description='Auto Context Injector')
    parser.add_argument('command', choices=['detect', 'inject', 'snippet', 'show'],
                        nargs='?', default='show',
                        help='Command: detect (show project), inject (write file), snippet (CLAUDE.md), show (print context)')
    parser.add_argument('--output', '-o', help='Output file path')

    args = parser.parse_args()

    if args.command == 'detect':
        project = detect_project_from_cwd()
        print(f"Detected project: {project}")

    elif args.command == 'inject':
        output = Path(args.output) if args.output else None
        output_file = inject_context_to_file(output)
        print(f"Context injected to: {output_file}")

    elif args.command == 'snippet':
        print(generate_claude_md_snippet())

    elif args.command == 'show':
        print(generate_auto_context())


if __name__ == '__main__':
    main()
