import Foundation
import AppKit
import ServiceManagement

@MainActor
final class AppViewModel: ObservableObject {
    static let shared = AppViewModel()

    @Published var capabilities: AppCapabilities
    @Published var progress = ScanProgress()
    @Published var files: [IndexedFileRecord] = []
    @Published var approvedTags: [String] = []
    @Published var suggestedTags: [String] = []
    @Published var tagStats: [TagStat] = []
    @Published var cleanupPreview: CleanupReport?
    @Published var cleanupHistory: [CleanupLogEntry] = []
    @Published var archivedItems: [ArchivedItem] = []
    @Published var statusBanner: String?
    @Published var launchAtLogin: Bool = false
    @Published var organizationMode: FolderOrganizationMode = .hybrid
    @Published var structureBackup: FolderStructureSnapshot?
    @Published var showSmartMigrationAlert: Bool = false
    @Published var selectedTab: DashboardTab = .overview
    @Published var selectedTagFilter: String? = nil
    @Published var documentSearchQuery: String = ""
    @Published var documentStatusFilter: String = "all"
    @Published var tagCounts: [String: Int] = [:]
    @Published var suggestedMatchCounts: [String: Int] = [:]
    @Published var libraryMetrics: LibraryMetrics = LibraryMetrics()
    @Published var aiInsights: LibraryInsightsSummary? = nil
    @Published var isGeneratingInsights: Bool = false
    @Published var entityTimelines: [EntityTimelineEntry] = []
    @Published var lifecycleAlerts: [LifecycleAlert] = []
    @Published var archiveQuestion: String = ""
    @Published var archiveAnswer: String? = nil
    @Published var archiveAnswerRecords: [IndexedFileRecord] = []
    @Published var isAskingArchive: Bool = false

    let bookmarks = BookmarkManager.shared
    let account = AppleAccountManager.shared
    let schedule = ScheduleManager.shared
    private let db = DatabaseService.shared
    private let engine = FileHygieneEngine.shared
    private let ai = AppleIntelligenceService.shared
    private var accountObserver: NSObjectProtocol?

    init() {
        self.capabilities = ai.checkCapabilities()
        self.launchAtLogin = (SMAppService.mainApp.status == .enabled)
        db.switchAccountScope(account.activeScopeID)
        loadModeAndBackup()
        ensureSmartFoldersIfEnabled()
        refreshAll()

        schedule.start { [weak self] in
            Task { @MainActor in
                guard let self, self.bookmarks.authorizedFolderURL != nil, !self.progress.isRunning else { return }
                self.runCleanAndScan()
            }
        }

        accountObserver = NotificationCenter.default.addObserver(
            forName: .fileBugAccountDidChange,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.db.switchAccountScope(self.account.activeScopeID)
                self.loadModeAndBackup()
                self.refreshAll()
            }
        }
    }

    private func modeDefaultsKey() -> String {
        "ELVate.FileBug.organizationMode.\(account.activeScopeID)"
    }

    private func insightsDefaultsKey() -> String {
        "ELVate.FileBug.aiInsights.\(account.activeScopeID)"
    }

    private func loadModeAndBackup() {
        let raw = UserDefaults.standard.object(forKey: modeDefaultsKey()) as? Int
        self.organizationMode = FolderOrganizationMode.fromStoredValue(raw)
        if raw == 2 {
            // Migrate legacy smartOnly (2) safely to non-destructive hybrid mode
            UserDefaults.standard.set(FolderOrganizationMode.hybrid.rawValue, forKey: modeDefaultsKey())
        }
        self.structureBackup = engine.loadStructureBackup(scopeID: account.activeScopeID)
        if let data = UserDefaults.standard.data(forKey: insightsDefaultsKey()),
           let decoded = try? JSONDecoder().decode(LibraryInsightsSummary.self, from: data) {
            self.aiInsights = decoded
        } else {
            self.aiInsights = nil
        }
    }

    private func ensureSmartFoldersIfEnabled() {
        guard organizationMode != .staticOnly, let folder = bookmarks.authorizedFolderURL else { return }
        let fm = FileManager.default
        let legacySmartDir = folder.appendingPathComponent("!Smart Folders", isDirectory: true)
        let rootSmartSearches = (try? fm.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil))?
            .filter { $0.pathExtension == "savedSearch" } ?? []
        if fm.fileExists(atPath: legacySmartDir.path) || rootSmartSearches.isEmpty {
            _ = engine.syncSmartFolders(in: folder)
        }
    }

    func requestOrganizationMode(_ target: FolderOrganizationMode) {
        guard target != organizationMode else { return }
        organizationMode = target
        UserDefaults.standard.set(target.rawValue, forKey: modeDefaultsKey())
        if let folder = bookmarks.authorizedFolderURL {
            if target == .staticOnly {
                engine.removeSmartFolders(in: folder)
                statusBanner = "Switched to Tags Only (best for iPhone & iPad; .savedSearch Smart Folders removed while Finder Tags and 'Tagged Files' remain synced)."
            } else {
                let count = engine.syncSmartFolders(in: folder)
                statusBanner = "Switched to Tags + Smart Folders (\(count) macOS Smart Folders synced; all physical folders preserved)."
            }
        }
    }

    func backupFolderStructureNow() {
        guard !progress.isRunning else { return }
        guard let folder = bookmarks.authorizedFolderURL else {
            chooseFolder()
            return
        }
        let scopeID = account.activeScopeID
        let snap = engine.snapshotFolderStructure(in: folder)
        do {
            try engine.saveStructureBackup(snap, scopeID: scopeID)
            structureBackup = snap
            statusBanner = "Structure backup saved: \(snap.files.count) file(s) across \(snap.directories.count) static folder(s)."
        } catch {
            statusBanner = "Backup failed: \(error.localizedDescription)"
        }
    }

    func restoreStaticFoldersFromBackup() {
        guard !progress.isRunning else { return }
        guard let folder = bookmarks.authorizedFolderURL, let snap = structureBackup else { return }
        progress = ScanProgress(isRunning: true, phase: "Restoring static folders...", current: 0, total: 0)
        Task.detached { [weak self] in
            guard let self else { return }
            let res = self.engine.restoreStaticFolders(in: folder, snapshot: snap)
            await MainActor.run {
                self.progress = ScanProgress(isRunning: false, phase: "Idle", current: 0, total: 0)
                self.statusBanner = "Restored \(res.createdFolders) folder(s) and moved \(res.restoredFiles) file(s) back to static structure."
                self.refreshAll()
            }
        }
    }

    func refreshAll() {
        capabilities = ai.checkCapabilities()
        files = db.fetchAllFiles()
        approvedTags = db.fetchAllTags(suggested: false)
        suggestedTags = db.fetchAllTags(suggested: true)
        cleanupHistory = db.fetchCleanupHistory()

        if let folder = bookmarks.authorizedFolderURL {
            archivedItems = engine.listArchivedItems(in: folder)
        } else {
            archivedItems = []
        }

        // Compute tag stats
        var buckets: [String: [Int]] = [:]
        var counts: [String: Int] = [:]
        for file in files where file.status == "processed" {
            for tag in file.tags {
                buckets[tag, default: []].append(file.ageDays)
                counts[tag, default: 0] += 1
            }
        }
        tagCounts = counts
        tagStats = buckets.map { (tag, ages) in
            let minA = ages.min() ?? 0
            let maxA = ages.max() ?? 0
            let avgA = ages.isEmpty ? 0.0 : Double(ages.reduce(0, +)) / Double(ages.count)
            return TagStat(name: tag, count: ages.count, minAgeDays: minA, maxAgeDays: maxA, avgAgeDays: avgA)
        }.sorted { $0.count > $1.count }

        var matchCounts: [String: Int] = [:]
        let activeFiles = files.filter { $0.status != "ignored" && $0.archivePath == nil }
        for sug in suggestedTags {
            matchCounts[sug] = activeFiles.filter {
                AppleIntelligenceService.doesRecordMatchTag(tag: sug, filepath: $0.filepath, filename: $0.filename, purpose: $0.purpose)
            }.count
        }
        suggestedMatchCounts = matchCounts

        libraryMetrics = AppleIntelligenceService.computeLibraryMetrics(
            files: files,
            approvedTags: approvedTags,
            suggestedTags: suggestedTags,
            rootURL: bookmarks.authorizedFolderURL
        )
        entityTimelines = AppleIntelligenceService.buildEntityTimelines(files: files)
        lifecycleAlerts = AppleIntelligenceService.computeLifecycleAlerts(files: files)
    }

    func askYourArchive() {
        let q = archiveQuestion.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty, !isAskingArchive else { return }
        isAskingArchive = true
        let snapshot = files
        Task.detached { [weak self] in
            guard let self else { return }
            let result = await self.ai.askArchive(question: q, files: snapshot)
            await MainActor.run {
                self.archiveAnswer = result.answer
                self.archiveAnswerRecords = result.matchedRecords
                self.isAskingArchive = false
            }
        }
    }

    func generateInsights() {
        guard !isGeneratingInsights else { return }
        isGeneratingInsights = true
        let metricsSnapshot = libraryMetrics
        let samplePurposes = files
            .filter { rec in
                guard rec.status != "ignored" && rec.archivePath == nil else { return false }
                let isAIGen = rec.tags.contains { AppleIntelligenceService.normalizeTagKey($0) == "aigenerated" }
                return !isAIGen && !rec.purpose.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            }
            .prefix(35)
            .map { rec -> String in
                let tagPrefix = rec.tags.isEmpty ? "" : "[\(rec.tags.joined(separator: ", "))] "
                return "\(tagPrefix)\(rec.purpose)"
            }
        let key = insightsDefaultsKey()

        Task.detached { [weak self] in
            guard let self else { return }
            let summary = await self.ai.generateLibraryInsights(
                metrics: metricsSnapshot,
                samplePurposes: samplePurposes
            )
            if let data = try? JSONEncoder().encode(summary) {
                UserDefaults.standard.set(data, forKey: key)
            }
            await MainActor.run {
                self.aiInsights = summary
                self.isGeneratingInsights = false
                self.statusBanner = "Generated on-device Library Insights."
            }
        }
    }

    func chooseFolder() {
        bookmarks.promptForFolder()
        refreshAll()
    }

    func previewClutter() {
        guard !progress.isRunning else { return }
        guard let folder = bookmarks.authorizedFolderURL else {
            chooseFolder()
            return
        }
        progress = ScanProgress(isRunning: true, phase: "Checking for 0 KB files & empty folders...", current: 0, total: 0)
        Task.detached { [weak self] in
            guard let self else { return }
            let report = self.engine.cleanClutter(in: folder, dryRun: true, includeDownloads: true)
            await MainActor.run {
                self.cleanupPreview = report
                self.progress = ScanProgress(isRunning: false, phase: "Idle", current: 0, total: 0)
                self.statusBanner = "Preview: \(report.items.count) clutter item(s) found."
            }
        }
    }

    func executeClutterCleanup() {
        guard !progress.isRunning else { return }
        guard let folder = bookmarks.authorizedFolderURL else {
            chooseFolder()
            return
        }
        progress = ScanProgress(isRunning: true, phase: "Moving clutter to Trash...", current: 0, total: 0)
        Task.detached { [weak self] in
            guard let self else { return }
            let report = self.engine.cleanClutter(in: folder, dryRun: false, includeDownloads: true)
            await MainActor.run {
                self.cleanupPreview = report
                self.progress = ScanProgress(isRunning: false, phase: "Idle", current: 0, total: 0)
                self.statusBanner = "Moved \(report.items.count) clutter item(s) to Trash."
                self.schedule.markScanCompleted()
                self.refreshAll()
            }
        }
    }

    func runCleanAndScan(force: Bool = false) {
        guard !progress.isRunning else { return }
        guard let folder = bookmarks.authorizedFolderURL else {
            chooseFolder()
            return
        }
        let activeMode = organizationMode
        progress = ScanProgress(isRunning: true, phase: "Starting...", current: 0, total: 0)
        Task.detached { [weak self] in
            guard let self else { return }
            let result = await self.engine.scanAndOrganize(
                in: folder,
                dryRun: false,
                cleanFirst: true,
                force: force,
                organizationMode: activeMode,
                onProgress: { prog in
                    Task { @MainActor in
                        self.progress = prog
                    }
                }
            )
            await MainActor.run {
                self.cleanupPreview = result.cleanup
                let cleaned = result.cleanup?.items.count ?? 0
                self.statusBanner = "Cleaned \(cleaned) clutter item(s), tagged \(result.processed) file(s) (moved into 'Tagged Files'), archived \(result.archived)."
                self.schedule.markScanCompleted()
                self.refreshAll()
            }
        }
    }

    func syncSmartFolders() {
        guard let folder = bookmarks.authorizedFolderURL else {
            chooseFolder()
            return
        }
        let count = engine.syncSmartFolders(in: folder)
        statusBanner = "Synced \(count) Smart Folder(s) in '\(BookmarkManager.finderDisplayPath(for: folder))'."
    }

    func approveTag(_ tag: String, applyToMatches: Bool = false) {
        db.approveTag(tag)
        var matched = 0
        if applyToMatches, let folder = bookmarks.authorizedFolderURL {
            matched = engine.applyTagToMatchingRecords(tag: tag, in: folder)
        }
        if let folder = bookmarks.authorizedFolderURL, organizationMode != .staticOnly {
            _ = engine.syncSmartFolders(in: folder)
        }
        if applyToMatches {
            statusBanner = "Approved '\(tag)' and tagged \(matched) matching document(s)."
        } else {
            statusBanner = "Approved tag '\(tag)'."
        }
        refreshAll()
    }

    func applyTagToMatchingFiles(_ tag: String) {
        guard let folder = bookmarks.authorizedFolderURL else { return }
        let matched = engine.applyTagToMatchingRecords(tag: tag, in: folder)
        if organizationMode != .staticOnly {
            _ = engine.syncSmartFolders(in: folder)
        }
        statusBanner = "Applied '\(tag)' to \(matched) matching document(s)."
        refreshAll()
    }

    func addCustomTag(_ raw: String, applyToMatches: Bool = false) {
        guard let clean = AppleIntelligenceService.sanitizeTagName(raw) else { return }
        db.upsertTag(name: clean, parent: nil, isSuggested: false)
        var matched = 0
        if applyToMatches, let folder = bookmarks.authorizedFolderURL {
            matched = engine.applyTagToMatchingRecords(tag: clean, in: folder)
        }
        if let folder = bookmarks.authorizedFolderURL, organizationMode != .staticOnly {
            _ = engine.syncSmartFolders(in: folder)
        }
        if applyToMatches {
            statusBanner = "Added '\(clean)' and tagged \(matched) matching document(s)."
        } else {
            statusBanner = "Added tag '\(clean)'."
        }
        refreshAll()
    }

    func renameTag(from oldName: String, to rawNewName: String) {
        guard let newName = AppleIntelligenceService.sanitizeTagName(rawNewName), newName != oldName else { return }
        let affected = files.filter { $0.tags.contains(where: { $0.caseInsensitiveCompare(oldName) == .orderedSame }) }
        db.renameTag(from: oldName, to: newName)
        for rec in affected {
            let next = rec.tags.map { $0.caseInsensitiveCompare(oldName) == .orderedSame ? newName : $0 }
            let url = URL(fileURLWithPath: rec.filepath)
            if FileManager.default.fileExists(atPath: url.path) {
                _ = engine.setFinderTags(next, to: url)
            }
        }
        if let folder = bookmarks.authorizedFolderURL, organizationMode != .staticOnly {
            _ = engine.syncSmartFolders(in: folder)
        }
        if selectedTagFilter == oldName {
            selectedTagFilter = newName
        }
        statusBanner = "Renamed '\(oldName)' to '\(newName)' across \(affected.count) document(s)."
        refreshAll()
    }

    func deleteTag(_ tag: String) {
        db.deleteTag(tag)
        if let folder = bookmarks.authorizedFolderURL, organizationMode != .staticOnly {
            _ = engine.syncSmartFolders(in: folder)
        }
        if selectedTagFilter == tag {
            selectedTagFilter = nil
        }
        refreshAll()
    }

    // MARK: - Document Review & Tag Editing

    func openDocumentsForTag(_ tag: String) {
        selectedTagFilter = tag
        documentStatusFilter = "all"
        documentSearchQuery = ""
        selectedTab = .documents
    }

    func openDocumentsSearch(_ query: String) {
        selectedTagFilter = nil
        documentStatusFilter = "all"
        documentSearchQuery = query
        selectedTab = .documents
    }

    func openUntaggedDocuments() {
        selectedTagFilter = "__untagged__"
        documentStatusFilter = "all"
        documentSearchQuery = ""
        selectedTab = .documents
    }

    func addTag(_ rawTag: String, to record: IndexedFileRecord) {
        addTag(rawTag, to: [record])
    }

    func addTag(_ rawTag: String, to records: [IndexedFileRecord]) {
        guard let clean = AppleIntelligenceService.sanitizeTagName(rawTag), !records.isEmpty else { return }
        // Ensure tag exists in approved vocabulary so Smart Folders stay in sync
        db.upsertTag(name: clean, parent: nil, isSuggested: false)
        db.approveTag(clean)

        var updated = 0
        for rec in records {
            let norm = AppleIntelligenceService.normalizeTagKey(clean)
            if rec.tags.contains(where: { AppleIntelligenceService.normalizeTagKey($0) == norm }) {
                continue
            }
            let nextTags = rec.tags + [clean]
            let url = URL(fileURLWithPath: rec.filepath)
            if FileManager.default.fileExists(atPath: url.path) {
                _ = engine.setFinderTags(nextTags, to: url)
            }
            db.updateFileTags(filepath: rec.filepath, tags: nextTags, status: "processed")
            if let folder = bookmarks.authorizedFolderURL, FileManager.default.fileExists(atPath: url.path) {
                _ = engine.moveToTaggedFilesIfNeeded(url, rootURL: folder, updateDB: true)
            }
            updated += 1
        }
        if let folder = bookmarks.authorizedFolderURL, organizationMode != .staticOnly {
            _ = engine.syncSmartFolders(in: folder)
        }
        statusBanner = "Added '\(clean)' to \(updated) document(s)."
        refreshAll()
    }

    func removeTag(_ tag: String, from record: IndexedFileRecord) {
        let nextTags = record.tags.filter { $0.caseInsensitiveCompare(tag) != .orderedSame }
        let url = URL(fileURLWithPath: record.filepath)
        if FileManager.default.fileExists(atPath: url.path) {
            _ = engine.setFinderTags(nextTags, to: url)
        }
        let nextStatus = nextTags.isEmpty ? "untaggable" : "processed"
        db.updateFileTags(filepath: record.filepath, tags: nextTags, status: nextStatus)
        if nextTags.isEmpty, let folder = bookmarks.authorizedFolderURL {
            _ = engine.moveToRootIfUntagged(url, rootURL: folder)
        }
        refreshAll()
    }

    func moveAllTaggedFilesToFolder() {
        guard !progress.isRunning else { return }
        guard let folder = bookmarks.authorizedFolderURL else {
            chooseFolder()
            return
        }
        progress = ScanProgress(isRunning: true, phase: "Moving tagged files to Tagged Files...", current: 0, total: 0)
        Task.detached { [weak self] in
            guard let self else { return }
            let moved = self.engine.organizeAlreadyTaggedFiles(in: folder)
            await MainActor.run {
                self.progress = ScanProgress(isRunning: false, phase: "Idle", current: 0, total: 0)
                self.statusBanner = moved > 0
                    ? "Moved \(moved) tagged file(s) into 'Tagged Files'."
                    : "All tagged files are already in 'Tagged Files'."
                self.refreshAll()
            }
        }
    }

    func retagFiles(_ records: [IndexedFileRecord]) {
        guard !progress.isRunning, !records.isEmpty else { return }
        guard let folder = bookmarks.authorizedFolderURL else {
            chooseFolder()
            return
        }
        let paths = records.map { $0.filepath }
        let started = Date()
        progress = ScanProgress(isRunning: true, phase: "Re-tagging \(paths.count) document(s)...", current: 0, total: paths.count, phaseStartedAt: started, lastUpdatedAt: started)
        Task.detached { [weak self] in
            guard let self else { return }
            var done = 0
            for path in paths {
                _ = await self.engine.retagFile(at: path, in: folder)
                done += 1
                await MainActor.run {
                    self.progress = ScanProgress(
                        isRunning: true,
                        phase: "Re-tagging \(URL(fileURLWithPath: path).lastPathComponent)",
                        current: done,
                        total: paths.count,
                        phaseStartedAt: started,
                        lastUpdatedAt: Date()
                    )
                }
            }
            await MainActor.run {
                if self.organizationMode != .staticOnly {
                    _ = self.engine.syncSmartFolders(in: folder)
                }
                self.progress = ScanProgress(isRunning: false, phase: "Idle", current: done, total: paths.count)
                self.statusBanner = "Re-tagged \(done) document(s) with updated signals and Apple Intelligence."
                self.refreshAll()
            }
        }
    }

    func suggestedTagsForRecord(_ record: IndexedFileRecord) -> [String] {
        guard let folder = bookmarks.authorizedFolderURL else { return [] }
        let relFolder = FileHygieneEngine.relativeFolderPath(for: URL(fileURLWithPath: record.filepath), rootURL: folder)
        let signals = AppleIntelligenceService.extractHeuristicSignals(
            filename: record.filename,
            relativeFolder: relFolder,
            content: record.purpose,
            vocabulary: approvedTags
        )
        let existingNorms = Set(record.tags.map { AppleIntelligenceService.normalizeTagKey($0) })
        var out: [String] = []
        var seen = Set<String>()
        for candidate in signals.matchedApproved + signals.suggested {
            let norm = AppleIntelligenceService.normalizeTagKey(candidate)
            if !existingNorms.contains(norm) && !seen.contains(norm) {
                seen.insert(norm)
                out.append(candidate)
            }
        }
        return Array(out.prefix(5))
    }

    func openFile(_ path: String) {
        let url = URL(fileURLWithPath: path)
        NSWorkspace.shared.open(url)
    }

    func relativeDisplayPath(for filepath: String) -> String {
        guard let folder = bookmarks.authorizedFolderURL else { return filepath }
        let rel = FileHygieneEngine.relativeFolderPath(for: URL(fileURLWithPath: filepath), rootURL: folder)
        return rel.isEmpty ? "Root" : rel.replacingOccurrences(of: "/", with: " ▸ ")
    }

    func restoreArchive(_ item: ArchivedItem) {
        guard let folder = bookmarks.authorizedFolderURL else { return }
        do {
            let dest = try engine.restoreArchivedItem(item, rootURL: folder)
            statusBanner = "Restored \(item.name) to \(dest.deletingLastPathComponent().lastPathComponent)."
            refreshAll()
        } catch {
            statusBanner = "Restore failed: \(error.localizedDescription)"
        }
    }

    func ignoreFile(_ record: IndexedFileRecord) {
        db.updateFileStatus(filepath: record.filepath, status: "ignored")
        refreshAll()
    }

    func trashFile(_ record: IndexedFileRecord) {
        let url = URL(fileURLWithPath: record.filepath)
        do {
            if FileManager.default.fileExists(atPath: url.path) {
                var res: NSURL?
                try FileManager.default.trashItem(at: url, resultingItemURL: &res)
                db.logCleanup(filepath: url.path, trashPath: res?.path ?? "Trash", category: "manual", reason: "Moved to Trash from FileBug", sizeBytes: 0)
            }
            db.updateFileStatus(filepath: record.filepath, status: "ignored")
            refreshAll()
        } catch {
            statusBanner = "Trash failed: \(error.localizedDescription)"
        }
    }

    func revealInFinder(_ path: String) {
        let url = URL(fileURLWithPath: path)
        NSWorkspace.shared.activateFileViewerSelecting([url])
    }

    func toggleLaunchAtLogin(_ enabled: Bool) {
        do {
            if enabled {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
            launchAtLogin = (SMAppService.mainApp.status == .enabled)
        } catch {
            statusBanner = "Login item setting failed: \(error.localizedDescription)"
            launchAtLogin = (SMAppService.mainApp.status == .enabled)
        }
    }
}
