#!/usr/bin/env python3
"""
FileBugLM Core Engine (filebug_core.py)
Automated file tagging, deduplication, version archiving, and macOS Finder Smart Folder generator.
"""

import os
import sys
import re
import json
import sqlite3
import hashlib
import shutil
import plistlib
import subprocess
import requests
from datetime import datetime
from pathlib import Path
from striprtf.striprtf import rtf_to_text
import pypdf

# ---------------------------------------------------------------------------
# Environment & Configuration
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv(env_path: str) -> None:
    """Load simple KEY=VALUE pairs from a .env file without overriding existing env vars."""
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
    except Exception:
        pass


_load_dotenv(os.path.join(BASE_DIR, ".env"))


def _resolve_chat_url(raw_url: str) -> str:
    url = raw_url.rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/v1/chat/completions"


APP_DIR = os.getenv("FILEBUG_APP_DIR", os.getenv("APP_DIR", BASE_DIR))
WATCH_DIR = os.path.expanduser(
    os.getenv("FILEBUG_WATCH_DIR", os.getenv("ICLOUD_DIR", str(Path.home() / "Documents")))
)
DATA_DIR = os.path.expanduser(
    os.getenv("FILEBUG_DATA_DIR", os.path.join(APP_DIR, "data"))
)
ARCHIVE_DIR = os.path.join(WATCH_DIR, "_Archive")
SMART_FOLDERS_DIR = os.path.join(WATCH_DIR, "!Smart Folders")
DB_PATH = os.path.expanduser(
    os.getenv("FILEBUG_DB_PATH", os.getenv("DB_PATH", os.path.join(DATA_DIR, "file_index.db")))
)
TAG_FILE = os.path.expanduser(
    os.getenv("FILEBUG_TAGS_FILE", os.getenv("TAG_FILE", os.path.join(APP_DIR, "Tag_Metadata.rtf")))
)
EXAMPLE_TAG_FILE = os.path.join(APP_DIR, "Tag_Metadata.example.rtf")
TAG_EXE = os.getenv("FILEBUG_TAG_BIN", os.getenv("TAG_EXE", shutil.which("tag") or "/opt/homebrew/bin/tag"))
LLM_BACKEND = os.getenv("LLM_BACKEND", "apple-intelligence").strip().lower()
APPLE_INFERENCE_BIN = os.path.expanduser(os.getenv("APPLE_INFERENCE_BIN", ""))
OLLAMA_BASE_URL = os.getenv("OLLAMA_URL", os.getenv("LLM_URL", "http://localhost:11434"))
LLM_URL = _resolve_chat_url(OLLAMA_BASE_URL)
LLM_MODEL = os.getenv("OLLAMA_MODEL", os.getenv("LLM_MODEL", "gemma2:9b"))

# Backwards-compatible alias
ICLOUD_DIR = WATCH_DIR

ALLOWED_EXTENSIONS = {
    'docx', 'xlsx', 'pptx', 'doc', 'xls', 'ppt', 'rtf',
    'pages', 'numbers', 'key',
    'pdf', 'txt', 'md', 'csv', 'json', 'yaml', 'yml',
    'jpg', 'jpeg', 'png', 'heic'
}

PACKAGE_BUNDLE_EXTS = ('.pages', '.numbers', '.key', '.rtfd')

# Regex to detect versioning, copy, and draft markers at the end of stems
VERSION_SUFFIX_PATTERN = re.compile(
    r'[-_ ]*(?:v\d+|\(\d+\)|\[\d+\]|copy|draft|final|revised|updated|\d{4}[-_]\d{2}[-_]\d{2})[-_ ]*$',
    re.IGNORECASE
)


# ---------------------------------------------------------------------------
# Database Management
# ---------------------------------------------------------------------------
def get_db_connection():
    db_parent = os.path.dirname(os.path.abspath(DB_PATH))
    if db_parent:
        os.makedirs(db_parent, exist_ok=True)
    return sqlite3.connect(DB_PATH)


def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY,
            filepath TEXT UNIQUE,
            file_hash TEXT,
            status TEXT, -- pending, processed, duplicate, archived_duplicate, archived_version, untaggable, ignored
            purpose TEXT,
            tags TEXT,
            age_days INTEGER,
            canonical_name TEXT,
            archive_path TEXT,
            archive_reason TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS tags (
            id INTEGER PRIMARY KEY,
            name TEXT UNIQUE,
            parent TEXT,
            is_suggested BOOLEAN DEFAULT 0
        )
    ''')

    # Schema migration: ensure all columns exist
    cursor.execute("PRAGMA table_info(files)")
    existing_cols = {col[1] for col in cursor.fetchall()}
    for col_name, col_type in [
        ('canonical_name', 'TEXT'),
        ('archive_path', 'TEXT'),
        ('archive_reason', 'TEXT'),
        ('updated_at', 'DATETIME')
    ]:
        if col_name not in existing_cols:
            cursor.execute(f"ALTER TABLE files ADD COLUMN {col_name} {col_type}")

    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Taxonomy & Smart Folders
# ---------------------------------------------------------------------------
def _resolve_active_tag_file() -> str:
    if os.path.exists(TAG_FILE):
        return TAG_FILE
    if os.path.exists(EXAMPLE_TAG_FILE):
        return EXAMPLE_TAG_FILE
    return TAG_FILE


def parse_rtf_tags():
    """Extract structured tags from Tag_Metadata.rtf (or example fallback) and update SQLite."""
    source_file = _resolve_active_tag_file()
    if not os.path.exists(source_file):
        return {}
    try:
        with open(source_file, 'r', encoding='utf-8', errors='ignore') as f:
            text = rtf_to_text(f.read())
    except Exception as e:
        print(f"⚠️ Error reading RTF tags: {e}")
        return {}

    tags = {}
    current_parent = None
    for line in text.split('\n'):
        line = line.strip('\r\n')
        if not line:
            continue
        if not line.startswith(' ') and not line.startswith('\t'):
            current_parent = line.strip()
            tags[current_parent] = []
        else:
            if current_parent:
                tags[current_parent].append(line.strip())

    tags.pop("Category1", None)
    for p in list(tags.keys()):
        tags[p] = [t for t in tags[p] if t not in ['SubTagA', 'SubTagB', 'suggested_new_tag']]

    conn = get_db_connection()
    cursor = conn.cursor()
    for parent, children in tags.items():
        cursor.execute("INSERT OR IGNORE INTO tags (name, parent, is_suggested) VALUES (?, ?, 0)", (parent, None))
        for child in children:
            cursor.execute("INSERT OR IGNORE INTO tags (name, parent, is_suggested) VALUES (?, ?, 0)", (child, parent))
    conn.commit()
    conn.close()
    return tags


def get_all_active_tags():
    """Retrieve all approved tags from RTF and Database."""
    rtf_tags = parse_rtf_tags()
    all_tags = set(rtf_tags.keys())
    for sublist in rtf_tags.values():
        all_tags.update(sublist)

    # Exclude system headers and dummy placeholders
    for dummy in ["Approved Suggestions", "Category1", "SubTagA", "SubTagB", "suggested_new_tag"]:
        all_tags.discard(dummy)

    # Add DB approved tags
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM tags WHERE is_suggested = 0")
        for row in cursor.fetchall():
            if row[0]:
                all_tags.add(row[0])
        conn.close()
    except Exception:
        pass

    return sorted([t.strip() for t in all_tags if t.strip()])


def sync_dynamic_smart_folders():
    """Generate and refresh .savedSearch files in !Smart Folders for all tags."""
    os.makedirs(SMART_FOLDERS_DIR, exist_ok=True)
    tags = get_all_active_tags()
    created_count = 0
    setfile_bin = shutil.which("SetFile")

    for tag in tags:
        filename = f"{tag}.savedSearch"
        filepath = os.path.join(SMART_FOLDERS_DIR, filename)
        query = f'(kMDItemUserTags = "{tag}"cd)'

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
                        "displayValues": ["Tags", "is", tag],
                        "rowType": 0,
                        "subrows": []
                    }
                ],
                "FXScopeArrayOfPaths": [WATCH_DIR]
            }
        }

        try:
            with open(filepath, 'wb') as f:
                plistlib.dump(plist_data, f)
            # Hide the .savedSearch extension in Finder when SetFile is installed
            if setfile_bin:
                subprocess.run([setfile_bin, "-a", "E", filepath], capture_output=True, check=False)
            created_count += 1
        except Exception as e:
            print(f"⚠️ Failed to create Smart Folder for {tag}: {e}")

    return created_count


# ---------------------------------------------------------------------------
# Content Extraction
# ---------------------------------------------------------------------------
def extract_text(filepath):
    """Universal document extractor across PDF, Office, RTF, and text."""
    if not os.path.exists(filepath):
        return ""

    filename = os.path.basename(filepath)
    ext = filename.lower().split('.')[-1] if '.' in filename else ''
    text = ""

    try:
        # Plain text and code formats
        if ext in ['txt', 'md', 'csv', 'py', 'sh', 'yml', 'yaml', 'json']:
            with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
                text = f.read(5000)

        # PDF documents
        elif ext == 'pdf':
            with open(filepath, 'rb') as f:
                reader = pypdf.PdfReader(f)
                pages = reader.pages[:4]
                text = " ".join([p.extract_text() or "" for p in pages])

        # Microsoft Office & RTF via native macOS textutil
        elif ext in ['docx', 'doc', 'rtf'] and os.path.exists("/usr/bin/textutil"):
            res = subprocess.run(
                ["/usr/bin/textutil", "-convert", "txt", filepath, "-stdout"],
                capture_output=True,
                text=True,
                timeout=10
            )
            if res.returncode == 0:
                text = res.stdout[:5000]

        # iWork packages (.pages, .numbers, .key)
        elif ext in ['pages', 'numbers', 'key'] and os.path.exists("/usr/bin/mdimport"):
            res = subprocess.run(
                ["/usr/bin/mdimport", "-t", "-d3", filepath],
                capture_output=True,
                text=True,
                timeout=10
            )
            if res.returncode == 0 and res.stdout:
                match = re.search(r'kMDItemTextContent\s*=\s*"(.*?)"\s*;', res.stdout, re.DOTALL)
                if match:
                    raw = match.group(1).replace('\"', '"')
                    try:
                        text = re.sub(r'\\U([0-9a-fA-F]{4})', lambda m: chr(int(m.group(1), 16)), raw)
                    except Exception:
                        text = raw

            # Fallback to mdls metadata if text content not extracted (e.g., evicted file)
            if not text.strip() and os.path.exists("/usr/bin/mdls"):
                res_meta = subprocess.run(
                    ["/usr/bin/mdls", "-name", "kMDItemTitle", "-name", "kMDItemDescription", filepath],
                    capture_output=True,
                    text=True,
                    timeout=5
                )
                if res_meta.returncode == 0 and res_meta.stdout:
                    text = res_meta.stdout.strip()
    except Exception as e:
        print(f"⚠️ Text extraction warning for {filename}: {e}")

    # Fallback to filename context if document has no parseable text
    if not text.strip():
        parent_folder = os.path.basename(os.path.dirname(filepath))
        text = f"Document Filename: {filename}\nParent Folder: {parent_folder}"

    return text[:2500].strip()


def get_file_hash(filepath):
    """Compute SHA-256 hash of file or package bundle."""
    hasher = hashlib.sha256()
    try:
        if os.path.isdir(filepath):
            for root, _, files in sorted(os.walk(filepath)):
                for f in sorted(files):
                    fpath = os.path.join(root, f)
                    try:
                        hasher.update(os.path.relpath(fpath, filepath).encode())
                        with open(fpath, 'rb') as bf:
                            while chunk := bf.read(65536):
                                hasher.update(chunk)
                    except Exception:
                        pass
            return hasher.hexdigest()

        with open(filepath, 'rb') as afile:
            buf = afile.read(65536)
            while len(buf) > 0:
                hasher.update(buf)
                buf = afile.read(65536)
        return hasher.hexdigest()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Version & Lineage Detection
# ---------------------------------------------------------------------------
def get_canonical_stem(filename):
    """Strip version numbers, (1), drafts, and date stamps to find base document identity."""
    stem, _ = os.path.splitext(filename)
    canonical = VERSION_SUFFIX_PATTERN.sub('', stem).strip('-_ ')
    return canonical if canonical else stem


def is_likely_version_of(canonical_a, canonical_b):
    """Check if two files share the same canonical document lineage."""
    return canonical_a.lower() == canonical_b.lower()


# ---------------------------------------------------------------------------
# Native macOS Tagging
# ---------------------------------------------------------------------------
def apply_macos_tags(filepath, tags):
    """Apply macOS tags directly using the native 'tag' CLI."""
    if not tags:
        return False
    tag_str = ",".join(tags)
    if TAG_EXE and os.path.exists(TAG_EXE) and os.path.exists(filepath):
        try:
            res = subprocess.run([TAG_EXE, "-s", tag_str, filepath], capture_output=True, text=True)
            return res.returncode == 0
        except Exception as e:
            print(f"⚠️ Error applying native tags to {filepath}: {e}")
            return False
    return False


# ---------------------------------------------------------------------------
# LLM Classification (Apple Intelligence default + optional OpenAI fallback)
# ---------------------------------------------------------------------------
def _resolve_apple_inference_bin():
    """Locate the compiled Swift apple_inference CLI binary."""
    candidates = [
        APPLE_INFERENCE_BIN,
        shutil.which("apple_inference"),
        os.path.expanduser("~/.local/bin/apple_inference"),
        os.path.join(BASE_DIR, "apple_inference", ".build", "release", "apple_inference"),
        os.path.join(BASE_DIR, "apple_inference", ".build", "out", "Products", "Release", "apple_inference"),
    ]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise FileNotFoundError(
        "apple_inference binary not found; build ./apple_inference or set APPLE_INFERENCE_BIN"
    )


def _parse_llm_json(raw_text):
    """Extract and normalize the JSON classification payload from model output."""
    content = (raw_text or "").strip()
    if "```json" in content:
        content = content.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in content:
        content = content.split("```", 1)[1].split("```", 1)[0].strip()

    if not content.startswith("{"):
        match = re.search(r"\{.*\}", content, re.DOTALL)
        if match:
            content = match.group(0)

    data = json.loads(content)
    tags = data.get("tags") or []
    if not isinstance(tags, list):
        tags = [str(tags)]
    return {
        "purpose": str(data.get("purpose") or "").strip(),
        "tags": [str(t).strip() for t in tags if str(t).strip()][:3],
        "suggested_new_tag": data.get("suggested_new_tag") or None,
    }


def _invoke_apple_intelligence(prompt, instructions, timeout=45):
    """Run on-device Apple Intelligence inference via the apple_inference binary."""
    bin_path = _resolve_apple_inference_bin()
    payload = json.dumps({"prompt": prompt, "instructions": instructions})
    res = subprocess.run(
        [bin_path, "--json"],
        input=payload,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if res.returncode != 0:
        err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
        raise RuntimeError(err)

    outer = json.loads(res.stdout)
    return _parse_llm_json(outer.get("response", ""))


def _invoke_openai_compatible(prompt, instructions, timeout=25):
    """Fallback OpenAI-compatible / Ollama chat completions request."""
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
    }
    resp = requests.post(LLM_URL, json=payload, timeout=timeout)
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    return _parse_llm_json(content)


def analyze_with_llm(text, filename, available_tags):
    """Classify document purpose and select 1-3 taxonomy tags using Apple Intelligence or OpenAI fallback."""
    categories_summary = json.dumps(available_tags)
    system_prompt = f"""You are an expert file classification and tagging assistant.
Existing Tag Categories & Vocabulary: {categories_summary}

Rules:
1. Return ONLY valid JSON (no markdown explanation).
2. Choose 1 to 3 relevant tags from the existing vocabulary that describe this document.
3. If none of the existing tags fit, provide a clean, single-word PascalCase or alphanumeric tag in "suggested_new_tag".
4. Provide a clear 1-sentence summary of the document's purpose.

JSON format:
{{
  "purpose": "1-sentence summary of document content.",
  "tags": ["Tag1", "Tag2"],
  "suggested_new_tag": null
}}
"""
    content_snippet = (text or "").strip()
    user_prompt = f"Filename: {filename}\n\nContent:\n{content_snippet}" if content_snippet else f"Filename: {filename}"

    try:
        if LLM_BACKEND in ("openai", "ollama", "http"):
            return _invoke_openai_compatible(user_prompt, system_prompt)
        return _invoke_apple_intelligence(user_prompt, system_prompt)
    except Exception as first_err:
        if LLM_BACKEND not in ("openai", "ollama", "http") and content_snippet:
            try:
                fallback_prompt = f"Filename: {filename}\nClassify this file based only on its filename."
                return _invoke_apple_intelligence(fallback_prompt, system_prompt)
            except Exception:
                pass
        print(f"⚠️ LLM analysis fallback for {filename}: {first_err}")
        return {"purpose": f"Document {filename}", "tags": [], "suggested_new_tag": None}


# ---------------------------------------------------------------------------
# Archive Manager (Duplicates & Iterative Versions)
# ---------------------------------------------------------------------------
def archive_file(source_path, reason, archive_subdir="Versions", dry_run=False):
    """Safely move a file to _Archive/ maintaining conflict-free naming."""
    target_dir = os.path.join(ARCHIVE_DIR, archive_subdir)
    if not dry_run:
        os.makedirs(target_dir, exist_ok=True)

    filename = os.path.basename(source_path)
    destination = os.path.join(target_dir, filename)

    # Collision handling: if file exists in archive, prepend timestamp
    if os.path.exists(destination):
        stem, ext = os.path.splitext(filename)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        destination = os.path.join(target_dir, f"{stem}_{timestamp}{ext}")

    print(f"📦 [ARCHIVE ({archive_subdir})] {filename} -> {os.path.basename(destination)} ({reason})")

    if not dry_run:
        try:
            shutil.move(source_path, destination)
            conn = get_db_connection()
            cursor = conn.cursor()
            status = "archived_duplicate" if archive_subdir == "Duplicates" else "archived_version"
            cursor.execute("""
                UPDATE files
                SET status = ?, archive_path = ?, archive_reason = ?, updated_at = CURRENT_TIMESTAMP
                WHERE filepath = ?
            """, (status, destination, reason, source_path))
            conn.commit()
            conn.close()
            return destination
        except Exception as e:
            print(f"❌ Failed to archive {source_path}: {e}")
            return None
    return destination


# ---------------------------------------------------------------------------
# Scan & Processing Pipeline
# ---------------------------------------------------------------------------
def scan_and_organize_icloud(scan_dir=None, dry_run=False, shallow=False, force=False, progress_cb=None):
    """
    Core FileBugLM execution pipeline:
    1. Scan user documents (respecting bundle packages).
    2. Identify and archive exact duplicates.
    3. Identify and archive older iterative document versions.
    4. Tag active documents using taxonomy.
    5. Synchronize dynamic Smart Folders.
    """
    init_db()
    target_scan_dir = os.path.expanduser(scan_dir) if scan_dir else WATCH_DIR
    available_tags = parse_rtf_tags()

    print(f"\n🚀 FileBugLM Scan Initiated: {target_scan_dir}")
    print(f"⚙️ Mode: {'DRY RUN' if dry_run else 'ACTIVE EXECUTION'} | Shallow: {shallow} | Force: {force}")

    if not os.path.exists(target_scan_dir):
        print(f"⚠️ Target scan directory does not exist: {target_scan_dir}")
        return

    eligible_files = []

    for root, dirs, files in os.walk(target_scan_dir):
        # Exclude archive, smart folders, trash, review, and downloads
        if any(ignored in root for ignored in ['!Smart Folders', '_Archive', '.Trash', 'Review_Similar', 'Downloads']):
            continue

        # Handle macOS package bundles (.pages, .numbers, .key, .rtfd)
        bundles_found = []
        for d in list(dirs):
            if d.endswith(PACKAGE_BUNDLE_EXTS):
                bundles_found.append(os.path.join(root, d))
                dirs.remove(d)

        for b in bundles_found:
            eligible_files.append(b)

        for f in files:
            if f.startswith('.') or f.endswith('.icloud'):
                continue
            ext = f.lower().split('.')[-1] if '.' in f else ''
            if ext in ALLOWED_EXTENSIONS:
                eligible_files.append(os.path.join(root, f))

        if shallow:
            dirs.clear()

    print(f"📄 Found {len(eligible_files)} eligible user documents.")
    if progress_cb:
        progress_cb(0, len(eligible_files))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Step 1: Collect metadata, hashes, and canonical stems
    file_records = []
    hash_map = {}
    lineage_map = {}

    for path in eligible_files:
        filename = os.path.basename(path)
        ext = os.path.splitext(filename)[1].lower()
        canonical_stem = get_canonical_stem(filename)
        canonical_key = f"{canonical_stem}{ext}".lower()

        try:
            stat = os.stat(path)
            mtime = stat.st_mtime
            size = stat.st_size
            age_days = (datetime.now() - datetime.fromtimestamp(mtime)).days
        except Exception:
            mtime = 0
            size = 0
            age_days = 0

        file_hash = get_file_hash(path)

        record = {
            "path": path,
            "filename": filename,
            "ext": ext,
            "canonical_stem": canonical_stem,
            "canonical_key": canonical_key,
            "mtime": mtime,
            "size": size,
            "age_days": age_days,
            "hash": file_hash
        }
        file_records.append(record)

        if file_hash:
            hash_map.setdefault(file_hash, []).append(record)

        lineage_map.setdefault(canonical_key, []).append(record)

    archived_paths = set()

    # Step 2: Handle Exact Duplicates
    print("\n🔍 Checking for exact duplicates...")
    for f_hash, records in hash_map.items():
        if len(records) > 1:
            sorted_records = sorted(records, key=lambda x: x['mtime'], reverse=True)
            canonical_active = sorted_records[0]
            for dupe in sorted_records[1:]:
                if dupe['path'] not in archived_paths:
                    archive_file(
                        dupe['path'],
                        f"Exact duplicate of {canonical_active['filename']}",
                        archive_subdir="Duplicates",
                        dry_run=dry_run
                    )
                    archived_paths.add(dupe['path'])

    # Step 3: Handle Iterative Versions
    print("\n🔍 Checking for iterative document revisions...")
    for c_key, records in lineage_map.items():
        active_in_lineage = [r for r in records if r['path'] not in archived_paths]
        if len(active_in_lineage) > 1:
            distinct_names = set(r['filename'] for r in active_in_lineage)
            if len(distinct_names) > 1:
                sorted_versions = sorted(active_in_lineage, key=lambda x: x['mtime'], reverse=True)
                latest_active = sorted_versions[0]
                for old_ver in sorted_versions[1:]:
                    if old_ver['path'] not in archived_paths:
                        archive_file(
                            old_ver['path'],
                            f"Older iterative version of {latest_active['filename']}",
                            archive_subdir="Versions",
                            dry_run=dry_run
                        )
                        archived_paths.add(old_ver['path'])

    # Step 4: Classify and Tag Active Files
    print("\n🏷️ Processing and tagging active documents...")
    processed_count = 0
    total_records = len(file_records)

    for idx, rec in enumerate(file_records, start=1):
        if progress_cb:
            progress_cb(idx, total_records)

        path = rec['path']
        if path in archived_paths:
            continue

        filename = rec['filename']
        cursor.execute("SELECT id, status, tags FROM files WHERE filepath = ?", (path,))
        row = cursor.fetchone()

        # Check existing tags on disk
        current_disk_tags = []
        if TAG_EXE and os.path.exists(TAG_EXE):
            try:
                res_tags = subprocess.run([TAG_EXE, "-l", path], capture_output=True, text=True, timeout=5)
                if '\t' in res_tags.stdout:
                    current_disk_tags = [t.strip() for t in res_tags.stdout.strip().split('\t')[1].split(',') if t.strip()]
            except Exception:
                pass

        # If already processed, has valid tags on disk, and no dummy artifacts, skip
        has_dummy_tag = any(d in current_disk_tags for d in ['SubTagA', 'suggested_new_tag'])
        if not force and row and row[1] == 'processed' and current_disk_tags and not has_dummy_tag:
            continue

        text = extract_text(path)
        classification = analyze_with_llm(text, filename, available_tags)
        purpose = classification.get('purpose', '')
        tags = classification.get('tags', [])
        suggested = classification.get('suggested_new_tag')

        all_tags_to_apply = list(tags)
        if not all_tags_to_apply and suggested:
            all_tags_to_apply.append(suggested)

        if not dry_run:
            if all_tags_to_apply:
                apply_macos_tags(path, all_tags_to_apply)
                status = "processed"
            else:
                status = "untaggable"

            if suggested:
                cursor.execute("INSERT OR IGNORE INTO tags (name, parent, is_suggested) VALUES (?, ?, 1)", (suggested, "Uncategorized"))

            cursor.execute("""
                INSERT OR REPLACE INTO files (filepath, file_hash, status, purpose, tags, age_days, canonical_name, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """, (path, rec['hash'], status, purpose, json.dumps(all_tags_to_apply), rec['age_days'], rec['canonical_stem']))
            conn.commit()

        processed_count += 1
        print(f"  ✓ [{', '.join(all_tags_to_apply) if all_tags_to_apply else 'untaggable'}] {filename}")

    conn.close()

    # Step 5: Refresh Dynamic Smart Folders
    print("\n📁 Synchronizing Dynamic Smart Folders...")
    smart_folder_count = sync_dynamic_smart_folders()
    print(f"✨ Successfully refreshed {smart_folder_count} dynamic tag folders in '!Smart Folders'.")
    print(f"\n🎉 FileBugLM Run Completed: {processed_count} files processed, {len(archived_paths)} archived.")


if __name__ == "__main__":
    scan_and_organize_icloud()
