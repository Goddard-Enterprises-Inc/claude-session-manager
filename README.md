# Claude Session Manager

[![Version](https://img.shields.io/badge/version-0.95.0-blue.svg)](https://github.com/KGoddardAdmin/claude-session-manager/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.6+](https://img.shields.io/badge/python-3.6+-green.svg)](https://www.python.org/downloads/)

Automatic context management for Claude Code sessions. Extracts knowledge from past sessions and injects it into new sessions to prevent repeated mistakes.

## Features

- **Session Indexing**: Catalog all Claude Code sessions with metadata and topics
- **Session Splitting**: Split multi-project sessions into focused segments
- **Knowledge Extraction**: Extract fixes, decisions, and learnings from sessions
- **Auto-Context Injection**: Automatically update CLAUDE.md with relevant context
- **Hash-based Caching**: Only process changed sessions (fast 30-minute cron runs)

## Requirements

- **Python 3.6+** (uses only standard library - no pip dependencies)
- **Claude Code** installed (`~/.claude/` directory exists)
- **Linux/macOS** (cron for auto-updates)

## Quick Start

```bash
# Clone the repository
git clone https://github.com/KGoddardAdmin/claude-session-manager.git ~/projects/claude-session-manager

# Run the setup script (creates DBs, symlinks, offers cron setup)
cd ~/projects/claude-session-manager
python3 setup.py          # Interactive mode
# or
python3 setup.py --auto   # Fully automated, no prompts
```

The setup script will:
1. Create SQLite databases (`sessions.db`, `knowledge.db`)
2. Create required directories
3. Set up the `csm` CLI command
4. Scan your existing Claude Code sessions
5. Offer to extract knowledge from all sessions
6. Offer to configure cron jobs for auto-updates

## Manual Installation

If you prefer manual setup:

```bash
# Clone
git clone https://github.com/KGoddardAdmin/claude-session-manager.git ~/projects/claude-session-manager
cd ~/projects/claude-session-manager

# Create symlink for CLI
mkdir -p ~/.local/bin
ln -sf $(pwd)/csm ~/.local/bin/csm

# Initialize databases and scan sessions
csm scan

# Extract knowledge from all sessions
python3 bulk_extract.py --force --update-claude

# Setup cron jobs (recommended)
crontab -e
# Add these lines:
# */30 * * * * /home/YOUR_USER/projects/claude-session-manager/update-context.sh
# 0 2 * * * /home/YOUR_USER/projects/claude-session-manager/backup-db.sh
```

## Usage

### Session Management
```bash
csm scan                    # Index all sessions
csm list                    # List recent sessions
csm search -q "term"        # Search sessions
csm stats                   # Statistics
```

### Knowledge Management
```bash
csm knowledge -q "query"    # Search past fixes
csm context -t <project>    # Get project context
csm extract -q <id> -t proj # Extract from session
```

### Session Splitting
```bash
csm splittable              # Find splittable sessions
csm split -q <id>           # Split by project
```

## How It Works

1. **Every 30 minutes** (cron): Scans for changed sessions, extracts knowledge
2. **Hash cache**: Skips unchanged sessions (< 0.5s when nothing new)
3. **CLAUDE.md injection**: Updates context section Claude reads at session start

## Files

| File | Purpose |
|------|---------|
| `session_manager.py` | Main CLI |
| `context_manager.py` | Knowledge extraction |
| `auto_inject_context.py` | CLAUDE.md auto-update |
| `session_splitter.py` | Session splitting |
| `bulk_extract.py` | One-time full extraction |

## Databases (not in git, backed up separately)

- `sessions.db` - Session index
- `knowledge.db` - Extracted knowledge
- `session_hashes.json` - Change detection cache
