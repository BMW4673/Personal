#!/usr/bin/env python3
"""Generate macOS Finder Smart Folders (.savedSearch) from the configured tag taxonomy."""

import os
import plistlib
import shutil
import subprocess
from striprtf.striprtf import rtf_to_text

from filebug_core import WATCH_DIR, SMART_FOLDERS_DIR, _resolve_active_tag_file


def get_tags():
    tag_file = _resolve_active_tag_file()
    if not os.path.exists(tag_file):
        return []
    with open(tag_file, 'r', encoding='utf-8', errors='ignore') as f:
        text = rtf_to_text(f.read())

    tags = set()
    for line in text.split('\n'):
        line = line.strip()
        if line and line != "Approved Suggestions":
            tags.add(line)
    return sorted(list(tags))


def create_smart_folder(tag_name):
    filename = f"{tag_name}.savedSearch"
    filepath = os.path.join(SMART_FOLDERS_DIR, filename)
    query = f'(kMDItemUserTags = "{tag_name}"cd)'

    plist_data = {
        "CompatibleVersion": 1,
        "RawQuery": query,
        "RawQueryDict": {
            "FinderFilesOnly": False,
            "RawQuery": query,
            "SearchScopes": [
                [WATCH_DIR]
            ],
            "UserFilesOnly": True
        },
        "SearchCriteria": {
            "FXCriteriaSlices": [
                {
                    "criteria": ["kMDItemUserTags", 103, 104],
                    "displayValues": ["Tags", "is", tag_name],
                    "rowType": 0,
                    "subrows": []
                }
            ],
            "FXScopeArrayOfPaths": [WATCH_DIR]
        }
    }

    with open(filepath, 'wb') as f:
        plistlib.dump(plist_data, f)

    setfile_bin = shutil.which("SetFile")
    if setfile_bin:
        subprocess.run([setfile_bin, "-a", "E", filepath], capture_output=True, check=False)

    print(f"✅ Created Smart Folder: {tag_name}")


def main():
    if not os.path.exists(SMART_FOLDERS_DIR):
        os.makedirs(SMART_FOLDERS_DIR, exist_ok=True)
        print(f"📁 Created directory: {SMART_FOLDERS_DIR}")

    tags = get_tags()
    print(f"🔍 Found {len(tags)} tags. Generating Smart Folders...")

    for tag in tags:
        create_smart_folder(tag)

    print(f"\n✨ Done! Your Smart Folders are ready in {SMART_FOLDERS_DIR}.")


if __name__ == "__main__":
    main()
