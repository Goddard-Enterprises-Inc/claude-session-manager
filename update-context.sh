#!/bin/bash
# Auto-update Claude Code context
# Runs via cron every 30 minutes - uses hash cache to skip unchanged sessions

cd /home/kkman/projects/claude-session-manager

# First scan for new sessions (quick)
python3 session_manager.py scan >/dev/null 2>&1

# Extract knowledge from changed sessions only, update CLAUDE.md
OUTPUT=$(python3 auto_inject_context.py --extract --hours 48 --quiet 2>&1)

# Only log if something was processed
if [ -n "$OUTPUT" ]; then
    echo "$(date): $OUTPUT" >> /home/kkman/projects/claude-session-manager/update.log
fi
