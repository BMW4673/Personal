#!/usr/bin/env python3
"""
FileBugLM CLI Runner (filebug_runner.py)
Autonomous command-line interface for FileBugLM scanning, archiving, and Smart Folder generation.
Designed for both interactive use and automated macOS launchd scheduling.
"""

import argparse
from filebug_core import (
    scan_and_organize_icloud,
    sync_dynamic_smart_folders,
    get_db_connection,
    WATCH_DIR,
    ARCHIVE_DIR,
    SMART_FOLDERS_DIR,
)


def print_stats():
    conn = get_db_connection()
    cursor = conn.cursor()
    print("📊 --- FileBugLM Index Statistics ---")
    try:
        cursor.execute("SELECT status, COUNT(*) FROM files GROUP BY status")
        rows = cursor.fetchall()
        if rows:
            for status, count in rows:
                print(f"  • {status:<20}: {count} files")
        else:
            print("  (Database index is currently empty)")

        cursor.execute("SELECT COUNT(*) FROM tags WHERE is_suggested = 0")
        approved_tags = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM tags WHERE is_suggested = 1")
        suggested_tags = cursor.fetchone()[0]
        print(f"  • Approved Tags       : {approved_tags}")
        print(f"  • Pending Suggestions : {suggested_tags}")
    except Exception:
        print("  (Database index has not been initialized yet)")
    finally:
        conn.close()

    print("\n📂 Configured Storage Locations:")
    print(f"  • Watch Root     : {WATCH_DIR}")
    print(f"  • Archive Vault  : {ARCHIVE_DIR}")
    print(f"  • Smart Folders  : {SMART_FOLDERS_DIR}")


def main():
    parser = argparse.ArgumentParser(
        description="FileBugLM: Autonomous macOS Document Tagging, Archiving & Smart Folder Engine"
    )
    parser.add_argument("--scan", action="store_true", help="Execute full autonomous scan, deduplication, version archiving, and tagging")
    parser.add_argument("--dry-run", action="store_true", help="Perform scan and analysis in simulation mode without altering files")
    parser.add_argument("--sync-folders", action="store_true", help="Regenerate all dynamic macOS Finder Smart Folders in '!Smart Folders'")
    parser.add_argument("--stats", action="store_true", help="Display current indexing and classification statistics")
    parser.add_argument("--dir", type=str, default=None, help="Target specific folder to scan")
    parser.add_argument("--shallow", "--root-only", action="store_true", help="Scan only the target directory without recursing into subdirectories")
    parser.add_argument("--force", "--reindex", action="store_true", help="Force re-evaluation and re-tagging of all files")

    args = parser.parse_args()

    if args.stats:
        print_stats()
        return

    if args.sync_folders:
        print("🔄 Regenerating dynamic Smart Folders from active tag taxonomy...")
        count = sync_dynamic_smart_folders()
        print(f"✅ Generated {count} dynamic Finder Smart Folders in '!Smart Folders'.")
        return

    if args.scan or args.dry_run:
        scan_and_organize_icloud(scan_dir=args.dir, dry_run=args.dry_run, shallow=args.shallow, force=args.force)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
