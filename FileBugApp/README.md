# FileBug (Native macOS App)

**FileBug** (`ELVate.FileBug`) is a native, App Sandbox–compliant macOS utility for iCloud Drive hygiene, deduplication, and on-device document tagging powered by **Apple Intelligence** (`FoundationModels`) and **Apple Vision OCR**.

## Features
- **Menu Bar & Dock App:** Runs in your Dock while open and hides to the top macOS menu bar when all windows are closed, with quick actions (**Open Dashboard**, **Clean iCloud Clutter**, **Clean & Scan**, **Sync Smart Folders**) and **Launch at Login** (`SMAppService`).
- **Apple ID Binding:** Supports **Sign in with Apple** (`AuthenticationServices`), automatic iCloud identity detection (`ubiquityIdentityToken`), `StoreKit.AppTransaction` verification, and per-Apple-ID SQLite & security-scoped folder bookmark isolation.
- **iCloud Clutter Hygiene:** Preview and reversibly Trash true `0 KB` files, abandoned empty folders, `._*` AppleDouble files, `Thumbs.db`, `desktop.ini`, stale `~$*` Office lock files, stale temp partials, and legacy empty `Review_Similar` folders—while protecting `>0B` APFS dataless iCloud placeholders, package bundles (`.pages`, `.numbers`, `.key`, `.rtfd`), and code trees.
- **On-Device Apple Intelligence & Vision OCR:** Uses `FoundationModels` (`@Generable` structured output with `.contentTagging` and `.permissiveContentTransformations` fallback) plus `Vision` (`VNRecognizeTextRequest`) for scanned PDFs and images, OOXML extraction for `.xlsx`/`.pptx`, and `NSAttributedString` for `.rtf`/`.doc`/`.docx`.
- **Archive Vault & Native Finder Tags:** Applies macOS Finder tags natively (`URLResourceValues.tagNames`), keeps FileBug-blue `.savedSearch` Smart Folders synced directly in your authorized folder, and allows one-click restoration from `_Archive`.
- **Built-in Help:** Press `⌘?` or choose **Help → FileBug Help** (or click **?** in the dashboard header).

## Sidebar & Menu Guide
- **Overview:** Summary counts (`Processed`, `Clutter Cleaned`, `Untaggable`, `Archived`) and Tag Distribution table.
- **Clutter Cleanup:** Dry-run preview and reversible Trash cleanup for `0 KB` files, empty folders, and temp junk, plus cleanup history.
- **Documents:** Filterable list (`Processed`, `Untaggable`, `All`) with AI summaries, tags, Reveal, Ignore, and Trash actions.
- **Archive Vault:** Displays files moved to `_Archive/Duplicates` (exact SHA-256 duplicates) and `_Archive/Versions` (older same-folder drafts) with **Reveal** and one-click **Restore**.
- **Tags:** Edit approved tags, approve Apple Intelligence suggestions, and run **Sync Smart Folders**.
- **Schedule (under Tags):** Expandable schedule (`Off`, `Daily`, `Weekly`, `Monthly` × `Overnight 2:00 AM`, `Morning 7:30 AM`, `Daytime 12:30 PM`) with Power Nap support and 7-day Notification Center reminders.
- **Folder Mode Slider & Structure Backup:** Switch between `Static Folders`, `Static & Smart` (hybrid), and `Smart Folders` (prompts before eliminating static folders), with separate `Backup Structure` and `Restore Static` buttons.

## Requirements & Build
- macOS 26.0+ (Apple Intelligence tagging requires Apple Silicon with Apple Intelligence enabled in System Settings)
- Xcode 26+ / 27.3+

```sh
cd /Users/brettwhitney/src/infra/Personal/FileBugApp
xcodebuild -project FileBug.xcodeproj -scheme FileBug -destination 'platform=macOS' test
```
