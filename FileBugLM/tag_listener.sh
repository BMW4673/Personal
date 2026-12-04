#!/bin/bash
# tag_listener.sh - Runs on the macOS host to apply queued tags and handle Finder folder picking.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -f "$SCRIPT_DIR/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source "$SCRIPT_DIR/.env"
    set +a
fi

DATA_DIR="${FILEBUG_DATA_DIR:-$SCRIPT_DIR/data}"
QUEUE_FILE="${FILEBUG_QUEUE_FILE:-$DATA_DIR/tag_queue.jsonl}"
REQUEST_FILE="$DATA_DIR/folder_picker_request.json"
RESPONSE_FILE="$DATA_DIR/folder_picker_response.json"
TAG_EXE="${FILEBUG_TAG_BIN:-$(command -v tag || echo /opt/homebrew/bin/tag)}"

mkdir -p "$DATA_DIR"
touch "$QUEUE_FILE"

echo "🏷️ Starting Host Tag Listener (data dir: $DATA_DIR)..."

while true; do
    # 1. Handle macOS tagging queue
    if [ -s "$QUEUE_FILE" ]; then
        line=$(head -n 1 "$QUEUE_FILE")

        path=$(printf '%s\n' "$line" | python3 -c "import sys, json; print(json.load(sys.stdin)['path'])")
        tags=$(printf '%s\n' "$line" | python3 -c "import sys, json; print(','.join(json.load(sys.stdin)['tags']))")

        if [ -f "$path" ] && [ -x "$TAG_EXE" ]; then
            echo "Applying tags [$tags] to $path"
            "$TAG_EXE" -a "$tags" "$path"
        fi

        # Remove the processed line
        if [ "$(uname -s)" = "Darwin" ]; then
            sed -i '' '1d' "$QUEUE_FILE"
        else
            sed -i '1d' "$QUEUE_FILE"
        fi
    fi

    # 2. Handle host Finder folder picker requests
    if [ -f "$REQUEST_FILE" ]; then
        echo "Folder picker request received..."
        rm -f "$RESPONSE_FILE"

        selected_path=$(osascript -e 'tell application "System Events"' -e 'activate' -e 'set theFolder to choose folder with prompt "Select folder to scan"' -e 'POSIX path of theFolder' -e 'end tell' 2>/dev/null || true)

        if [ -n "$selected_path" ]; then
            echo "Selected path: $selected_path"
            python3 -c 'import json, sys; print(json.dumps({"status": "success", "path": sys.argv[1]}))' "$selected_path" > "$RESPONSE_FILE"
        else
            echo '{"status": "cancelled"}' > "$RESPONSE_FILE"
        fi
        rm -f "$REQUEST_FILE"
    fi

    sleep 1
done
