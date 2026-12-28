import Foundation
import AppKit

/// Manages App Sandbox security-scoped folder bookmarks scoped per active Apple ID
/// so each signed-in Apple ID retains its own authorized folder access across restarts.
@MainActor
final class BookmarkManager: ObservableObject {
    static let shared = BookmarkManager()

    private let legacyBookmarkKey = "com.elvate.filebug.targetFolderBookmark"
    @Published private(set) var authorizedFolderURL: URL?

    private var activeScopedURL: URL?
    private var accountObserver: NSObjectProtocol?

    init() {
        restoreBookmark()
        accountObserver = NotificationCenter.default.addObserver(
            forName: .fileBugAccountDidChange,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                self?.restoreBookmark()
            }
        }
    }

    private func currentBookmarkKey() -> String {
        "ELVate.FileBug.folderBookmark.\(AppleAccountManager.shared.activeScopeID)"
    }

    nonisolated static func finderDisplayPath(for url: URL) -> String {
        let path = url.standardizedFileURL.path
        let marker = "/Library/Mobile Documents/com~apple~CloudDocs"
        if let range = path.range(of: marker) {
            let suffix = String(path[range.upperBound...]).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            if suffix.isEmpty {
                return "iCloud Drive"
            }
            let parts = suffix.split(separator: "/").map(String.init)
            return (["iCloud Drive"] + parts).joined(separator: " ▸ ")
        }
        return FileManager.default.displayName(atPath: path)
    }

    nonisolated static func isICloudURL(_ url: URL) -> Bool {
        url.standardizedFileURL.path.contains("/Library/Mobile Documents/com~apple~CloudDocs")
    }

    func restoreBookmark() {
        let scopedKey = currentBookmarkKey()
        var data = UserDefaults.standard.data(forKey: scopedKey)
        if data == nil, let legacy = UserDefaults.standard.data(forKey: legacyBookmarkKey) {
            UserDefaults.standard.set(legacy, forKey: scopedKey)
            data = legacy
        }

        guard let data else {
            activeScopedURL?.stopAccessingSecurityScopedResource()
            activeScopedURL = nil
            authorizedFolderURL = nil
            return
        }

        var isStale = false
        do {
            let url = try URL(
                resolvingBookmarkData: data,
                options: [.withSecurityScope],
                relativeTo: nil,
                bookmarkDataIsStale: &isStale
            )
            if url.startAccessingSecurityScopedResource() {
                activeScopedURL?.stopAccessingSecurityScopedResource()
                activeScopedURL = url
                authorizedFolderURL = url
                if isStale {
                    saveBookmark(for: url)
                }
            }
        } catch {
            authorizedFolderURL = nil
        }
    }

    func promptForFolder() {
        let panel = NSOpenPanel()
        panel.title = "Choose iCloud Drive or Target Folder"
        panel.message = "Select the folder FileBug should organize, deduplicate, and clean."
        panel.prompt = "Grant Access"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = false

        let cloudDocs = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Mobile Documents/com~apple~CloudDocs")
        if FileManager.default.fileExists(atPath: cloudDocs.path) {
            panel.directoryURL = cloudDocs
        }

        if panel.runModal() == .OK, let selected = panel.url {
            if selected.startAccessingSecurityScopedResource() {
                activeScopedURL?.stopAccessingSecurityScopedResource()
                activeScopedURL = selected
                authorizedFolderURL = selected
                saveBookmark(for: selected)
            }
        }
    }

    private func saveBookmark(for url: URL) {
        if let data = try? url.bookmarkData(
            options: [.withSecurityScope],
            includingResourceValuesForKeys: nil,
            relativeTo: nil
        ) {
            UserDefaults.standard.set(data, forKey: currentBookmarkKey())
        }
    }
}
