# FileBugLM

FileBugLM is an automated macOS document classification, deduplication, version-archiving, and Finder Smart Folder engine powered by on-device **Apple Intelligence** (`FoundationModels` via `apple_inference`, with optional Ollama / OpenAI-compatible fallback) and FastAPI.

---

## Features

- **On-Device Apple Intelligence Tagging (`filebug_core.py`, `apple_inference/`):** Extracts text from PDF, Office (`.docx`, `.doc`, `.rtf`), iWork (`.pages`, `.numbers`, `.key`), and plain-text/code files, then classifies documents against your hierarchical RTF tag taxonomy on-device (with automatic filename-only fallback and optional OpenAI-compatible mode).
- **Native macOS Finder Tags & Smart Folders:** Applies tags via the macOS `tag` CLI (`brew install tag`) and generates `.savedSearch` Smart Folders in `<FILEBUG_WATCH_DIR>/!Smart Folders`.
- **Exact Duplicate & Iterative Version Archiving:** Detects exact SHA-256 duplicates (`_Archive/Duplicates/`) and older iterative revisions (`_Archive/Versions/`), keeping the newest copy active.
- **FastAPI Web Dashboard (`agent.py`):** Displays processed/pending/duplicate/untaggable metrics, tag distribution & age stats, suggested new tag approvals, folder selection, and live scan progress on `127.0.0.1:8000`.
- **CLI & Host Listener (`filebug_runner.py`, `tag_listener.sh`):** Supports scheduled/headless scans (`--scan`, `--dry-run`, `--sync-folders`, `--stats`) and optional Finder folder-picker / tag-queue IPC.

---

## Directory Structure

```text
FileBugLM/
├── agent.py                     # FastAPI web dashboard & REST API (:8000)
├── filebug_core.py              # Core scanner, extractor, deduplicator, & LLM classifier
├── filebug_runner.py            # CLI runner for manual or launchd execution
├── cleanup_non_user_tags.py     # Utility to strip tags from non-user file extensions
├── generate_smart_folders.py    # Standalone .savedSearch Smart Folder generator
├── start_dashboard.sh           # Helper script to activate venv and launch agent.py
├── tag_listener.sh              # Host listener for tag_queue.jsonl & Finder folder picker
├── apple_inference/             # Swift FoundationModels CLI for on-device Apple Intelligence
├── Launch_FileBug.applescript   # AppleScript launcher (can be compiled to Launch_FileBug.app)
├── Tag_Metadata.example.rtf     # Sample hierarchical tag taxonomy (copy to Tag_Metadata.rtf)
├── .env.example                 # Environment variable template (copy to .env)
├── requirements.txt             # Python dependencies
├── assets/logo.svg              # Dashboard SVG icon
└── data/.gitkeep                # Runtime data directory (SQLite DB, queues, IPC files)
```

---

## Prerequisites

- **macOS 26+** with Apple Intelligence enabled (or Linux / older macOS using `LLM_BACKEND=openai` with Ollama)
- **Swift 6.3+ / Xcode 26+** (to build `./apple_inference` on macOS)
- **Python 3.10+**
- **`tag` CLI** (for writing Finder tags on macOS):
  ```bash
  brew install tag
  ```

---

## Setup

### 1. Build `apple_inference` & Install Python Dependencies

```bash
cd apple_inference && swift build -c release && cd ..
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment & Tag Taxonomy

```bash
cp .env.example .env
cp Tag_Metadata.example.rtf Tag_Metadata.rtf
```

Edit `.env` to set `FILEBUG_WATCH_DIR` (defaults to `~/Documents`; for iCloud Drive on macOS, set `~/Library/Mobile Documents/com~apple~CloudDocs`). By default `LLM_BACKEND=apple-intelligence` uses the compiled `apple_inference` CLI on-device; set `LLM_BACKEND=openai` along with `OLLAMA_URL` / `OLLAMA_MODEL` if you prefer an HTTP endpoint.

Edit `Tag_Metadata.rtf` in TextEdit (using top-level lines for parent categories and indented lines for sub-tags) to define your personal tag vocabulary.

### 3. Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `FILEBUG_WATCH_DIR` | `~/Documents` | Root directory scanned for documents (`_Archive` and `!Smart Folders` are created here) |
| `FILEBUG_DATA_DIR` | `./data` | Directory for SQLite index, tag queue, and Finder picker IPC JSON files |
| `FILEBUG_DB_PATH` | `./data/file_index.db` | SQLite index database path |
| `FILEBUG_TAGS_FILE` | `./Tag_Metadata.rtf` | RTF tag taxonomy file (falls back to `Tag_Metadata.example.rtf` if absent) |
| `FILEBUG_QUEUE_FILE` | `./data/tag_queue.jsonl` | Queue file consumed by `tag_listener.sh` |
| `FILEBUG_TAG_BIN` | `/opt/homebrew/bin/tag` | Path to the `tag` CLI binary |
| `FILEBUG_HOST` | `127.0.0.1` | FastAPI listen address |
| `FILEBUG_PORT` | `8000` | FastAPI listen port |
| `LLM_BACKEND` | `apple-intelligence` | Classification engine: `apple-intelligence` (default) or `openai` |
| `APPLE_INFERENCE_BIN` | Auto-detected | Path to compiled `apple_inference` CLI (checks `PATH`, `~/.local/bin`, `./apple_inference/.build`) |
| `OLLAMA_URL` | `http://localhost:11434` | Ollama base URL (used only when `LLM_BACKEND=openai`) |
| `OLLAMA_MODEL` | `gemma2:9b` | Model name passed to chat completions API (when `LLM_BACKEND=openai`) |

---

## Usage

### Web Dashboard

```bash
chmod +x start_dashboard.sh tag_listener.sh
./start_dashboard.sh
```

Open `http://127.0.0.1:8000` in your browser. If you want to use the **"Choose Folder in Finder..."** button in the UI, run `./tag_listener.sh` in a second terminal or as a LaunchAgent.

To build a clickable macOS app bundle from the included AppleScript:

```bash
osacompile -o Launch_FileBug.app Launch_FileBug.applescript
```

### CLI Runner (`filebug_runner.py`)

```bash
# Dry-run scan without modifying files or database
python3 filebug_runner.py --dry-run

# Execute full scan, archiving, tagging, and Smart Folder sync
python3 filebug_runner.py --scan

# Scan a single folder without recursing, forcing re-evaluation
python3 filebug_runner.py --scan --dir ~/Documents/Taxes --shallow --force

# Regenerate Finder Smart Folders only
python3 filebug_runner.py --sync-folders

# Print index statistics
python3 filebug_runner.py --stats
```

### Utilities

```bash
# Generate .savedSearch Smart Folders directly from Tag_Metadata.rtf
python3 generate_smart_folders.py

# Remove Finder tags from any previously indexed non-user file extensions
python3 cleanup_non_user_tags.py
```

---

## Running via macOS LaunchAgent (`launchd`)

To run scheduled scans or keep the dashboard running in the background on macOS, create a plist in `~/Library/LaunchAgents/`:

### Scheduled Autonomous Scan (`~/Library/LaunchAgents/com.filebuglm.runner.plist`)

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.filebuglm.runner</string>
    <key>WorkingDirectory</key>
    <string>/path/to/FileBugLM</string>
    <key>ProgramArguments</key>
    <array>
        <string>/path/to/FileBugLM/venv/bin/python3</string>
        <string>/path/to/FileBugLM/filebug_runner.py</string>
        <string>--scan</string>
    </array>
    <key>StartInterval</key>
    <integer>3600</integer>
    <key>StandardOutPath</key>
    <string>/path/to/FileBugLM/data/runner.log</string>
    <key>StandardErrorPath</key>
    <string>/path/to/FileBugLM/data/runner.err.log</string>
</dict>
</plist>
```

Load the agent with:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.filebuglm.runner.plist
```

You can create a similar `KeepAlive` LaunchAgent pointing to `/path/to/FileBugLM/start_dashboard.sh` (or `tag_listener.sh`) if you want the web dashboard or Finder listener active across logins.
