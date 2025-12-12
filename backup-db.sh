#!/bin/bash
# Daily backup of Claude Session Manager databases
# Run via cron: 0 2 * * * /home/kkman/projects/claude-session-manager/backup-db.sh

BACKUP_DIR="/home/kkman/backups/claude-session-manager"
SOURCE_DIR="/home/kkman/projects/claude-session-manager"
DATE=$(date +%Y%m%d)
KEEP_DAYS=30

# Create backup directory
mkdir -p "$BACKUP_DIR"

# Backup databases with date suffix
cp "$SOURCE_DIR/sessions.db" "$BACKUP_DIR/sessions-$DATE.db"
cp "$SOURCE_DIR/knowledge.db" "$BACKUP_DIR/knowledge-$DATE.db"
cp "$SOURCE_DIR/session_hashes.json" "$BACKUP_DIR/session_hashes-$DATE.json"

# Compress older backups (older than 1 day)
find "$BACKUP_DIR" -name "*.db" -mtime +1 -exec gzip -f {} \; 2>/dev/null
find "$BACKUP_DIR" -name "*.json" -mtime +1 -exec gzip -f {} \; 2>/dev/null

# Delete backups older than KEEP_DAYS
find "$BACKUP_DIR" -name "*.gz" -mtime +$KEEP_DAYS -delete 2>/dev/null
find "$BACKUP_DIR" -name "*.db" -mtime +$KEEP_DAYS -delete 2>/dev/null
find "$BACKUP_DIR" -name "*.json" -mtime +$KEEP_DAYS -delete 2>/dev/null

# Log
echo "$(date): Backed up databases to $BACKUP_DIR" >> "$SOURCE_DIR/backup.log"

# Show backup size
du -sh "$BACKUP_DIR" | awk '{print "Backup directory size: " $1}'
