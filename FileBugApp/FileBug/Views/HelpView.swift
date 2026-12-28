import SwiftUI

struct HelpTopic: Identifiable, Hashable {
    let id: String
    let title: String
    let icon: String
    let summary: String
    let bullets: [String]
}

struct HelpView: View {
    @State private var searchText = ""
    @State private var selectedTopicID: String? = "getting-started"

    private let topics: [HelpTopic] = [
        HelpTopic(
            id: "getting-started",
            title: "Getting Started",
            icon: "sparkles",
            summary: "Authorize your iCloud Drive (or target folder) once, optionally link your Apple ID, and run a preview before making changes.",
            bullets: [
                "Click 'Select iCloud Drive Folder...' (or 'Choose Folder...') to grant sandbox access. FileBug remembers this permission securely across launches.",
                "Click 'Preview Clutter' on the top bar to inspect 0 KB files, empty folders, and temp junk without moving anything.",
                "Click 'Clean & Scan' to move clutter to Trash, archive exact materialized duplicates and older same-folder revisions, tag documents with on-device Apple Intelligence, and sync Finder Smart Folders.",
                "Use the sidebar Schedule menu (below Tags) to run Clean & Scan automatically Daily, Weekly, or Monthly during Overnight (2:00 AM), Morning (7:30 AM), or Daytime (12:30 PM). On AC power with macOS Power Nap enabled, FileBug can also run scheduled scans in background dark-wake; otherwise it catches up on wake. If no scan runs for 7 days, FileBug posts a reminder in Notification Center.",
                "Closing the last FileBug window removes FileBug from the Dock while keeping it running in the top macOS menu bar. Click the menu bar bug icon anytime to reopen."
            ]
        ),
        HelpTopic(
            id: "menu-reference",
            title: "Sidebar & Menu Guide",
            icon: "sidebar.left",
            summary: "A quick definition of every tab, sidebar control, and header button in FileBug.",
            bullets: [
                "Overview: Displays summary counts (Processed, Clutter Cleaned, Untaggable, Archived) and a Tag Distribution table showing file counts and average document age per tag.",
                "Clutter Cleanup: Scans for 0 KB empty files, abandoned empty folders, and OS/Office temp junk. Use 'Dry Run Preview' to inspect items first, 'Move Clutter to Trash' to clean them reversibly, or view your cleanup history.",
                "Documents: Lists all indexed files with filters for Processed, Untaggable, or All. Shows Apple Intelligence's 1-sentence summary, applied Finder tags, and buttons to Reveal in Finder, Ignore, or move Untaggable files to Trash.",
                "Archive Vault: Your safety vault for older versions and exact duplicates. When FileBug finds an exact duplicate or an older same-folder draft (like Report_v1.pdf), it moves it to '_Archive/Duplicates' or '_Archive/Versions' instead of deleting it. Use 'Reveal' to inspect or 'Restore' to return any file to its original folder.",
                "Tags: Manage your approved tag taxonomy (add custom tags or delete tags), approve new tags suggested by Apple Intelligence, and click 'Sync Smart Folders' to update your Finder Smart Folders.",
                "Schedule (expandable below Tags): Configure automatic Clean & Scan runs (Off, Daily, Weekly by weekday, or Monthly by day 1–28) for Overnight (2:00 AM), Morning (7:30 AM), or Daytime (12:30 PM).",
                "Folders (expandable below Schedule): Displays your authorized folder (such as 'iCloud Drive') with 'Choose...' to switch folders, the 3-step Folder Mode Slider (Static › Static & Smart › Smart), and separate 'Backup Structure' / 'Restore' buttons.",
                "Appearance (3-position slider below Folders): Slide or click between Light, System, and Dark.",
                "Launch at Login (below Appearance): Toggle whether FileBug starts automatically when you log in to macOS.",
                "Sidebar Bottom Controls: Link or sign out your Apple ID (separates databases and folder permissions per Apple ID) and view iCloud/App Store status.",
                "Top Bar & Menu Bar: 'Preview Clutter' and 'Clean & Scan' show a live file counter and ETA countdown while the bug's shell opens and wings flap; '?' opens this Help guide (⌘?)."
            ]
        ),
        HelpTopic(
            id: "apple-id",
            title: "Apple ID & Privacy",
            icon: "person.crop.circle.badge.checkmark",
            summary: "FileBug runs 100% on-device inside the macOS App Sandbox with zero telemetry or third-party AI servers.",
            bullets: [
                "Sign in with Apple (sidebar) binds your FileBug database, tag taxonomy, and folder bookmarks to your Apple ID.",
                "iCloud identity detection monitors your active Mac iCloud account automatically.",
                "StoreKit AppTransaction verifies Mac App Store ownership locally.",
                "All document text extraction, Vision OCR, and Apple Intelligence classification stay strictly on your Mac."
            ]
        ),
        HelpTopic(
            id: "clutter-cleanup",
            title: "0 KB Files & Clutter Cleanup",
            icon: "trash.slash",
            summary: "Safely moves genuine clutter to macOS Trash without touching iCloud-evicted placeholders or package internals.",
            bullets: [
                "Cleaned items: true 0 KB files (0 bytes), abandoned empty folders, AppleDouble ('._*') files, 'Thumbs.db', 'desktop.ini', orphaned Office lock files ('~$*' older than 24 hours), stale partial downloads ('.tmp', '.crdownload', '.part', '.download' older than 7 days), and legacy empty 'Review_Similar' folders.",
                "Protected cloud files: APFS dataless placeholders (files > 0 bytes evicted to iCloud) are NEVER treated as 0 KB files or hashed for deduplication.",
                "Protected system & developer files: '.localized', '.gitkeep', '__init__.py', 'py.typed', 'REQUESTED', '.marker', iWork/macOS bundles ('.pages', '.numbers', '.key', '.rtfd', '.app', '.xcodeproj'), and code/dependency folders ('.git', 'node_modules', 'venv', '_internal') are always preserved.",
                "Reversible by design: every cleaned file or folder is moved to macOS Trash rather than permanently erased."
            ]
        ),
        HelpTopic(
            id: "apple-intelligence",
            title: "Apple Intelligence & Vision OCR",
            icon: "brain.head.profile",
            summary: "Combines Apple FoundationModels structured classification with Vision OCR so scanned PDFs and screenshots are tagged accurately.",
            bullets: [
                "Requires macOS 26.0 or later with Apple Intelligence enabled in System Settings > Apple Intelligence & Siri for automated tagging.",
                "Uses FoundationModels guided generation (@Generable) with content-tagging and permissive fallback models, respecting each model's context token limit.",
                "Scanned PDFs (< 80 characters of embedded text) and images (JPG, PNG, HEIC) are read locally using Apple Vision OCR (VNRecognizeTextRequest).",
                "Also reads Word/RTF (NSAttributedString), Excel/PowerPoint OOXML (.xlsx/.pptx), and Spotlight metadata for evicted iWork files.",
                "If Apple Intelligence is unavailable or disabled, Clutter Cleanup, Deduplication, Smart Folders, and Archive Restore continue working normally."
            ]
        ),
        HelpTopic(
            id: "duplicates-archive",
            title: "Duplicates, Versions & Archive Vault",
            icon: "archivebox",
            summary: "Identifies exact duplicates and same-folder iterative drafts while keeping an easy one-click Restore vault.",
            bullets: [
                "Exact duplicates: computed using SHA-256 on materialized files and complete bundles only. Evicted/dataless and 0 KB files are excluded so unrelated files never collide.",
                "Iterative versions: compares files sharing a canonical stem only within the same folder and only when an explicit version marker ('v2', '(1)', 'copy', 'draft', 'final', 'revised', 'updated', or date stamp) is present. Boilerplate files like README or LICENSE are skipped.",
                "Archive Vault tab: lists everything inside '_Archive/Duplicates' and '_Archive/Versions'. Click 'Reveal' to inspect in Finder or 'Restore' to return any file to its original folder."
            ]
        ),
        HelpTopic(
            id: "tags-smart-folders",
            title: "Finder Tags & Smart Folders",
            icon: "tag",
            summary: "Applies native macOS Finder tags and maintains live FileBug-blue Finder Smart Folders directly inside your authorized folder.",
            bullets: [
                "Add or remove approved tags directly in the Tags tab, or approve new tags suggested by Apple Intelligence.",
                "Tags are applied natively using macOS Finder tag attributes (no external scripts required).",
                "Click 'Sync Smart Folders' to generate FileBug-blue Smart Folders directly inside your authorized folder and automatically trash stale Smart Folders for deleted tags."
            ]
        ),
        HelpTopic(
            id: "troubleshooting",
            title: "Troubleshooting",
            icon: "wrench.and.screwdriver",
            summary: "Quick answers for common sandbox, iCloud, and Apple Intelligence questions.",
            bullets: [
                "Apple Intelligence shows Unavailable: open System Settings > Apple Intelligence & Siri and ensure Apple Intelligence is turned on and model assets have finished downloading.",
                "Folder access prompt reappears: re-select the root folder once via 'Choose Folder...' so macOS refreshes the security-scoped bookmark.",
                "Want to undo a cleanup or archive? Open macOS Trash to put cleaned clutter back, or use the Archive Vault tab's Restore button for archived duplicates/versions.",
                "Support & source documentation: ELVate Services and Solutions, LLC · Bundle ID ELVate.FileBug."
            ]
        )
    ]

    private var filteredTopics: [HelpTopic] {
        let q = searchText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return topics }
        return topics.filter { topic in
            topic.title.lowercased().contains(q)
            || topic.summary.lowercased().contains(q)
            || topic.bullets.contains { $0.lowercased().contains(q) }
        }
    }

    private var activeTopic: HelpTopic {
        filteredTopics.first { $0.id == selectedTopicID } ?? filteredTopics.first ?? topics[0]
    }

    var body: some View {
        NavigationSplitView {
            List(filteredTopics, selection: $selectedTopicID) { topic in
                Label(topic.title, systemImage: topic.icon)
                    .tag(topic.id)
            }
            .searchable(text: $searchText, prompt: "Search FileBug Help")
            .navigationSplitViewColumnWidth(min: 200, ideal: 220)
        } detail: {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    HStack(spacing: 12) {
                        Image(systemName: activeTopic.icon)
                            .font(.system(size: 28))
                            .foregroundStyle(.blue)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(activeTopic.title)
                                .font(.title.bold())
                            Text("FileBug User Guide")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }

                    Text(activeTopic.summary)
                        .font(.body)
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(Color.blue.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))

                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(activeTopic.bullets, id: \.self) { point in
                            HStack(alignment: .top, spacing: 10) {
                                Image(systemName: "checkmark.circle.fill")
                                    .foregroundStyle(.blue)
                                    .padding(.top, 2)
                                Text(point)
                                    .font(.body)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                }
                .padding(24)
            }
            .frame(minWidth: 480, minHeight: 420)
        }
        .frame(minWidth: 700, minHeight: 460)
    }
}
