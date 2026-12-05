import os
import sqlite3
import json
import shutil
import time
from collections import defaultdict
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, BackgroundTasks
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from striprtf.striprtf import rtf_to_text

from filebug_core import (
    BASE_DIR,
    APP_DIR,
    DATA_DIR,
    WATCH_DIR,
    DB_PATH,
    TAG_FILE,
    EXAMPLE_TAG_FILE,
    LLM_BACKEND,
    LLM_URL,
    LLM_MODEL,
    ALLOWED_EXTENSIONS,
    scan_and_organize_icloud,
    sync_dynamic_smart_folders,
    init_db as core_init_db,
    extract_text,
    get_file_hash,
    parse_rtf_tags,
    analyze_with_llm,
)

# ---------------------------------------------------------------------------
# Runtime Configuration
# ---------------------------------------------------------------------------
FILEBUG_HOST = os.getenv("FILEBUG_HOST", "127.0.0.1")
FILEBUG_PORT = int(os.getenv("FILEBUG_PORT", "8000"))
QUEUE_FILE = os.path.expanduser(
    os.getenv("FILEBUG_QUEUE_FILE", os.path.join(DATA_DIR, "tag_queue.jsonl"))
)
HOST_WATCH_DIR = os.path.expanduser(os.getenv("FILEBUG_HOST_WATCH_DIR", WATCH_DIR))
CONTAINER_MOUNT = os.getenv("FILEBUG_CONTAINER_MOUNT", "/icloud")
SIMILAR_DIR = os.path.join(WATCH_DIR, "Review_Similar")
CURRENT_SCAN_DIR = WATCH_DIR

print(f"🚀 FileBugLM Base Directory: {BASE_DIR}")
print(f"📂 Watch Directory: {WATCH_DIR}")
print(f"📁 Database Path: {DB_PATH}")
print(f"🏷️  Tag File: {TAG_FILE}")
if LLM_BACKEND in ("openai", "ollama", "http"):
    print(f"🤖 LLM Endpoint: {LLM_URL} ({LLM_MODEL})")
else:
    print("🤖 LLM Backend: Apple Intelligence (apple_inference)")

# Global State
scan_progress = {"total": 0, "current": 0, "is_running": False}


class TagApproval(BaseModel):
    tag: str


class SelectFolderPayload(BaseModel):
    folder: str


class TagDeletePayload(BaseModel):
    tag: str


class FileActionPayload(BaseModel):
    filepath: str


class DuplicateActionPayload(BaseModel):
    file_hash: str


def queue_macos_tags(filepath: str, tags: list[str]) -> None:
    """Queue macOS tag operations for a host-side tag_listener.sh worker."""
    if not tags:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(QUEUE_FILE)), exist_ok=True)
        host_filepath = filepath
        if CONTAINER_MOUNT and filepath.startswith(CONTAINER_MOUNT):
            host_filepath = filepath.replace(CONTAINER_MOUNT, HOST_WATCH_DIR, 1)
        with open(QUEUE_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps({"path": host_filepath, "tags": tags}) + "\n")
    except Exception as e:
        print(f"Error queueing tag for {filepath}: {e}")


def _update_progress(current: int, total: int) -> None:
    scan_progress["current"] = current
    scan_progress["total"] = total


def process_files_background():
    global scan_progress, CURRENT_SCAN_DIR
    scan_progress["is_running"] = True
    scan_progress["current"] = 0
    scan_progress["total"] = 0
    try:
        scan_and_organize_icloud(
            scan_dir=CURRENT_SCAN_DIR,
            dry_run=False,
            progress_cb=_update_progress,
        )
    except Exception as e:
        print(f"Error in background scan: {e}")
    finally:
        scan_progress["is_running"] = False


# FastAPI Setup
@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.exists(WATCH_DIR):
        os.makedirs(SIMILAR_DIR, exist_ok=True)
    core_init_db()
    yield


app = FastAPI(title="FileBugLM", lifespan=lifespan)
assets_dir = os.path.join(APP_DIR, "assets")
if os.path.isdir(assets_dir):
    app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")


@app.post("/api/start_scan")
async def start_scan(background_tasks: BackgroundTasks):
    background_tasks.add_task(process_files_background)
    return {"message": "Scan started in background"}


@app.get("/api/list_folders")
async def list_folders():
    try:
        subdirs = []
        if os.path.isdir(WATCH_DIR):
            for name in os.listdir(WATCH_DIR):
                full_path = os.path.join(WATCH_DIR, name)
                if os.path.isdir(full_path) and not name.startswith('.') and name not in ('Review_Similar', '_Archive', '!Smart Folders'):
                    subdirs.append(name)
        subdirs.sort()
        return {"folders": subdirs, "current": CURRENT_SCAN_DIR}
    except Exception as e:
        return {"folders": [], "current": CURRENT_SCAN_DIR, "error": str(e)}


@app.post("/api/select_folder")
async def select_folder(payload: SelectFolderPayload):
    global CURRENT_SCAN_DIR
    target = payload.folder
    if not target:
        CURRENT_SCAN_DIR = WATCH_DIR
        return {"status": "success", "current": CURRENT_SCAN_DIR}

    if not os.path.isabs(target):
        target = os.path.join(WATCH_DIR, target)

    if os.path.exists(target) and os.path.isdir(target):
        CURRENT_SCAN_DIR = target
        return {"status": "success", "current": CURRENT_SCAN_DIR}
    return {"status": "error", "message": f"Directory does not exist: {target}"}


@app.post("/api/trigger_finder_picker")
async def trigger_finder_picker():
    global CURRENT_SCAN_DIR

    os.makedirs(DATA_DIR, exist_ok=True)
    req_file = os.path.join(DATA_DIR, "folder_picker_request.json")
    resp_file = os.path.join(DATA_DIR, "folder_picker_response.json")

    if os.path.exists(resp_file):
        try:
            os.remove(resp_file)
        except OSError:
            pass

    try:
        with open(req_file, "w", encoding="utf-8") as f:
            f.write(json.dumps({"request": "choose_folder"}))
    except Exception as e:
        return {"status": "error", "message": f"Failed to trigger host: {str(e)}"}

    timeout = 60
    start_time = time.time()
    while time.time() - start_time < timeout:
        if os.path.exists(resp_file):
            try:
                with open(resp_file, "r", encoding="utf-8") as f:
                    data = json.loads(f.read())
                try:
                    os.remove(resp_file)
                except OSError:
                    pass

                if data.get("status") == "success":
                    host_path = os.path.normpath(data.get("path", ""))
                    container_path = host_path
                    if HOST_WATCH_DIR and host_path.startswith(os.path.normpath(HOST_WATCH_DIR)):
                        container_path = host_path.replace(os.path.normpath(HOST_WATCH_DIR), WATCH_DIR, 1)

                    if os.path.exists(container_path) and os.path.isdir(container_path):
                        CURRENT_SCAN_DIR = container_path
                        return {"status": "success", "current": CURRENT_SCAN_DIR}
                    return {"status": "error", "message": f"Selected directory is not accessible: {container_path}"}
                return {"status": "cancelled", "message": "Folder selection cancelled."}
            except Exception as e:
                return {"status": "error", "message": f"Error parsing path response: {str(e)}"}
        time.sleep(0.5)

    if os.path.exists(req_file):
        try:
            os.remove(req_file)
        except OSError:
            pass
    return {"status": "error", "message": "Finder folder picker timed out. Please verify host tag_listener.sh is running."}


@app.post("/api/delete_tag")
async def delete_tag(payload: TagDeletePayload):
    tag_name = payload.tag
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM tags WHERE name = ?", (tag_name,))

    cursor.execute("SELECT id, tags FROM files WHERE status = 'processed'")
    rows = cursor.fetchall()
    for db_id, tags_json in rows:
        try:
            tags = json.loads(tags_json)
            if tag_name in tags:
                tags.remove(tag_name)
                cursor.execute("UPDATE files SET tags = ? WHERE id = ?", (json.dumps(tags), db_id))
        except Exception as e:
            print(f"Error updating tags for file {db_id}: {e}")

    conn.commit()
    conn.close()

    try:
        sync_dynamic_smart_folders()
    except Exception as e:
        print(f"Error refreshing Smart Folders: {e}")

    return {"status": "success"}


@app.get("/api/stats")
async def get_stats():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("SELECT COUNT(*) FROM files WHERE status = 'processed'")
    processed = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM files WHERE status IN ('pending', 'error')")
    not_processed = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM files WHERE status = 'duplicate'")
    duplicates = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM files WHERE status = 'untaggable'")
    untaggable = cursor.fetchone()[0]

    cursor.execute("SELECT tags, age_days FROM files WHERE status = 'processed'")
    rows = cursor.fetchall()
    tag_stats = {}
    for tags_json, age in rows:
        tags = json.loads(tags_json) if tags_json else []
        for tag in tags:
            if tag not in tag_stats:
                tag_stats[tag] = {'count': 0, 'ages': []}
            tag_stats[tag]['count'] += 1
            tag_stats[tag]['ages'].append(age or 0)

    for tag, data in tag_stats.items():
        ages = data['ages']
        data['min_age'] = min(ages) if ages else 0
        data['max_age'] = max(ages) if ages else 0
        data['avg_age'] = sum(ages) / len(ages) if ages else 0
        del data['ages']

    cursor.execute("SELECT name FROM tags WHERE is_suggested = 1")
    suggested_tags = [r[0] for r in cursor.fetchall()]

    conn.close()
    return {
        "processed": processed,
        "not_processed": not_processed,
        "duplicates": duplicates,
        "untaggable": untaggable,
        "tag_stats": tag_stats,
        "suggested_tags": suggested_tags,
        "progress": scan_progress
    }


@app.get("/api/duplicates")
async def get_duplicates():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT id, filepath, file_hash, age_days, status FROM files WHERE file_hash IS NOT NULL AND status = 'duplicate'")
    dupe_rows = cursor.fetchall()

    hashes = list(set(r[2] for r in dupe_rows))

    result = {}
    if not hashes:
        conn.close()
        return result

    placeholders = ",".join("?" for _ in hashes)
    cursor.execute(f"SELECT id, filepath, file_hash, age_days, status FROM files WHERE file_hash IN ({placeholders}) AND status != 'ignored'", hashes)
    all_rows = cursor.fetchall()

    groups = defaultdict(list)
    missing_ids = []

    for db_id, filepath, file_hash, age_days, status in all_rows:
        if os.path.exists(filepath):
            groups[file_hash].append({
                "id": db_id,
                "filepath": filepath,
                "filename": os.path.basename(filepath),
                "age_days": age_days,
                "status": status
            })
        else:
            missing_ids.append(db_id)

    if missing_ids:
        cursor.execute(f"UPDATE files SET status = 'ignored' WHERE id IN ({','.join('?' for _ in missing_ids)})", missing_ids)
        conn.commit()

    conn.close()

    for file_hash, files in groups.items():
        if len(files) > 1:
            files.sort(key=lambda x: x["age_days"], reverse=True)
            result[file_hash] = files

    return result


@app.post("/api/delete_oldest_duplicate")
async def delete_oldest_duplicate(payload: DuplicateActionPayload):
    file_hash = payload.file_hash
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT id, filepath, age_days FROM files WHERE file_hash = ? AND status != 'ignored'", (file_hash,))
    rows = cursor.fetchall()

    existing_files = []
    for db_id, filepath, age_days in rows:
        if os.path.exists(filepath):
            existing_files.append((db_id, filepath, age_days))

    if len(existing_files) <= 1:
        conn.close()
        return {"status": "error", "message": "Not enough duplicates found on disk."}

    existing_files.sort(key=lambda x: x[2], reverse=True)
    oldest_id, oldest_path, _ = existing_files[0]

    try:
        os.remove(oldest_path)
        cursor.execute("UPDATE files SET status = 'ignored' WHERE id = ?", (oldest_id,))
        conn.commit()
        success = True
        message = f"Deleted oldest duplicate: {oldest_path}"
    except Exception as e:
        success = False
        message = f"Error deleting file: {str(e)}"

    conn.close()
    return {"status": "success" if success else "error", "message": message}


@app.get("/api/files_by_status/{status_type}")
async def get_files_by_status(status_type: str):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    if status_type == 'pending_error':
        cursor.execute("SELECT id, filepath, age_days, status, purpose FROM files WHERE status IN ('pending', 'error')")
    elif status_type == 'untaggable':
        cursor.execute("SELECT id, filepath, age_days, status, purpose FROM files WHERE status = 'untaggable'")
    else:
        conn.close()
        return []

    rows = cursor.fetchall()
    result = []
    missing_ids = []

    for db_id, filepath, age_days, status, purpose in rows:
        if os.path.exists(filepath):
            result.append({
                "id": db_id,
                "filepath": filepath,
                "filename": os.path.basename(filepath),
                "age_days": age_days,
                "status": status,
                "purpose": purpose or ""
            })
        else:
            missing_ids.append(db_id)

    if missing_ids:
        cursor.execute(f"UPDATE files SET status = 'ignored' WHERE id IN ({','.join('?' for _ in missing_ids)})", missing_ids)
        conn.commit()

    conn.close()
    return result


@app.post("/api/ignore_file")
async def ignore_file(payload: FileActionPayload):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("UPDATE files SET status = 'ignored' WHERE filepath = ?", (payload.filepath,))
    conn.commit()
    conn.close()
    return {"status": "success"}


@app.post("/api/delete_file")
async def delete_file(payload: FileActionPayload):
    success = False
    message = ""
    if os.path.exists(payload.filepath):
        try:
            os.remove(payload.filepath)
            success = True
        except Exception as e:
            message = str(e)
    else:
        success = True

    if success:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("UPDATE files SET status = 'ignored' WHERE filepath = ?", (payload.filepath,))
        conn.commit()
        conn.close()
        return {"status": "success"}
    return {"status": "error", "message": message}


@app.post("/api/approve_tag")
async def approve_tag(approval: TagApproval):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("UPDATE tags SET is_suggested = 0 WHERE name = ?", (approval.tag,))
    conn.commit()
    conn.close()

    # Seed Tag_Metadata.rtf from example if absent
    if not os.path.exists(TAG_FILE) and os.path.exists(EXAMPLE_TAG_FILE):
        shutil.copyfile(EXAMPLE_TAG_FILE, TAG_FILE)

    # Update RTF
    if os.path.exists(TAG_FILE):
        with open(TAG_FILE, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()

        text_content = rtf_to_text(content)
        if approval.tag in text_content:
            print(f"Tag '{approval.tag}' already exists in RTF. Skipping file update.")
        else:
            if '}' in content:
                last_brace_index = content.rfind('}')
                if "Approved Suggestions" not in content:
                    addition = f"\\par Approved Suggestions\\par   {approval.tag}"
                else:
                    addition = f"\\par   {approval.tag}"

                new_content = content[:last_brace_index] + addition + content[last_brace_index:]
                with open(TAG_FILE, 'w', encoding='utf-8') as f:
                    f.write(new_content)

        try:
            sync_dynamic_smart_folders()
        except Exception as e:
            print(f"Error refreshing Smart Folders: {e}")

    return {"status": "success"}


@app.get("/")
async def get_dashboard():
    html_content = """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>FileBugLM Dashboard</title>
        <script src="https://cdn.tailwindcss.com"></script>
        <style>
            ::-webkit-scrollbar { width: 6px; }
            ::-webkit-scrollbar-track { background: #f1f1f1; }
            ::-webkit-scrollbar-thumb { background: #cbd5e1; border-radius: 10px; }
            ::-webkit-scrollbar-thumb:hover { background: #94a3b8; }
            .tab-card { transition: all 0.2s ease; }
            .tab-card:hover { transform: translateY(-2px); }
        </style>
    </head>
    <body class="bg-gray-100 h-screen overflow-hidden flex flex-col font-sans antialiased text-gray-900">
        <div class="flex-1 flex flex-col max-w-6xl mx-auto w-full bg-white shadow-2xl overflow-hidden my-4 rounded-xl border border-gray-200">

            <!-- Fixed Top Section -->
            <div class="shrink-0 p-6 border-b bg-white z-10 shadow-sm">
                <div class="flex justify-between items-center mb-6">
                    <h1 class="text-3xl font-extrabold text-gray-900 flex items-center tracking-tight">
                        <img src="/assets/logo.svg" class="w-10 h-10 mr-4" alt="FileBugLM Logo">
                        FileBugLM
                    </h1>
                    <div class="flex items-center gap-4">
                        <div id="status" class="text-sm font-medium text-green-600 hidden bg-green-50 px-3 py-1 rounded-full border border-green-200 animate-pulse">Scan started!</div>
                        <button onclick="fetchStats()" class="bg-white border border-gray-300 text-gray-700 px-4 py-2.5 rounded-lg font-semibold hover:bg-gray-50 transition-all shadow-sm active:scale-95 flex items-center gap-2" title="Refresh Statistics">
                            <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.72 2.78L21 8"/><path d="M21 3v5h-5"/></svg>
                            Refresh
                        </button>
                        <button onclick="startScan()" class="bg-blue-600 text-white px-5 py-2.5 rounded-lg font-semibold hover:bg-blue-700 transition-all shadow-md hover:shadow-lg active:scale-95">Start Scan</button>
                    </div>
                </div>

                <div id="progress-container" class="mb-8 hidden bg-blue-50 p-4 rounded-lg border border-blue-100">
                    <div class="flex justify-between mb-2">
                        <span id="progress-text" class="text-sm font-bold text-blue-800">Processing...</span>
                        <span id="progress-percent" class="text-sm font-bold text-blue-800">0%</span>
                    </div>
                    <div class="w-full bg-blue-200 rounded-full h-3 overflow-hidden">
                        <div id="progress-bar" class="bg-blue-600 h-full rounded-full transition-all duration-500 ease-out" style="width: 0%"></div>
                    </div>
                </div>

                <!-- Folder Selection Section -->
                <div class="mb-6 flex items-center justify-between bg-gray-50 p-3 rounded-lg border border-gray-200 text-sm">
                    <div class="flex items-center gap-2 text-gray-750 font-semibold truncate pr-4">
                        <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" class="text-blue-500 shrink-0"><path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2z"/></svg>
                        <span class="text-gray-600">Scan Directory:</span>
                        <span id="current-scan-dir" class="text-gray-900 truncate font-bold" title="">Loading...</span>
                    </div>
                    <div class="flex items-center gap-2 shrink-0">
                        <select id="folder-select" onchange="changeFolder(this.value)" class="bg-white border border-gray-300 rounded px-2.5 py-1 text-gray-700 font-medium shadow-sm focus:outline-none focus:ring-1 focus:ring-blue-500">
                            <option value="">Loading subfolders...</option>
                        </select>
                        <button onclick="chooseFolderInFinder()" class="text-blue-600 hover:text-blue-800 font-bold px-2 py-1 text-xs transition active:scale-95">Choose Folder in Finder...</button>
                    </div>
                </div>

                <!-- Clickable Tab Cards -->
                <div class="grid grid-cols-4 gap-4">
                    <div id="tab-processed" onclick="switchTab('processed')" class="tab-card cursor-pointer bg-white p-4 rounded-xl border-2 border-blue-500 shadow-md">
                        <div class="text-blue-600 text-xs font-bold uppercase tracking-wider mb-1">Processed</div>
                        <div id="stat-processed" class="text-4xl font-bold text-gray-800">0</div>
                    </div>
                    <div id="tab-pending_error" onclick="switchTab('pending_error')" class="tab-card cursor-pointer bg-white p-4 rounded-xl border-2 border-transparent border-yellow-100 shadow-sm">
                        <div class="text-yellow-600 text-xs font-bold uppercase tracking-wider mb-1">Pending/Error</div>
                        <div id="stat-not-processed" class="text-4xl font-bold text-gray-800">0</div>
                    </div>
                    <div id="tab-duplicates" onclick="switchTab('duplicates')" class="tab-card cursor-pointer bg-white p-4 rounded-xl border-2 border-transparent border-green-100 shadow-sm">
                        <div class="text-green-600 text-xs font-bold uppercase tracking-wider mb-1">Duplicates</div>
                        <div id="stat-duplicates" class="text-4xl font-bold text-gray-800">0</div>
                    </div>
                    <div id="tab-untaggable" onclick="switchTab('untaggable')" class="tab-card cursor-pointer bg-white p-4 rounded-xl border-2 border-transparent border-red-100 shadow-sm">
                        <div class="text-red-600 text-xs font-bold uppercase tracking-wider mb-1">Untaggable</div>
                        <div id="stat-untaggable" class="text-4xl font-bold text-gray-800">0</div>
                    </div>
                </div>
            </div>

            <!-- Content Views -->
            <div id="view-processed" class="flex-1 overflow-hidden flex flex-col">
                <div class="grid grid-cols-2 h-full divide-x divide-gray-100 overflow-hidden">
                    <div class="h-full overflow-y-auto p-6 scroll-smooth">
                        <h2 class="text-xl font-bold mb-6 flex items-center sticky top-0 bg-white py-2 z-10 border-b">
                            <span class="bg-blue-100 text-blue-700 w-8 h-8 rounded-full flex items-center justify-center mr-3 text-sm">1</span>
                            Tag Distribution & Age
                        </h2>
                        <div class="rounded-lg border border-gray-100 overflow-hidden shadow-sm">
                            <table class="w-full text-sm text-left">
                                <thead class="bg-gray-50 text-gray-500 uppercase text-xs font-bold">
                                    <tr>
                                        <th class="p-3">Tag</th>
                                        <th class="p-3">Count</th>
                                        <th class="p-3">Min</th>
                                        <th class="p-3">Max</th>
                                        <th class="p-3">Avg</th>
                                    </tr>
                                </thead>
                                <tbody id="tag-table" class="divide-y divide-gray-50 bg-white"></tbody>
                            </table>
                        </div>
                    </div>

                    <div class="h-full overflow-y-auto p-6 scroll-smooth">
                        <h2 class="text-xl font-bold mb-6 flex items-center sticky top-0 bg-white py-2 z-10 border-b">
                            <span class="bg-purple-100 text-purple-700 w-8 h-8 rounded-full flex items-center justify-center mr-3 text-sm">2</span>
                            Action Required
                        </h2>
                        <div class="bg-gray-50 p-5 rounded-xl border border-gray-200">
                            <h3 class="font-bold text-gray-700 mb-4 flex items-center justify-between">
                                Suggested New Tags
                                <span id="sug-count" class="bg-gray-200 text-gray-600 text-xs px-2 py-0.5 rounded-full">0</span>
                            </h3>
                            <ul id="suggested-tags" class="space-y-3"></ul>
                        </div>
                    </div>
                </div>
            </div>

            <div id="view-pending_error" class="flex-1 overflow-y-auto p-6 hidden">
                <h2 class="text-xl font-bold mb-6 flex items-center sticky top-0 bg-white py-2 z-10 border-b">
                    <span class="bg-yellow-100 text-yellow-700 w-8 h-8 rounded-full flex items-center justify-center mr-3 text-sm">i</span>
                    Pending & Error Documents
                </h2>
                <div class="bg-white border border-gray-200 rounded-xl shadow-sm overflow-hidden">
                    <table class="w-full text-sm text-left">
                        <thead class="bg-gray-50 text-gray-500 uppercase text-xs font-bold border-b">
                            <tr>
                                <th class="p-4">Document Name</th>
                                <th class="p-4">Path</th>
                                <th class="p-4">Status</th>
                                <th class="p-4">Age</th>
                            </tr>
                        </thead>
                        <tbody id="pending-error-table" class="divide-y divide-gray-150"></tbody>
                    </table>
                </div>
            </div>

            <div id="view-duplicates" class="flex-1 overflow-y-auto p-6 hidden">
                <h2 class="text-xl font-bold mb-6 flex items-center sticky top-0 bg-white py-2 z-10 border-b">
                    <span class="bg-green-100 text-green-700 w-8 h-8 rounded-full flex items-center justify-center mr-3 text-sm">d</span>
                    Duplicate Groups
                </h2>
                <div id="duplicates-list" class="space-y-6"></div>
            </div>

            <div id="view-untaggable" class="flex-1 overflow-y-auto p-6 hidden">
                <h2 class="text-xl font-bold mb-6 flex items-center sticky top-0 bg-white py-2 z-10 border-b">
                    <span class="bg-red-100 text-red-700 w-8 h-8 rounded-full flex items-center justify-center mr-3 text-sm">u</span>
                    Untaggable Files
                </h2>
                <div id="untaggable-list" class="space-y-4"></div>
            </div>

        </div>

        <script>
            let currentTab = 'processed';

            async function switchTab(tabName) {
                currentTab = tabName;
                const tabs = ['processed', 'pending_error', 'duplicates', 'untaggable'];
                const borders = {
                    'processed': 'border-blue-500 bg-blue-50/20 shadow-md',
                    'pending_error': 'border-yellow-500 bg-yellow-50/20 shadow-md',
                    'duplicates': 'border-green-500 bg-green-50/20 shadow-md',
                    'untaggable': 'border-red-500 bg-red-50/20 shadow-md'
                };

                tabs.forEach(t => {
                    const card = document.getElementById(`tab-${t}`);
                    card.className = "tab-card cursor-pointer bg-white p-4 rounded-xl border-2 shadow-sm";
                    if (t === tabName) {
                        card.className = `tab-card cursor-pointer bg-white p-4 rounded-xl border-2 ${borders[t]}`;
                        document.getElementById(`view-${t}`).classList.remove('hidden');
                    } else {
                        document.getElementById(`view-${t}`).classList.add('hidden');
                    }
                });

                fetchViewData(tabName);
            }

            async function fetchViewData(tabName) {
                if (tabName === 'processed') {
                    return;
                }

                if (tabName === 'pending_error') {
                    const res = await fetch('/api/files_by_status/pending_error');
                    const files = await res.json();
                    const table = document.getElementById('pending-error-table');
                    table.innerHTML = '';
                    if (files.length === 0) {
                        table.innerHTML = '<tr><td colspan="4" class="p-8 text-center text-gray-400 italic">No pending or error files found.</td></tr>';
                        return;
                    }
                    files.forEach(file => {
                        const statusBadge = file.status === 'error'
                            ? '<span class="bg-red-100 text-red-800 text-xs px-2.5 py-0.5 rounded-full font-bold">Error</span>'
                            : '<span class="bg-yellow-100 text-yellow-800 text-xs px-2.5 py-0.5 rounded-full font-bold">Pending</span>';

                        table.innerHTML += `<tr class="hover:bg-gray-50 transition-colors">
                            <td class="p-4 font-semibold text-gray-800">${file.filename}</td>
                            <td class="p-4 text-gray-500 truncate max-w-xs" title="${file.filepath}">${file.filepath}</td>
                            <td class="p-4">${statusBadge}</td>
                            <td class="p-4 text-gray-500 font-medium">${file.age_days}d</td>
                        </tr>`;
                    });
                } else if (tabName === 'duplicates') {
                    const res = await fetch('/api/duplicates');
                    const dupes = await res.json();
                    const container = document.getElementById('duplicates-list');
                    container.innerHTML = '';

                    const keys = Object.keys(dupes);
                    if (keys.length === 0) {
                        container.innerHTML = '<div class="text-center p-8 bg-white rounded-xl border text-gray-400 italic">No duplicates found.</div>';
                        return;
                    }

                    keys.forEach(hash => {
                        const group = dupes[hash];
                        const filename = group[0].filename;

                        let rowsHtml = '';
                        group.forEach((file, index) => {
                            const isOldest = index === 0;
                            const badge = isOldest ? '<span class="bg-red-100 text-red-800 text-xs px-2.5 py-0.5 rounded-full font-bold ml-2">Oldest</span>' : '';
                            rowsHtml += `<div class="p-4 flex justify-between items-center text-sm ${index > 0 ? 'border-t border-gray-100' : ''}">
                                <div class="flex-1 min-w-0 pr-4">
                                    <span class="text-gray-700 block truncate font-medium" title="${file.filepath}">${file.filepath}</span>
                                    <span class="text-xs text-gray-400">Status: ${file.status}</span>
                                </div>
                                <div class="flex items-center text-gray-500 font-semibold shrink-0">
                                    <span>Age: ${file.age_days}d</span>
                                    ${badge}
                                </div>
                            </div>`;
                        });

                        container.innerHTML += `<div class="bg-gray-50 border border-gray-200 rounded-xl p-5 shadow-sm">
                            <div class="flex justify-between items-center mb-4">
                                <h3 class="font-extrabold text-lg text-gray-800 truncate pr-4">${filename}</h3>
                                <button onclick="deleteOldestDuplicate('${hash}')" class="bg-red-600 text-white px-4 py-2 rounded-lg font-bold hover:bg-red-700 transition flex items-center gap-2 text-xs shadow hover:shadow-md active:scale-95">
                                    <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg>
                                    Delete Oldest Duplicate
                                </button>
                            </div>
                            <div class="bg-white border border-gray-200 rounded-lg overflow-hidden divide-y divide-gray-100">
                                ${rowsHtml}
                            </div>
                        </div>`;
                    });
                } else if (tabName === 'untaggable') {
                    const res = await fetch('/api/files_by_status/untaggable');
                    const files = await res.json();
                    const container = document.getElementById('untaggable-list');
                    container.innerHTML = '';
                    if (files.length === 0) {
                        container.innerHTML = '<div class="text-center p-8 bg-white rounded-xl border text-gray-400 italic">No untaggable files found.</div>';
                        return;
                    }
                    files.forEach(file => {
                        container.innerHTML += `<div class="flex justify-between items-center p-4 bg-white border border-gray-200 rounded-xl shadow-sm hover:shadow-md transition">
                            <div class="flex-1 min-w-0 pr-4">
                                <div class="font-bold text-gray-800 truncate text-base">${file.filename}</div>
                                <div class="text-sm text-gray-500 truncate" title="${file.filepath}">${file.filepath}</div>
                                <div class="text-xs text-gray-400 mt-1 font-medium">Age: ${file.age_days} days</div>
                            </div>
                            <div class="flex items-center gap-3 shrink-0">
                                <button onclick="ignoreFile('${file.filepath.replace(/'/g, "\\'")}')" title="Ignore going forward" class="p-2.5 rounded-lg border border-gray-250 hover:border-yellow-500 text-gray-500 hover:text-yellow-600 hover:bg-yellow-50 transition active:scale-95">
                                    <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.578 1 1 0 0 1 0 .692 8.01 8.01 0 0 1-.747 1.258M12 12A3 3 0 0 0 12 6M12 12a3 3 0 0 0-3 3M12 12a3 3 0 0 1-3-3M2 2l20 20"/><path d="M6.866 6.866A10.744 10.744 0 0 0 1.062 11.65a1 1 0 0 0 0 .7 10.75 10.75 0 0 0 19.876 0c.264-.526.477-1.077.636-1.649M17 12a5 5 0 0 0-5-5"/></svg>
                                </button>
                                <button onclick="deleteFile('${file.filepath.replace(/'/g, "\\'")}')" title="Delete File" class="p-2.5 rounded-lg border border-gray-250 hover:border-red-500 text-gray-500 hover:text-red-600 hover:bg-red-50 transition active:scale-95">
                                    <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/></svg>
                                </button>
                            </div>
                        </div>`;
                    });
                }
            }

            async function deleteOldestDuplicate(hash) {
                if (!confirm("Are you sure you want to delete the oldest duplicate file?")) return;
                const res = await fetch('/api/delete_oldest_duplicate', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({file_hash: hash})
                });
                if (res.ok) {
                    await fetchStats();
                    await fetchViewData('duplicates');
                } else {
                    alert('Error deleting duplicate');
                }
            }

            async function ignoreFile(path) {
                const res = await fetch('/api/ignore_file', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({filepath: path})
                });
                if (res.ok) {
                    await fetchStats();
                    await fetchViewData('untaggable');
                } else {
                    alert('Error ignoring file');
                }
            }

            async function deleteTag(tag) {
                if (!confirm(`Are you sure you want to delete the tag "${tag}" globally? This will remove it from all files.`)) return;
                const res = await fetch('/api/delete_tag', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({tag: tag})
                });
                if (res.ok) {
                    await fetchStats();
                } else {
                    alert('Error deleting tag');
                }
            }

            async function deleteFile(path) {
                if (!confirm("Are you sure you want to delete this file permanently?")) return;
                const res = await fetch('/api/delete_file', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({filepath: path})
                });
                if (res.ok) {
                    await fetchStats();
                    await fetchViewData('untaggable');
                } else {
                    alert('Error deleting file');
                }
            }

            async function fetchStats() {
                const res = await fetch('/api/stats');
                const data = await res.json();

                document.getElementById('stat-processed').innerText = data.processed;
                document.getElementById('stat-not-processed').innerText = data.not_processed;
                document.getElementById('stat-duplicates').innerText = data.duplicates;
                document.getElementById('stat-untaggable').innerText = data.untaggable;

                const progContainer = document.getElementById('progress-container');
                if (data.progress.is_running) {
                    progContainer.classList.remove('hidden');
                    const percent = data.progress.total > 0 ? Math.round((data.progress.current / data.progress.total) * 100) : 0;
                    document.getElementById('progress-bar').style.width = percent + '%';
                    document.getElementById('progress-percent').innerText = percent + '%';
                    document.getElementById('progress-text').innerText = `Processing file ${data.progress.current} of ${data.progress.total}`;
                } else {
                    progContainer.classList.add('hidden');
                }

                const tbody = document.getElementById('tag-table');
                tbody.innerHTML = '';
                for (const [tag, stats] of Object.entries(data.tag_stats)) {
                    tbody.innerHTML += `<tr class="hover:bg-blue-50/50 transition-colors">
                        <td class="p-3 font-semibold text-gray-700">
                            <div class="flex justify-between items-center gap-2">
                                <span>${tag}</span>
                                <button onclick="deleteTag('${tag.replace(/'/g, "\\'")}')" title="Delete Tag" class="p-1 text-red-500 hover:text-red-700 transition active:scale-95 shrink-0">
                                    <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg>
                                </button>
                            </div>
                        </td>
                        <td class="p-3 text-gray-600">${stats.count}</td>
                        <td class="p-3 text-gray-500">${(stats.min_age / 365).toFixed(1)}y</td>
                        <td class="p-3 text-gray-500">${(stats.max_age / 365).toFixed(1)}y</td>
                        <td class="p-3 font-medium text-blue-600">${(stats.avg_age / 365).toFixed(1)}y</td>
                    </tr>`;
                }

                const sugList = document.getElementById('suggested-tags');
                sugList.innerHTML = '';
                document.getElementById('sug-count').innerText = data.suggested_tags.length;
                if (data.suggested_tags.length === 0) {
                    sugList.innerHTML = '<li class="text-gray-400 italic text-center py-4">No suggestions pending</li>';
                }
                data.suggested_tags.forEach(tag => {
                    sugList.innerHTML += `<li class="flex items-center justify-between bg-white p-3 rounded-lg border border-gray-100 shadow-sm group">
                        <span class="font-medium text-gray-700">${tag}</span>
                        <button onclick="approveTag('${tag}', this)" class="bg-gray-100 text-blue-600 px-3 py-1 rounded-md text-xs font-bold hover:bg-blue-600 hover:text-white transition-all">Approve</button>
                    </li>`;
                });

                if (currentTab !== 'processed') {
                    fetchViewData(currentTab);
                }
            }

            async function approveTag(tag, btn) {
                btn.disabled = true;
                btn.innerText = '...';
                try {
                    const res = await fetch('/api/approve_tag', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({tag: tag})
                    });
                    if (res.ok) {
                        btn.innerText = '✓';
                        btn.classList.remove('bg-gray-100', 'text-blue-600', 'hover:bg-blue-600');
                        btn.classList.add('bg-green-100', 'text-green-600');
                        setTimeout(fetchStats, 1000);
                    } else {
                        btn.innerText = 'Err';
                        btn.disabled = false;
                    }
                } catch (e) {
                    btn.innerText = 'Err';
                    btn.disabled = false;
                }
            }

            async function fetchFolders() {
                const res = await fetch('/api/list_folders');
                const data = await res.json();

                const select = document.getElementById('folder-select');
                select.innerHTML = '<option value="">[Watch Root]</option>';

                if (data.folders) {
                    data.folders.forEach(f => {
                        const isSelected = data.current.endsWith(f) ? 'selected' : '';
                        select.innerHTML += `<option value="${f}" ${isSelected}>${f}</option>`;
                    });
                }

                document.getElementById('current-scan-dir').innerText = data.current;
                document.getElementById('current-scan-dir').title = data.current;
            }

            async function changeFolder(folder) {
                const res = await fetch('/api/select_folder', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({folder: folder})
                });
                const data = await res.json();
                if (data.status === 'success') {
                    document.getElementById('current-scan-dir').innerText = data.current;
                    document.getElementById('current-scan-dir').title = data.current;
                    fetchStats();
                } else {
                    alert(data.message || 'Error selecting folder');
                }
            }

            async function chooseFolderInFinder() {
                const btn = document.querySelector('button[onclick="chooseFolderInFinder()"]');
                const origText = btn.innerText;
                btn.innerText = 'Opening Finder...';
                btn.disabled = true;

                try {
                    const res = await fetch('/api/trigger_finder_picker', { method: 'POST' });
                    const data = await res.json();

                    if (data.status === 'success') {
                        document.getElementById('current-scan-dir').innerText = data.current;
                        document.getElementById('current-scan-dir').title = data.current;
                        fetchFolders();
                        fetchStats();
                    } else if (data.status === 'cancelled') {
                        // User cancelled
                    } else {
                        alert(data.message || 'Error choosing folder');
                    }
                } catch (e) {
                    alert('Error communicating with host listener: ' + e);
                } finally {
                    btn.innerText = origText;
                    btn.disabled = false;
                }
            }

            async function startScan() {
                document.getElementById('status').classList.remove('hidden');
                await fetch('/api/start_scan', {method: 'POST'});
                setTimeout(() => document.getElementById('status').classList.add('hidden'), 3000);
            }

            fetchStats();
            fetchFolders();
            setInterval(fetchStats, 5000);
        </script>
    </body>
    </html>
    """
    return HTMLResponse(content=html_content)


if __name__ == "__main__":
    uvicorn.run(app, host=FILEBUG_HOST, port=FILEBUG_PORT)
