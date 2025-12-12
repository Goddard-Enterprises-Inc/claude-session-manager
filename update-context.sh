#!/bin/bash
# Auto-update Claude Code context
# Runs via cron every 30 minutes - uses hash cache to skip unchanged sessions

# Get the directory where this script lives
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# First scan for new sessions (quick)
python3 session_manager.py scan >/dev/null 2>&1

# Extract knowledge from changed sessions only, update CLAUDE.md
OUTPUT=$(python3 auto_inject_context.py --extract --hours 48 --quiet 2>&1)

# Only log if something was processed
if [ -n "$OUTPUT" ]; then
    echo "$(date): $OUTPUT" >> "$SCRIPT_DIR/update.log"
fi
