#!/bin/bash
# Auto-update Claude Code context
# Runs via cron every 30 minutes - uses hash cache to skip unchanged sessions

# Get the directory where this script lives
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 2026-12-05: single-run guard - the incremental bootstrap pass can exceed the
# 30-min cron cadence; a second concurrent extractor would double-chew and race
# on the byte-offset checkpoints. Overlapping ticks exit immediately.
exec 9>"$SCRIPT_DIR/.update-context.lock"
if ! flock -n 9; then
    echo "$(date): previous run still active - skipping this tick" >> "$SCRIPT_DIR/update.log"
    exit 0
fi

# First scan for new sessions (quick)
python3 session_manager.py scan >/dev/null 2>&1

# Extract knowledge from changed sessions only, update CLAUDE.md
OUTPUT=$(python3 auto_inject_context.py --extract --hours 48 --quiet 2>&1)

# Only log if something was processed
if [ -n "$OUTPUT" ]; then
    echo "$(date): $OUTPUT" >> "$SCRIPT_DIR/update.log"
fi
