#!/usr/bin/env python3
"""
Claude Session Manager - Setup Script

Run this after cloning to:
1. Create required databases
2. Create necessary directories
3. Set up CLI symlink
4. Configure cron jobs (optional)
5. Run initial session scan

Usage:
  python3 setup.py          # Interactive mode
  python3 setup.py --auto   # Fully automated, no prompts
"""

import os
import sys
import subprocess
import argparse
from pathlib import Path

# Paths
PROJECT_DIR = Path(__file__).parent.resolve()
HOME = Path.home()
CLAUDE_DIR = HOME / ".claude"
LOCAL_BIN = HOME / ".local" / "bin"

# Global flag for auto mode
AUTO_MODE = False


def print_header(msg):
    print(f"\n{'='*60}")
    print(f"  {msg}")
    print('='*60)


def print_step(msg):
    print(f"\n→ {msg}")


def print_success(msg):
    print(f"  ✓ {msg}")


def print_warning(msg):
    print(f"  ⚠ {msg}")


def print_error(msg):
    print(f"  ✗ {msg}")


def run_command(cmd, check=True):
    """Run a shell command and return success status."""
    try:
        subprocess.run(cmd, shell=True, check=check, capture_output=True, text=True)
        return True
    except subprocess.CalledProcessError:
        return False


def create_databases():
    """Initialize the SQLite databases."""
    print_step("Creating databases...")

    # Import and initialize sessions database
    sys.path.insert(0, str(PROJECT_DIR))
    from session_manager import init_database, SESSIONS_DB

    SESSIONS_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = init_database(SESSIONS_DB)
    conn.close()
    print_success(f"Created {SESSIONS_DB}")

    # Initialize knowledge database
    from context_manager import init_knowledge_db, KNOWLEDGE_DB

    conn = init_knowledge_db(KNOWLEDGE_DB)
    conn.close()
    print_success(f"Created {KNOWLEDGE_DB}")


def create_directories():
    """Create required directories."""
    print_step("Creating directories...")

    dirs = [
        PROJECT_DIR / "split-sessions",
        PROJECT_DIR / "context-chains",
        HOME / "backups" / "claude-session-manager",
    ]

    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
        print_success(f"Created {d}")


def setup_cli_symlink():
    """Create symlink for csm command."""
    print_step("Setting up CLI...")

    LOCAL_BIN.mkdir(parents=True, exist_ok=True)
    csm_link = LOCAL_BIN / "csm"
    csm_script = PROJECT_DIR / "csm"

    if csm_link.exists() or csm_link.is_symlink():
        csm_link.unlink()

    csm_link.symlink_to(csm_script)
    print_success(f"Created symlink: {csm_link} -> {csm_script}")

    # Check if LOCAL_BIN is in PATH
    if str(LOCAL_BIN) not in os.environ.get('PATH', ''):
        print_warning(f"Add {LOCAL_BIN} to your PATH if not already present")


def check_claude_dir():
    """Check if Claude Code directory exists."""
    print_step("Checking Claude Code installation...")

    if not CLAUDE_DIR.exists():
        print_warning(f"Claude directory not found at {CLAUDE_DIR}")
        print_warning("Install Claude Code first, then re-run setup")
        return False

    projects_dir = CLAUDE_DIR / "projects"
    if not projects_dir.exists():
        print_warning(f"No sessions found at {projects_dir}")
        print_warning("Run some Claude Code sessions first, then scan")
        return False

    print_success(f"Found Claude Code at {CLAUDE_DIR}")
    return True


def prompt(message, default='n'):
    """Prompt user or return default in auto mode."""
    if AUTO_MODE:
        return 'y' if default.lower() == 'y' else default.lower()
    return input(message).strip().lower() or default.lower()


def setup_cron_jobs():
    """Offer to set up cron jobs."""
    print_step("Cron job setup...")

    print("\nRecommended cron jobs:")
    print(f"  */30 * * * * {PROJECT_DIR}/update-context.sh  # Auto-context every 30 min")
    print(f"  0 2 * * * {PROJECT_DIR}/backup-db.sh          # Daily backup at 2 AM")

    response = prompt("\nAdd these cron jobs? [y/N]: ", 'y' if AUTO_MODE else 'n')

    if response == 'y':
        # Get existing crontab
        result = subprocess.run("crontab -l 2>/dev/null", shell=True, capture_output=True, text=True)
        existing = result.stdout

        # Check if already present
        if "update-context.sh" in existing:
            print_warning("update-context.sh already in crontab")
        else:
            new_cron = f"*/30 * * * * {PROJECT_DIR}/update-context.sh"
            subprocess.run(f'(crontab -l 2>/dev/null; echo "{new_cron}") | crontab -', shell=True)
            print_success("Added update-context.sh to crontab")

        if "backup-db.sh" in existing:
            print_warning("backup-db.sh already in crontab")
        else:
            new_cron = f"0 2 * * * {PROJECT_DIR}/backup-db.sh"
            subprocess.run(f'(crontab -l 2>/dev/null; echo "{new_cron}") | crontab -', shell=True)
            print_success("Added backup-db.sh to crontab")
    else:
        print("  Skipped cron setup. Add manually if desired.")


def run_initial_scan():
    """Run initial session scan."""
    print_step("Running initial session scan...")

    result = subprocess.run(
        f"python3 {PROJECT_DIR}/session_manager.py scan",
        shell=True, capture_output=True, text=True
    )

    if result.returncode == 0:
        # Extract session count from output
        for line in result.stdout.split('\n'):
            if 'Total sessions' in line or 'Processed' in line:
                print_success(line.strip())
    else:
        print_warning("Scan completed with warnings")
        if result.stderr:
            print(f"  {result.stderr[:200]}")


def run_bulk_extract():
    """Offer to run bulk knowledge extraction."""
    print_step("Knowledge extraction...")

    response = prompt("\nRun bulk knowledge extraction from all sessions? [y/N]: ", 'y' if AUTO_MODE else 'n')

    if response == 'y':
        print("  This may take a few minutes...")
        result = subprocess.run(
            f"python3 {PROJECT_DIR}/bulk_extract.py --force --update-claude",
            shell=True, capture_output=True, text=True
        )

        for line in result.stdout.split('\n'):
            if line.strip() and not line.startswith('['):
                print_success(line.strip())
    else:
        print("  Skipped. Run later with: python3 bulk_extract.py --force --update-claude")


def setup_claude_md_injection():
    """Set up auto-context injection in CLAUDE.md."""
    print_step("Setting up CLAUDE.md auto-injection...")

    claude_md = CLAUDE_DIR / "CLAUDE.md"

    if not claude_md.exists():
        print_warning(f"CLAUDE.md not found at {claude_md}")
        print_warning("Create it or run Claude Code once first")
        return

    # Check if markers already exist
    content = claude_md.read_text()
    if "AUTO-CONTEXT-START" in content:
        print_success("Auto-context section already present in CLAUDE.md")
    else:
        response = prompt("\nAdd auto-context section to CLAUDE.md? [Y/n]: ", 'y')

        if response != 'n':
            result = subprocess.run(
                f"python3 {PROJECT_DIR}/auto_inject_context.py",
                shell=True, capture_output=True, text=True
            )
            if result.returncode == 0:
                print_success("Added auto-context section to CLAUDE.md")
            else:
                print_error("Failed to update CLAUDE.md")
        else:
            print("  Skipped. Run later with: python3 auto_inject_context.py")


def print_summary():
    """Print setup summary."""
    print_header("Setup Complete!")

    print("""
Usage:
  csm scan                    # Index sessions
  csm list                    # List recent sessions
  csm search -q "term"        # Search sessions
  csm knowledge -q "query"    # Search past fixes
  csm context -t <project>    # Get project context

Auto-updates:
  - Context injection runs every 30 minutes (if cron enabled)
  - Database backup runs daily at 2 AM (if cron enabled)

Manual commands:
  python3 bulk_extract.py --force    # Rebuild knowledge base
  ./update-context.sh                # Force context update
  ./backup-db.sh                     # Manual backup

Documentation:
  See README.md for full documentation
""")


def main():
    global AUTO_MODE

    parser = argparse.ArgumentParser(description="Claude Session Manager Setup")
    parser.add_argument('--auto', action='store_true',
                        help='Fully automated setup, no prompts (uses sensible defaults)')
    args = parser.parse_args()

    AUTO_MODE = args.auto

    if AUTO_MODE:
        print_header("Claude Session Manager Setup (Automated)")
    else:
        print_header("Claude Session Manager Setup")

    # Check prerequisites
    has_claude = check_claude_dir()

    # Create databases
    create_databases()

    # Create directories
    create_directories()

    # Setup CLI
    setup_cli_symlink()

    if has_claude:
        # Run initial scan
        run_initial_scan()

        # Setup CLAUDE.md injection
        setup_claude_md_injection()

        # Offer bulk extraction
        run_bulk_extract()

    # Setup cron
    setup_cron_jobs()

    # Print summary
    print_summary()


if __name__ == '__main__':
    main()
