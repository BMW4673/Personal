#!/usr/bin/env python3
"""Remove macOS Finder tags from non-user files recorded in the FileBugLM index."""

import os
import sqlite3
import subprocess

from filebug_core import DB_PATH, TAG_EXE, ALLOWED_EXTENSIONS


def cleanup_tags():
    print("🧹 Starting cleanup of errantly tagged non-user files...")

    if not os.path.exists(DB_PATH):
        print(f"❌ Database not found at {DB_PATH}")
        return

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("SELECT filepath, tags FROM files WHERE status = 'processed'")
    rows = cursor.fetchall()

    cleaned_count = 0
    removed_db_count = 0

    for filepath, _ in rows:
        ext = filepath.lower().split('.')[-1] if '.' in filepath else ''

        if ext not in ALLOWED_EXTENSIONS:
            print(f"⚠️  Cleaning up non-user file: {filepath}")

            if os.path.exists(filepath) and TAG_EXE and os.path.exists(TAG_EXE):
                try:
                    subprocess.run([TAG_EXE, '-r', '*', filepath], check=True)
                    cleaned_count += 1
                except Exception as e:
                    print(f"   ❌ Error removing tags from {filepath}: {e}")
            elif not os.path.exists(filepath):
                print("   ℹ️  File no longer exists on disk.")

            cursor.execute("UPDATE files SET status = 'ignored', tags = NULL WHERE filepath = ?", (filepath,))
            removed_db_count += 1

    conn.commit()
    conn.close()

    print("\n✨ Cleanup Complete!")
    print(f"✅ Tags removed from {cleaned_count} files on disk.")
    print(f"✅ {removed_db_count} entries updated/ignored in database.")


if __name__ == "__main__":
    cleanup_tags()
