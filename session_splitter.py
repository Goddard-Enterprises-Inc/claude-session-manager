#!/usr/bin/env python3
"""
Session Splitter - Split multi-project sessions into focused segments.

Analyzes session files and identifies project boundaries based on:
1. Summary topic changes
2. Working directory changes
3. Distinct conversation segments

Creates new session files organized by detected project/topic.
"""

import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from collections import defaultdict
import sqlite3

# Project detection patterns - maps keywords to project names
PROJECT_PATTERNS = {
    'zenith': [r'\bzenith\b', r'\bgoddardent[-\s]?zenith\b'],
    'counts': [r'\bcounts\b', r'counts[-\s]?platform\b', r'counts[-\s]?dashboard\b'],
    'myadcampaigns': [r'\bmyadcampaigns\b', r'\bad[-\s]?copy\b', r'\bdashboard\b.*campaign'],
    'clickhouse': [r'\bclickhouse\b', r'\bdata[-\s]?import\b', r'\btable[-\s]?optimization\b'],
    'gemonitor': [r'\bgemonitor\b', r'\bgoddardent[-\s]?monitor\b', r'\bgpu[-\s]?monitor\b', r'\bsystray\b'],
    'btrfs-maintenance': [r'\bbtrfs\b', r'\braid\b', r'\bscrub\b', r'\bnvme\b'],
    'cloudflare': [r'\bcloudflare\b', r'\btunnel\b', r'\bvirthosts\b'],
    'azure': [r'\bazure\b', r'\bsubscription\b.*cost\b'],
    'flask': [r'\bflask\b', r'\bjinja\b', r'\bfastcgi\b'],
    'hardware': [r'\bthreadripper\b', r'\bserver[-\s]?build\b', r'\bhardware\b'],
    'git-ops': [r'\bgit[-\s]?commit\b', r'\bgit[-\s]?push\b', r'\bgit[-\s]?sync\b'],
    'debugging': [r'\bfix\b.*\berror\b', r'\bdebug\b', r'\btroubleshoot\b'],
}


def detect_project_from_summary(summary: str) -> str:
    """Detect which project a summary belongs to based on keywords."""
    summary_lower = summary.lower()

    for project, patterns in PROJECT_PATTERNS.items():
        for pattern in patterns:
            if re.search(pattern, summary_lower, re.IGNORECASE):
                return project

    return 'general'


def detect_project_from_cwd(cwd: str) -> Optional[str]:
    """Detect project from working directory path."""
    cwd_lower = cwd.lower()

    project_paths = {
        'zenith': ['goddardent-zenith', 'zenith'],
        'counts': ['counts', 'counts-platform'],
        'myadcampaigns': ['myadcampaigns', 'myadcampaign'],
        'gemonitor': ['gemonitor', 'goddardent-monitor'],
    }

    for project, paths in project_paths.items():
        for path in paths:
            if path in cwd_lower:
                return project

    return None


class SessionSegment:
    """Represents a contiguous segment of work on a single project."""

    def __init__(self, project: str, start_idx: int):
        self.project = project
        self.start_idx = start_idx
        self.end_idx = start_idx
        self.summaries: List[str] = []
        self.messages: List[Dict] = []
        self.message_count = 0
        self.first_timestamp: Optional[str] = None
        self.last_timestamp: Optional[str] = None

    def add_message(self, msg: Dict, idx: int):
        """Add a message to this segment."""
        self.messages.append(msg)
        self.end_idx = idx
        self.message_count += 1

        timestamp = msg.get('timestamp')
        if timestamp:
            if not self.first_timestamp:
                self.first_timestamp = timestamp
            self.last_timestamp = timestamp

    def add_summary(self, summary: str):
        """Add a summary to this segment."""
        if summary and summary not in self.summaries:
            self.summaries.append(summary)

    def to_dict(self) -> Dict:
        return {
            'project': self.project,
            'start_idx': self.start_idx,
            'end_idx': self.end_idx,
            'message_count': self.message_count,
            'summary_count': len(self.summaries),
            'first_summary': self.summaries[0] if self.summaries else None,
            'summaries': self.summaries[:10],  # First 10
            'first_timestamp': self.first_timestamp,
            'last_timestamp': self.last_timestamp,
        }


def analyze_session_segments(session_file: Path, min_segment_size: int = 3) -> List[SessionSegment]:
    """
    Analyze a session file and identify project segments.

    Args:
        session_file: Path to the session JSONL file
        min_segment_size: Minimum messages to consider a segment (default 3)

    Returns:
        List of SessionSegment objects representing distinct work segments
    """
    segments: List[SessionSegment] = []
    current_segment: Optional[SessionSegment] = None
    current_project = 'general'

    all_messages = []

    # First pass: load all messages
    with open(session_file, 'r', encoding='utf-8') as f:
        for line in f:
            try:
                data = json.loads(line.strip())
                all_messages.append(data)
            except json.JSONDecodeError:
                continue

    # Second pass: segment by project
    for idx, msg in enumerate(all_messages):
        msg_type = msg.get('type')
        detected_project = None

        # Detect project from summary
        if msg_type == 'summary':
            summary = msg.get('summary', '')
            detected_project = detect_project_from_summary(summary)

            if current_segment:
                current_segment.add_summary(summary)

        # Detect project from working directory
        elif msg_type in ('user', 'assistant'):
            cwd = msg.get('cwd', '')
            if cwd:
                cwd_project = detect_project_from_cwd(cwd)
                if cwd_project:
                    detected_project = cwd_project

        # Handle project transitions
        if detected_project and detected_project != current_project:
            # Save current segment if it has enough messages
            if current_segment and current_segment.message_count >= min_segment_size:
                segments.append(current_segment)

            # Start new segment
            current_project = detected_project
            current_segment = SessionSegment(current_project, idx)

        # Ensure we have a segment
        if not current_segment:
            current_segment = SessionSegment(current_project, idx)

        # Add message to current segment
        if msg_type in ('user', 'assistant', 'summary'):
            current_segment.add_message(msg, idx)

    # Don't forget the last segment
    if current_segment and current_segment.message_count >= min_segment_size:
        segments.append(current_segment)

    return segments


def merge_small_segments(segments: List[SessionSegment], min_size: int = 5) -> List[SessionSegment]:
    """Merge small segments into adjacent ones."""
    if len(segments) <= 1:
        return segments

    merged = []
    current = segments[0]

    for next_seg in segments[1:]:
        # Merge if current is too small or same project
        if current.message_count < min_size or current.project == next_seg.project:
            # Merge into current
            current.messages.extend(next_seg.messages)
            current.summaries.extend(next_seg.summaries)
            current.end_idx = next_seg.end_idx
            current.message_count += next_seg.message_count
            if next_seg.last_timestamp:
                current.last_timestamp = next_seg.last_timestamp
        else:
            merged.append(current)
            current = next_seg

    merged.append(current)
    return merged


def generate_split_session_id(original_id: str, project: str, segment_num: int) -> str:
    """Generate a new session ID for a split segment."""
    # Use first 8 chars of original + project + segment number
    short_id = original_id[:8] if len(original_id) > 8 else original_id
    return f"{short_id}-{project}-{segment_num:02d}"


def write_split_session(
    segment: SessionSegment,
    output_dir: Path,
    original_session_id: str,
    segment_num: int
) -> Path:
    """Write a segment to a new session file."""
    new_session_id = generate_split_session_id(original_session_id, segment.project, segment_num)
    output_file = output_dir / f"{new_session_id}.jsonl"

    with open(output_file, 'w', encoding='utf-8') as f:
        for msg in segment.messages:
            f.write(json.dumps(msg) + '\n')

    return output_file


def split_session(
    session_file: Path,
    output_dir: Path,
    min_segment_size: int = 5,
    dry_run: bool = True
) -> List[Dict]:
    """
    Split a session file into multiple project-focused sessions.

    Args:
        session_file: Path to source session file
        output_dir: Directory to write split sessions
        min_segment_size: Minimum messages per segment
        dry_run: If True, analyze only without writing files

    Returns:
        List of dictionaries describing the split segments
    """
    original_id = session_file.stem

    # Analyze segments
    segments = analyze_session_segments(session_file, min_segment_size=3)
    segments = merge_small_segments(segments, min_size=min_segment_size)

    results = []

    for i, segment in enumerate(segments, 1):
        result = segment.to_dict()
        result['original_session'] = original_id
        result['segment_number'] = i
        result['new_session_id'] = generate_split_session_id(original_id, segment.project, i)

        if not dry_run:
            output_dir.mkdir(parents=True, exist_ok=True)
            output_path = write_split_session(segment, output_dir, original_id, i)
            result['output_file'] = str(output_path)

        results.append(result)

    return results


def analyze_all_sessions(
    sessions_dir: Path,
    min_size_kb: int = 100
) -> Dict[str, List[Dict]]:
    """
    Analyze all sessions and identify which ones should be split.

    Args:
        sessions_dir: Directory containing session JSONL files
        min_size_kb: Only analyze sessions larger than this size

    Returns:
        Dictionary mapping session IDs to their segment analysis
    """
    results = {}

    for session_file in sessions_dir.glob("*.jsonl"):
        # Skip small files
        if session_file.stat().st_size < min_size_kb * 1024:
            continue

        # Skip agent sessions (sub-sessions)
        if session_file.stem.startswith('agent-'):
            continue

        segments = analyze_session_segments(session_file)
        segments = merge_small_segments(segments)

        # Only report if multiple distinct projects
        unique_projects = set(s.project for s in segments)
        if len(unique_projects) > 1:
            results[session_file.stem] = [s.to_dict() for s in segments]

    return results


def print_segment_analysis(session_id: str, segments: List[Dict]):
    """Pretty print segment analysis."""
    print(f"\n{'='*60}")
    print(f"Session: {session_id}")
    print(f"Segments: {len(segments)}")
    print("-" * 60)

    for seg in segments:
        print(f"\n  [{seg['segment_number']:02d}] Project: {seg['project']}")
        print(f"      Messages: {seg['message_count']}")
        print(f"      Summaries: {seg['summary_count']}")
        if seg['first_summary']:
            print(f"      First: {seg['first_summary'][:60]}...")
        print(f"      New ID: {seg['new_session_id']}")


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='Session Splitter - Split multi-project sessions')
    parser.add_argument('command', choices=['analyze', 'split', 'list-splittable'],
                        help='Command to execute')
    parser.add_argument('--session', '-s', help='Session ID to analyze/split')
    parser.add_argument('--output', '-o', help='Output directory for split sessions',
                        default=str(Path.home() / 'projects/claude-session-manager/split-sessions'))
    parser.add_argument('--min-size', type=int, default=5, help='Minimum messages per segment')
    parser.add_argument('--dry-run', '-n', action='store_true', help='Analyze without writing')
    parser.add_argument('--min-kb', type=int, default=100, help='Minimum session size in KB')

    args = parser.parse_args()

    CLAUDE_DIR = Path.home() / ".claude"
    PROJECTS_DIR = CLAUDE_DIR / "projects" / "-home-kkman"

    if args.command == 'list-splittable':
        print("Analyzing sessions for potential splitting...")
        results = analyze_all_sessions(PROJECTS_DIR, min_size_kb=args.min_kb)

        print(f"\nFound {len(results)} sessions with multiple projects:")
        for session_id, segments in sorted(results.items(), key=lambda x: -len(x[1])):
            projects = set(s['project'] for s in segments)
            total_msgs = sum(s['message_count'] for s in segments)
            print(f"\n  {session_id}")
            print(f"    Projects: {', '.join(sorted(projects))}")
            print(f"    Segments: {len(segments)}, Total messages: {total_msgs}")

    elif args.command == 'analyze':
        if not args.session:
            print("Error: --session required for analyze")
            exit(1)

        # Find session file
        session_file = None
        for f in PROJECTS_DIR.glob(f"{args.session}*.jsonl"):
            session_file = f
            break

        if not session_file:
            print(f"Session not found: {args.session}")
            exit(1)

        results = split_session(session_file, Path(args.output),
                               min_segment_size=args.min_size, dry_run=True)

        print_segment_analysis(args.session, results)

    elif args.command == 'split':
        if not args.session:
            print("Error: --session required for split")
            exit(1)

        # Find session file
        session_file = None
        for f in PROJECTS_DIR.glob(f"{args.session}*.jsonl"):
            session_file = f
            break

        if not session_file:
            print(f"Session not found: {args.session}")
            exit(1)

        output_dir = Path(args.output)
        results = split_session(session_file, output_dir,
                               min_segment_size=args.min_size, dry_run=args.dry_run)

        if args.dry_run:
            print("\n[DRY RUN] Would create the following segments:")
        else:
            print(f"\nCreated {len(results)} split sessions in {output_dir}:")

        print_segment_analysis(args.session, results)
