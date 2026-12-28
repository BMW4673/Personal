import Foundation
import AppKit
import CoreImage
import CryptoKit
import Darwin

/// Core sandboxed FileBug engine: Clutter cleanup to Trash, dataless-safe deduplication,
/// directory-scoped version archiving, native Finder tagging, and Smart Folder sync.
final class FileHygieneEngine: @unchecked Sendable {
    static let shared = FileHygieneEngine()

    private let db: DatabaseService
    private let ai: AppleIntelligenceService

    static let allowedExtensions: Set<String> = [
        "docx", "xlsx", "pptx", "doc", "xls", "ppt", "rtf",
        "pages", "numbers", "key",
        "pdf", "txt", "md", "csv", "json", "yaml", "yml",
        "jpg", "jpeg", "png", "heic"
    ]
    static let packageBundleExts: Set<String> = ["pages", "numbers", "key", "rtfd"]
    static let protectedBundleExts: Set<String> = [
        "pages", "numbers", "key", "rtfd",
        "app", "xcodeproj", "xcworkspace", "bundle", "framework", "playground", "dist-info"
    ]
    static let ignoredScanDirs: Set<String> = [
        "!Smart Folders", "_Archive", ".Trash", "Review_Similar", "Downloads",
        ".git", ".svn", ".hg", "node_modules", "venv", ".venv", "__pycache__",
        ".build", "site-packages", ".ipynb_checkpoints", "install", "_internal", "anythingllm_data"
    ]
    static let protectedCleanupTrees: Set<String> = [
        "!Smart Folders", "_Archive", ".Trash",
        ".git", ".svn", ".hg", "node_modules", "venv", ".venv", "__pycache__",
        ".build", "site-packages", ".ipynb_checkpoints", "_internal", "anythingllm_data"
    ]
    static let taggedFilesDirName = "Tagged Files"
    static let protectedTopLevelDirs: Set<String> = ["Desktop", "Documents", "Downloads", "_Archive", "!Smart Folders", "Tagged Files"]
    static let zeroByteKeepNames: Set<String> = [".localized", ".gitkeep", ".keep", ".nomedia", "__init__.py", "py.typed", "REQUESTED", ".DS_Store"]
    static let zeroByteKeepExts: Set<String> = ["marker"]
    static let junkExactNames: Set<String> = ["Thumbs.db", "desktop.ini"]
    static let junkTempExts: Set<String> = ["tmp", "crdownload", "part", "download"]
    static let genericBoilerplateStems: Set<String> = ["readme", "license", "changelog", "contributing", "makefile", "index", "notes", "todo", "setup", "config", "manifest"]

    init(db: DatabaseService = .shared, ai: AppleIntelligenceService = .shared) {
        self.db = db
        self.ai = ai
    }

    // MARK: - Dataless Detection & Safe Hashing

    func isDatalessFile(_ url: URL) -> Bool {
        var st = stat()
        guard lstat(url.path, &st) == 0 else { return false }
        let mode = st.st_mode & S_IFMT
        if mode == S_IFLNK { return false }
        if mode != S_IFDIR {
            if st.st_size == 0 { return false }
            if (st.st_flags & UInt32(SF_DATALESS)) != 0 || st.st_blocks == 0 {
                return true
            }
        } else if (st.st_flags & UInt32(SF_DATALESS)) != 0 {
            return true
        }
        return false
    }

    func bundleHasDataless(_ bundleURL: URL) -> Bool {
        if isDatalessFile(bundleURL) { return true }
        guard let enumerator = FileManager.default.enumerator(
            at: bundleURL,
            includingPropertiesForKeys: [.isDirectoryKey, .fileSizeKey],
            options: [.skipsPackageDescendants]
        ) else { return true }
        for case let item as URL in enumerator {
            if isDatalessFile(item) { return true }
        }
        return false
    }

    func computeSHA256(for url: URL) -> String? {
        var st = stat()
        guard lstat(url.path, &st) == 0 else { return nil }
        if (st.st_mode & S_IFMT) == S_IFLNK { return nil }

        if (st.st_mode & S_IFMT) == S_IFDIR {
            if bundleHasDataless(url) { return nil }
            guard let enumerator = FileManager.default.enumerator(
                at: url,
                includingPropertiesForKeys: [.isRegularFileKey]
            ) else { return nil }
            var files: [URL] = []
            for case let item as URL in enumerator {
                if (try? item.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true {
                    files.append(item)
                }
            }
            files.sort { $0.path < $1.path }
            guard !files.isEmpty else { return nil }

            var hasher = SHA256()
            for file in files {
                if isDatalessFile(file) { return nil }
                let rel = file.path.replacingOccurrences(of: url.path + "/", with: "")
                hasher.update(data: Data(rel.utf8))
                guard let handle = try? FileHandle(forReadingFrom: file) else { return nil }
                defer { try? handle.close() }
                while true {
                    let chunk = handle.readData(ofLength: 65536)
                    if chunk.isEmpty { break }
                    hasher.update(data: chunk)
                }
            }
            return hasher.finalize().map { String(format: "%02x", $0) }.joined()
        }

        if isDatalessFile(url) || st.st_size == 0 { return nil }
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        var hasher = SHA256()
        while true {
            let chunk = handle.readData(ofLength: 65536)
            if chunk.isEmpty { break }
            hasher.update(data: chunk)
        }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }

    // MARK: - Canonical Lineage

    private static let versionRegex = try! NSRegularExpression(
        pattern: #"[-_ ]*(?:v\d+|\(\d+\)|\[\d+\]|copy|draft|final|revised|updated|\d{4}[-_]\d{2}[-_]\d{2})[-_ ]*$"#,
        options: [.caseInsensitive]
    )

    static func canonicalStem(for filename: String) -> String {
        let stem = (filename as NSString).deletingPathExtension
        let range = NSRange(stem.startIndex..<stem.endIndex, in: stem)
        let stripped = versionRegex.stringByReplacingMatches(in: stem, range: range, withTemplate: "")
            .trimmingCharacters(in: CharacterSet(charactersIn: "-_ "))
        return stripped.isEmpty ? stem : stripped
    }

    static func hasVersionMarker(_ filename: String) -> Bool {
        let stem = (filename as NSString).deletingPathExtension
        let range = NSRange(stem.startIndex..<stem.endIndex, in: stem)
        return versionRegex.firstMatch(in: stem, range: range) != nil
    }

    // MARK: - Clutter Cleanup (Reversible Trash)

    func cleanClutter(in rootURL: URL, dryRun: Bool, includeDownloads: Bool = true) -> CleanupReport {
        let fm = FileManager.default
        let now = Date()
        var findings: [ClutterItem] = []
        var errors: [String] = []
        var cleanedPaths = Set<String>()

        func trashItem(_ url: URL, category: ClutterCategory, reason: String, sizeBytes: Int64) {
            var trashedPath: String? = nil
            if !dryRun {
                do {
                    var resulting: NSURL?
                    try fm.trashItem(at: url, resultingItemURL: &resulting)
                    trashedPath = resulting?.path ?? "Trash"
                    db.logCleanup(filepath: url.path, trashPath: trashedPath ?? "", category: category.rawValue, reason: reason, sizeBytes: sizeBytes)
                    db.updateFileStatus(filepath: url.path, status: "ignored")
                } catch {
                    errors.append("\(url.lastPathComponent): \(error.localizedDescription)")
                    return
                }
            }
            findings.append(ClutterItem(path: url.path, category: category, reason: reason, sizeBytes: sizeBytes, trashPath: trashedPath))
            cleanedPaths.insert(url.path)
        }

        // 1. Legacy Review_Similar folder
        let reviewSimilar = rootURL.appendingPathComponent("Review_Similar")
        var isDir: ObjCBool = false
        if fm.fileExists(atPath: reviewSimilar.path, isDirectory: &isDir), isDir.boolValue {
            let entries = (try? fm.contentsOfDirectory(atPath: reviewSimilar.path)) ?? []
            if entries.filter({ $0 != ".DS_Store" }).isEmpty {
                if !dryRun { try? fm.removeItem(at: reviewSimilar.appendingPathComponent(".DS_Store")) }
                trashItem(reviewSimilar, category: .filebugClutter, reason: "Legacy empty Review_Similar directory", sizeBytes: 0)
            }
        }

        // 2. Collect directories bottom-up safely
        var allDirs: [URL] = []
        if let dirEnum = fm.enumerator(at: rootURL, includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey], options: []) {
            for case let url as URL in dirEnum {
                let vals = try? url.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
                if vals?.isSymbolicLink == true {
                    dirEnum.skipDescendants()
                    continue
                }
                if vals?.isDirectory == true {
                    let rel = url.path.replacingOccurrences(of: rootURL.path + "/", with: "")
                    let parts = rel.split(separator: "/").map(String.init)
                    if (!includeDownloads && parts.first == "Downloads") || hasProtectedAncestor(parts) {
                        dirEnum.skipDescendants()
                        continue
                    }
                    allDirs.append(url)
                }
            }
        }
        allDirs.sort { $0.path.count > $1.path.count } // deepest first

        // Inspect root + subdirs for files, then subdirs for emptiness
        let dirsToInspectFiles = allDirs + [rootURL]
        for dirURL in dirsToInspectFiles {
            if cleanedPaths.contains(dirURL.path) { continue }
            guard let children = try? fm.contentsOfDirectory(at: dirURL, includingPropertiesForKeys: nil) else { continue }
            for child in children {
                var st = stat()
                guard lstat(child.path, &st) == 0 else { continue }
                let mode = st.st_mode & S_IFMT
                if mode == S_IFDIR || mode == S_IFLNK { continue }

                let fname = child.lastPathComponent
                let ext = child.pathExtension.lowercased()
                let mtime = Date(timeIntervalSince1970: TimeInterval(st.st_mtimespec.tv_sec))
                let ageSec = now.timeIntervalSince(mtime)

                if st.st_size == 0 {
                    if Self.zeroByteKeepNames.contains(fname) || Self.zeroByteKeepExts.contains(ext) { continue }
                    trashItem(child, category: .zeroByte, reason: "0 KB empty file", sizeBytes: 0)
                    continue
                }

                if isDatalessFile(child) { continue }

                if Self.junkExactNames.contains(fname) || fname.hasPrefix("._") {
                    trashItem(child, category: .junkFile, reason: "OS metadata junk (\(fname))", sizeBytes: st.st_size)
                    continue
                }
                if fname.hasPrefix("~$") && ageSec >= 86400 {
                    trashItem(child, category: .junkFile, reason: "Orphaned Office temp lock", sizeBytes: st.st_size)
                    continue
                }
                if Self.junkTempExts.contains(ext) && ageSec >= 7 * 86400 {
                    trashItem(child, category: .junkFile, reason: "Stale temp/partial file (.\(ext))", sizeBytes: st.st_size)
                    continue
                }
            }
        }

        for dirURL in allDirs {
            if cleanedPaths.contains(dirURL.path) { continue }
            let rel = dirURL.path.replacingOccurrences(of: rootURL.path + "/", with: "")
            let parts = rel.split(separator: "/").map(String.init)
            if parts.count == 1 && Self.protectedTopLevelDirs.contains(parts[0]) { continue }
            if Self.protectedBundleExts.contains(dirURL.pathExtension.lowercased()) { continue }

            guard let entries = try? fm.contentsOfDirectory(atPath: dirURL.path) else { continue }
            let remaining = entries.filter { entry in
                let full = dirURL.appendingPathComponent(entry).path
                if cleanedPaths.contains(full) { return false }
                if entry == ".DS_Store" { return false }
                return true
            }
            if remaining.isEmpty {
                if !dryRun { try? fm.removeItem(at: dirURL.appendingPathComponent(".DS_Store")) }
                trashItem(dirURL, category: .emptyDir, reason: "Empty folder", sizeBytes: 0)
            }
        }

        return CleanupReport(dryRun: dryRun, targetPath: rootURL.path, items: findings, errors: errors)
    }

    private func hasProtectedAncestor(_ parts: [String]) -> Bool {
        for part in parts {
            if Self.protectedCleanupTrees.contains(part) { return true }
            let ext = (part as NSString).pathExtension.lowercased()
            if Self.protectedBundleExts.contains(ext) { return true }
        }
        return false
    }

    // MARK: - Native Finder Tagging & Smart Folders

    @discardableResult
    func applyFinderTags(_ tags: [String], to url: URL) -> Bool {
        let clean = tags.compactMap { AppleIntelligenceService.sanitizeTagName($0) }
        guard !clean.isEmpty else { return false }
        let nsURL = url as NSURL
        do {
            try nsURL.setResourceValue(clean, forKey: .tagNamesKey)
            return true
        } catch {
            return false
        }
    }

    @discardableResult
    func setFinderTags(_ tags: [String], to url: URL) -> Bool {
        let clean = tags.compactMap { AppleIntelligenceService.sanitizeTagName($0) }
        let nsURL = url as NSURL
        do {
            try nsURL.setResourceValue(clean, forKey: .tagNamesKey)
            return true
        } catch {
            return false
        }
    }

    static func relativeFolderPath(for fileURL: URL, rootURL: URL) -> String {
        let rootStd = rootURL.standardizedFileURL.path
        let parentStd = fileURL.deletingLastPathComponent().standardizedFileURL.path
        if parentStd == rootStd { return "" }
        let prefix = rootStd.hasSuffix("/") ? rootStd : rootStd + "/"
        if parentStd.hasPrefix(prefix) {
            return String(parentStd.dropFirst(prefix.count))
        }
        return fileURL.deletingLastPathComponent().lastPathComponent
    }

    static func taggedFilesURL(in rootURL: URL) -> URL {
        rootURL.appendingPathComponent(taggedFilesDirName, isDirectory: true)
    }

    func isInsideProtectedTopLevelDir(_ url: URL, rootURL: URL) -> Bool {
        let rel = Self.relativeFolderPath(for: url, rootURL: rootURL)
        guard let top = rel.split(separator: "/").first.map(String.init), !top.isEmpty else {
            return false
        }
        return Self.protectedTopLevelDirs.contains(top) || Self.protectedCleanupTrees.contains(top)
    }

    func isInsideTaggedFiles(_ url: URL, rootURL: URL) -> Bool {
        let tfPath = Self.taggedFilesURL(in: rootURL).standardizedFileURL.path
        let urlPath = url.standardizedFileURL.path
        return urlPath.hasPrefix(tfPath + "/")
    }

    /// Moves a tagged file into `<rootURL>/Tagged Files/` (preserving Finder tags and avoiding overwrites).
    /// Returns the final URL on disk, or the original URL if ineligible or already inside `Tagged Files`.
    @discardableResult
    func moveToTaggedFilesIfNeeded(_ url: URL, rootURL: URL, updateDB: Bool = true) -> URL {
        let fm = FileManager.default
        guard fm.fileExists(atPath: url.path) else { return url }
        if isInsideTaggedFiles(url, rootURL: rootURL) { return url }
        if isInsideProtectedTopLevelDir(url, rootURL: rootURL) { return url }

        let targetDir = Self.taggedFilesURL(in: rootURL)
        try? fm.createDirectory(at: targetDir, withIntermediateDirectories: true)

        let baseName = url.lastPathComponent
        var destURL = targetDir.appendingPathComponent(baseName)
        if fm.fileExists(atPath: destURL.path) {
            let parentName = url.deletingLastPathComponent().lastPathComponent
            let stem = url.deletingPathExtension().lastPathComponent
            let ext = url.pathExtension
            let hasParentHint = !parentName.isEmpty && parentName != rootURL.lastPathComponent
            var candidateName: String
            if hasParentHint {
                candidateName = ext.isEmpty ? "\(stem) (\(parentName))" : "\(stem) (\(parentName)).\(ext)"
            } else {
                candidateName = ext.isEmpty ? "\(stem) (2)" : "\(stem) (2).\(ext)"
            }
            destURL = targetDir.appendingPathComponent(candidateName)
            var counter = 2
            while fm.fileExists(atPath: destURL.path) {
                candidateName = hasParentHint
                    ? (ext.isEmpty ? "\(stem) (\(parentName) \(counter))" : "\(stem) (\(parentName) \(counter)).\(ext)")
                    : (ext.isEmpty ? "\(stem) (\(counter))" : "\(stem) (\(counter)).\(ext)")
                destURL = targetDir.appendingPathComponent(candidateName)
                counter += 1
            }
        }

        let existingTags = currentFinderTags(at: url)
        do {
            try fm.moveItem(at: url, to: destURL)
            if !existingTags.isEmpty {
                _ = setFinderTags(existingTags, to: destURL)
            }
            if updateDB {
                db.updateFilePath(from: url.path, to: destURL.path)
            }
            return destURL
        } catch {
            return url
        }
    }

    /// Moves all already-tagged (`status == "processed"`) eligible files into `<rootURL>/Tagged Files/`.
    func organizeAlreadyTaggedFiles(in rootURL: URL) -> Int {
        let allFiles = db.fetchAllFiles()
        var moved = 0
        for rec in allFiles where rec.status == "processed" && !rec.tags.isEmpty && rec.archivePath == nil {
            let src = URL(fileURLWithPath: rec.filepath)
            guard FileManager.default.fileExists(atPath: src.path) else { continue }
            guard !isInsideTaggedFiles(src, rootURL: rootURL) && !isInsideProtectedTopLevelDir(src, rootURL: rootURL) else { continue }
            let dest = moveToTaggedFilesIfNeeded(src, rootURL: rootURL, updateDB: true)
            if dest.path != src.path {
                moved += 1
            }
        }
        return moved
    }

    func moveToRootIfUntagged(_ url: URL, rootURL: URL) -> URL {
        let fm = FileManager.default
        guard isInsideTaggedFiles(url, rootURL: rootURL), fm.fileExists(atPath: url.path) else { return url }
        var destURL = rootURL.appendingPathComponent(url.lastPathComponent)
        if fm.fileExists(atPath: destURL.path) {
            let stem = url.deletingPathExtension().lastPathComponent
            let ext = url.pathExtension
            var counter = 2
            repeat {
                let candidate = ext.isEmpty ? "\(stem) (\(counter))" : "\(stem) (\(counter)).\(ext)"
                destURL = rootURL.appendingPathComponent(candidate)
                counter += 1
            } while fm.fileExists(atPath: destURL.path)
        }
        do {
            try fm.moveItem(at: url, to: destURL)
            db.updateFilePath(from: url.path, to: destURL.path)
            return destURL
        } catch {
            return url
        }
    }

    func retagFile(at filepath: String, in rootURL: URL, replaceExisting: Bool = true) async -> IndexedFileRecord? {
        let url = URL(fileURLWithPath: filepath)
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        var st = stat()
        lstat(url.path, &st)
        let dl = (st.st_mode & S_IFMT) == S_IFDIR ? bundleHasDataless(url) : isDatalessFile(url)
        let vocab = db.fetchAllTags(suggested: false)
        let text = ai.extractText(for: url, isDataless: dl)
        let relFolder = Self.relativeFolderPath(for: url, rootURL: rootURL)
        let result = await ai.classify(
            filename: url.lastPathComponent,
            parentFolder: relFolder,
            content: text,
            vocabulary: vocab
        )
        let isAIGen = result.tags.contains { AppleIntelligenceService.normalizeTagKey($0) == "aigenerated" }
            || AppleIntelligenceService.isLikelyAIGenerated(filename: url.lastPathComponent, text: text)
        let styleStats = isAIGen ? nil : AppleIntelligenceService.analyzeWritingStyle(text: text)
        var mergedTags = result.tags
        if !replaceExisting {
            let existingDiskTags = currentFinderTags(at: url)
            var seen = Set(mergedTags.map { AppleIntelligenceService.normalizeTagKey($0) })
            let approvedDiskTags = AppleIntelligenceService.reconcileTags(existingDiskTags, vocabulary: vocab, maxTags: 6)
            for tag in approvedDiskTags {
                let key = AppleIntelligenceService.normalizeTagKey(tag)
                if !seen.contains(key) {
                    seen.insert(key)
                    mergedTags.append(tag)
                }
            }
        }
        if mergedTags.isEmpty, let firstSug = result.suggestedTags.first {
            mergedTags = [firstSug]
        }
        for sug in result.suggestedTags {
            db.upsertTag(name: sug, parent: "Uncategorized", isSuggested: true)
        }
        let status: String
        var finalPath = filepath
        if !mergedTags.isEmpty {
            _ = setFinderTags(mergedTags, to: url)
            status = "processed"
            db.updateFileClassification(filepath: filepath, purpose: result.purpose, tags: mergedTags, status: status)
            db.updateFileStyleStats(filepath: filepath, stats: styleStats)
            finalPath = moveToTaggedFilesIfNeeded(url, rootURL: rootURL, updateDB: true).path
        } else {
            _ = setFinderTags([], to: url)
            status = "untaggable"
            db.updateFileClassification(filepath: filepath, purpose: result.purpose, tags: mergedTags, status: status)
            db.updateFileStyleStats(filepath: filepath, stats: styleStats)
            finalPath = moveToRootIfUntagged(url, rootURL: rootURL).path
        }
        return db.fetchAllFiles().first(where: { $0.filepath == finalPath })
    }

    func applyTagToMatchingRecords(tag: String, in rootURL: URL) -> Int {
        guard let cleanTag = AppleIntelligenceService.sanitizeTagName(tag) else { return 0 }
        let allFiles = db.fetchAllFiles()
        var updatedCount = 0
        for rec in allFiles where rec.status != "ignored" && rec.archivePath == nil {
            let alreadyHas = rec.tags.contains {
                AppleIntelligenceService.normalizeTagKey($0) == AppleIntelligenceService.normalizeTagKey(cleanTag)
            }
            if alreadyHas { continue }
            guard AppleIntelligenceService.doesRecordMatchTag(
                tag: cleanTag,
                filepath: rec.filepath,
                filename: rec.filename,
                purpose: rec.purpose
            ) else { continue }
            var nextTags = rec.tags
            nextTags.append(cleanTag)
            let url = URL(fileURLWithPath: rec.filepath)
            if FileManager.default.fileExists(atPath: url.path) {
                _ = setFinderTags(nextTags, to: url)
            }
            db.updateFileTags(filepath: rec.filepath, tags: nextTags, status: "processed")
            if FileManager.default.fileExists(atPath: url.path) {
                _ = moveToTaggedFilesIfNeeded(url, rootURL: rootURL, updateDB: true)
            }
            updatedCount += 1
        }
        return updatedCount
    }

    func currentFinderTags(at url: URL) -> [String] {
        (try? (url as NSURL).resourceValues(forKeys: [.tagNamesKey])[.tagNamesKey] as? [String]) ?? []
    }

    private static func blueSmartFolderIcon(forSavedSearch sampleURL: URL) -> NSImage? {
        let baseIcon = NSWorkspace.shared.icon(forFile: sampleURL.path)
        let targetSize = NSSize(width: 512, height: 512)
        guard let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil,
            pixelsWide: 512,
            pixelsHigh: 512,
            bitsPerSample: 8,
            samplesPerPixel: 4,
            hasAlpha: true,
            isPlanar: false,
            colorSpaceName: .deviceRGB,
            bytesPerRow: 0,
            bitsPerPixel: 0
        ) else { return nil }

        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        baseIcon.draw(in: NSRect(origin: .zero, size: targetSize))
        NSGraphicsContext.restoreGraphicsState()

        guard let ciInput = CIImage(bitmapImageRep: rep),
              let hue = CIFilter(name: "CIHueAdjust"),
              let controls = CIFilter(name: "CIColorControls") else { return nil }

        // Shift default macOS Smart Folder purple (~280°) to FileBug blue (~205°)
        hue.setValue(ciInput, forKey: kCIInputImageKey)
        hue.setValue(-58.0 * Double.pi / 180.0, forKey: kCIInputAngleKey)

        controls.setValue(hue.outputImage, forKey: kCIInputImageKey)
        controls.setValue(1.08, forKey: kCIInputSaturationKey)
        controls.setValue(0.14, forKey: kCIInputBrightnessKey)

        let ciContext = CIContext()
        guard let outCI = controls.outputImage,
              let cgOut = ciContext.createCGImage(outCI, from: ciInput.extent) else { return nil }
        return NSImage(cgImage: cgOut, size: targetSize)
    }

    func syncSmartFolders(in rootURL: URL) -> Int {
        let fm = FileManager.default
        let tags = db.fetchAllTags(suggested: false).compactMap { AppleIntelligenceService.sanitizeTagName($0) }
        var expected = Set<String>()
        var count = 0
        var cachedIcon: NSImage?

        for tag in tags {
            let fname = "\(tag).savedSearch"
            expected.insert(fname)
            var dest = rootURL.appendingPathComponent(fname)
            let query = "(kMDItemUserTags = \"\(tag)\"cd)"
            let plist: [String: Any] = [
                "CompatibleVersion": 1,
                "RawQuery": query,
                "RawQueryDict": [
                    "FinderFilesOnly": false,
                    "RawQuery": query,
                    "SearchScopes": [[rootURL.path]],
                    "UserFilesOnly": true
                ],
                "SearchCriteria": [
                    "FXCriteriaSlices": [[
                        "criteria": ["kMDItemUserTags", 103, 104],
                        "displayValues": ["Tags", "is", tag],
                        "rowType": 0,
                        "subrows": []
                    ]],
                    "FXScopeArrayOfPaths": [rootURL.path]
                ]
            ]
            if let data = try? PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0) {
                let existing = try? Data(contentsOf: dest)
                let wroteNew = (existing != data)
                if wroteNew {
                    try? data.write(to: dest, options: .atomic)
                }
                var rv = URLResourceValues()
                rv.hasHiddenExtension = true
                try? dest.setResourceValues(rv)

                let hasCustomIcon = getxattr(dest.path, "com.apple.ResourceFork", nil, 0, 0, 0) > 0
                if wroteNew || !hasCustomIcon {
                    if cachedIcon == nil {
                        cachedIcon = Self.blueSmartFolderIcon(forSavedSearch: dest)
                    }
                    if let blueIcon = cachedIcon {
                        NSWorkspace.shared.setIcon(blueIcon, forFile: dest.path, options: [])
                    }
                }
                count += 1
            }
        }

        if let entries = try? fm.contentsOfDirectory(at: rootURL, includingPropertiesForKeys: nil) {
            for entry in entries where entry.pathExtension == "savedSearch" {
                if !expected.contains(entry.lastPathComponent) {
                    var res: NSURL?
                    try? fm.trashItem(at: entry, resultingItemURL: &res)
                }
            }
        }

        // Remove legacy "!Smart Folders" subfolder if migrating from subfolder layout
        let legacySmartDir = rootURL.appendingPathComponent("!Smart Folders", isDirectory: true)
        if fm.fileExists(atPath: legacySmartDir.path) {
            var res: NSURL?
            try? fm.trashItem(at: legacySmartDir, resultingItemURL: &res)
        }
        return count
    }

    func removeSmartFolders(in rootURL: URL) {
        let fm = FileManager.default
        if let entries = try? fm.contentsOfDirectory(at: rootURL, includingPropertiesForKeys: nil) {
            for entry in entries where entry.pathExtension == "savedSearch" {
                var res: NSURL?
                try? fm.trashItem(at: entry, resultingItemURL: &res)
            }
        }
        let legacySmartDir = rootURL.appendingPathComponent("!Smart Folders", isDirectory: true)
        if fm.fileExists(atPath: legacySmartDir.path) {
            var res: NSURL?
            try? fm.trashItem(at: legacySmartDir, resultingItemURL: &res)
        }
    }

    // MARK: - Static Folder Structure Backup, Flatten (Smart Only) & Restore

    static func structureBackupURL(scopeID: String) -> URL {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
        let dir = appSupport.appendingPathComponent("FileBug/accounts/\(scopeID)", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("structure_backup.json")
    }

    func loadStructureBackup(scopeID: String, customURL: URL? = nil) -> FolderStructureSnapshot? {
        let url = customURL ?? Self.structureBackupURL(scopeID: scopeID)
        guard let data = try? Data(contentsOf: url) else { return nil }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return try? decoder.decode(FolderStructureSnapshot.self, from: data)
    }

    func saveStructureBackup(_ snapshot: FolderStructureSnapshot, scopeID: String, customURL: URL? = nil) throws {
        let url = customURL ?? Self.structureBackupURL(scopeID: scopeID)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        encoder.dateEncodingStrategy = .iso8601
        let data = try encoder.encode(snapshot)
        try data.write(to: url, options: .atomic)
    }

    func snapshotFolderStructure(in rootURL: URL) -> FolderStructureSnapshot {
        let fm = FileManager.default
        let rootStd = rootURL.standardizedFileURL.path
        var directories: [String] = []
        var files: [StructureBackupFileEntry] = []

        if let enumerator = fm.enumerator(
            at: rootURL,
            includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey],
            options: [.skipsHiddenFiles]
        ) {
            for case let url as URL in enumerator {
                let vals = try? url.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
                if vals?.isSymbolicLink == true {
                    enumerator.skipDescendants()
                    continue
                }
                let relPath = url.standardizedFileURL.path.replacingOccurrences(of: rootStd + "/", with: "")
                let parts = relPath.split(separator: "/").map(String.init)
                guard let top = parts.first else { continue }
                if Self.protectedTopLevelDirs.contains(top) || Self.protectedCleanupTrees.contains(top) {
                    enumerator.skipDescendants()
                    continue
                }
                if hasProtectedAncestor(Array(parts.dropLast())) {
                    enumerator.skipDescendants()
                    continue
                }

                let ext = url.pathExtension.lowercased()
                if vals?.isDirectory == true {
                    if Self.packageBundleExts.contains(ext) {
                        if parts.count > 1 {
                            files.append(StructureBackupFileEntry(originalRelativePath: relPath, currentRootRelativeName: url.lastPathComponent))
                        }
                        enumerator.skipDescendants()
                    } else if Self.protectedBundleExts.contains(ext) {
                        enumerator.skipDescendants()
                    } else {
                        directories.append(relPath)
                    }
                    continue
                }

                if parts.count > 1 {
                    files.append(StructureBackupFileEntry(originalRelativePath: relPath, currentRootRelativeName: url.lastPathComponent))
                }
            }
        }

        return FolderStructureSnapshot(
            createdAt: Date(),
            rootPath: rootURL.path,
            directories: directories.sorted(),
            files: files.sorted { $0.originalRelativePath < $1.originalRelativePath }
        )
    }

    func hasStaticContentToFlatten(in rootURL: URL) -> Bool {
        let snapshot = snapshotFolderStructure(in: rootURL)
        if !snapshot.files.isEmpty { return true }
        let fm = FileManager.default
        for relDir in snapshot.directories {
            let dirURL = rootURL.appendingPathComponent(relDir)
            let entries = (try? fm.contentsOfDirectory(atPath: dirURL.path)) ?? []
            if entries.filter({ $0 != ".DS_Store" }).isEmpty {
                return true
            }
        }
        return false
    }

    func flattenStaticFolders(
        in rootURL: URL,
        scopeID: String,
        createBackup: Bool,
        customBackupURL: URL? = nil
    ) -> (movedFiles: Int, removedFolders: Int, backupSaved: Bool) {
        let fm = FileManager.default
        var snapshot = snapshotFolderStructure(in: rootURL)
        var movedCount = 0

        for idx in snapshot.files.indices {
            let relPath = snapshot.files[idx].originalRelativePath
            let srcURL = rootURL.appendingPathComponent(relPath)
            guard fm.fileExists(atPath: srcURL.path) else { continue }

            let baseName = srcURL.lastPathComponent
            var destURL = rootURL.appendingPathComponent(baseName)
            if fm.fileExists(atPath: destURL.path) {
                let parentName = srcURL.deletingLastPathComponent().lastPathComponent
                let stem = srcURL.deletingPathExtension().lastPathComponent
                let ext = srcURL.pathExtension
                var candidateName = ext.isEmpty ? "\(stem) (\(parentName))" : "\(stem) (\(parentName)).\(ext)"
                destURL = rootURL.appendingPathComponent(candidateName)
                var counter = 2
                while fm.fileExists(atPath: destURL.path) {
                    candidateName = ext.isEmpty ? "\(stem) (\(parentName) \(counter))" : "\(stem) (\(parentName) \(counter)).\(ext)"
                    destURL = rootURL.appendingPathComponent(candidateName)
                    counter += 1
                }
            }

            if (try? fm.moveItem(at: srcURL, to: destURL)) != nil {
                snapshot.files[idx].currentRootRelativeName = destURL.lastPathComponent
                db.updateFilePath(from: srcURL.path, to: destURL.path)
                movedCount += 1
            }
        }

        var backupSaved = false
        if createBackup {
            if (try? saveStructureBackup(snapshot, scopeID: scopeID, customURL: customBackupURL)) != nil {
                backupSaved = true
            }
        }

        var removedFolders = 0
        let sortedDirs = snapshot.directories.sorted { $0.count > $1.count }
        for relDir in sortedDirs {
            let dirURL = rootURL.appendingPathComponent(relDir)
            guard fm.fileExists(atPath: dirURL.path) else { continue }
            let entries = (try? fm.contentsOfDirectory(atPath: dirURL.path)) ?? []
            if entries.filter({ $0 != ".DS_Store" }).isEmpty {
                try? fm.removeItem(at: dirURL.appendingPathComponent(".DS_Store"))
                var res: NSURL?
                if (try? fm.trashItem(at: dirURL, resultingItemURL: &res)) != nil {
                    removedFolders += 1
                }
            }
        }

        return (movedCount, removedFolders, backupSaved)
    }

    func restoreStaticFolders(in rootURL: URL, snapshot: FolderStructureSnapshot) -> (createdFolders: Int, restoredFiles: Int) {
        let fm = FileManager.default
        var createdFolders = 0
        for relDir in snapshot.directories {
            let dirURL = rootURL.appendingPathComponent(relDir, isDirectory: true)
            if !fm.fileExists(atPath: dirURL.path) {
                if (try? fm.createDirectory(at: dirURL, withIntermediateDirectories: true)) != nil {
                    createdFolders += 1
                }
            }
        }

        var restoredFiles = 0
        for entry in snapshot.files {
            let srcURL = rootURL.appendingPathComponent(entry.currentRootRelativeName)
            let destURL = rootURL.appendingPathComponent(entry.originalRelativePath)
            guard fm.fileExists(atPath: srcURL.path), !fm.fileExists(atPath: destURL.path) else { continue }
            try? fm.createDirectory(at: destURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            if (try? fm.moveItem(at: srcURL, to: destURL)) != nil {
                db.updateFilePath(from: srcURL.path, to: destURL.path)
                restoredFiles += 1
            }
        }
        return (createdFolders, restoredFiles)
    }

    // MARK: - Archive Listing & Restore

    func listArchivedItems(in rootURL: URL) -> [ArchivedItem] {
        let fm = FileManager.default
        let archiveRoot = rootURL.appendingPathComponent("_Archive", isDirectory: true)
        let meta = db.fetchArchiveMetadataMap()
        var items: [ArchivedItem] = []

        for subdir in ["Duplicates", "Versions"] {
            let dir = archiveRoot.appendingPathComponent(subdir, isDirectory: true)
            guard let children = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else { continue }
            for url in children.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
                if url.lastPathComponent.hasPrefix(".") { continue }
                let info = meta[url.path]
                items.append(ArchivedItem(
                    name: url.lastPathComponent,
                    archivePath: url.path,
                    subdir: subdir,
                    originalPath: info?.originalPath ?? "",
                    reason: info?.reason ?? ""
                ))
            }
        }
        return items
    }

    func restoreArchivedItem(_ item: ArchivedItem, rootURL: URL) throws -> URL {
        let fm = FileManager.default
        let src = URL(fileURLWithPath: item.archivePath)
        var dest = item.originalPath.isEmpty
            ? rootURL.appendingPathComponent(item.name)
            : URL(fileURLWithPath: item.originalPath)

        // Ensure restored path stays inside rootURL
        if !dest.standardizedFileURL.path.hasPrefix(rootURL.standardizedFileURL.path) {
            dest = rootURL.appendingPathComponent(item.name)
        }
        try fm.createDirectory(at: dest.deletingLastPathComponent(), withIntermediateDirectories: true)
        if fm.fileExists(atPath: dest.path) {
            let stem = dest.deletingPathExtension().lastPathComponent
            let ext = dest.pathExtension
            let stamp = Int(Date().timeIntervalSince1970)
            let name = ext.isEmpty ? "\(stem)_restored_\(stamp)" : "\(stem)_restored_\(stamp).\(ext)"
            dest = dest.deletingLastPathComponent().appendingPathComponent(name)
        }
        try fm.moveItem(at: src, to: dest)
        db.markRestored(archivePath: item.archivePath, newFilepath: dest.path)
        return dest
    }

    // MARK: - Full Clean & Scan Pipeline

    private func collectEligibleFiles(in rootURL: URL) -> [URL] {
        let fm = FileManager.default
        var eligible: [URL] = []
        if let enumerator = fm.enumerator(
            at: rootURL,
            includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey],
            options: [.skipsHiddenFiles]
        ) {
            for case let url as URL in enumerator {
                let vals = try? url.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
                if vals?.isSymbolicLink == true {
                    enumerator.skipDescendants()
                    continue
                }
                let name = url.lastPathComponent
                let ext = url.pathExtension.lowercased()
                if vals?.isDirectory == true {
                    if Self.ignoredScanDirs.contains(name) {
                        enumerator.skipDescendants()
                        continue
                    }
                    if Self.packageBundleExts.contains(ext) {
                        eligible.append(url)
                        enumerator.skipDescendants()
                    } else if Self.protectedBundleExts.contains(ext) {
                        enumerator.skipDescendants()
                    }
                    continue
                }
                if Self.allowedExtensions.contains(ext) && ext != "icloud" {
                    eligible.append(url)
                }
            }
        }
        return eligible
    }

    func scanAndOrganize(
        in rootURL: URL,
        dryRun: Bool = false,
        cleanFirst: Bool = true,
        force: Bool = false,
        organizationMode: FolderOrganizationMode = .hybrid,
        onProgress: @escaping @Sendable (ScanProgress) -> Void
    ) async -> (cleanup: CleanupReport?, processed: Int, archived: Int, smartFolders: Int) {
        let fm = FileManager.default
        var cleanupReport: CleanupReport? = nil

        if cleanFirst {
            onProgress(ScanProgress(isRunning: true, phase: "Cleaning iCloud clutter...", current: 0, total: 0))
            cleanupReport = cleanClutter(in: rootURL, dryRun: dryRun, includeDownloads: true)
        }

        onProgress(ScanProgress(isRunning: true, phase: "Scanning documents...", current: 0, total: 0))
        let eligible = collectEligibleFiles(in: rootURL)

        struct Candidate {
            let url: URL
            let filename: String
            let parentDir: String
            let canonicalStem: String
            let canonicalKey: String
            let mtime: TimeInterval
            let ageDays: Int
            let hash: String?
            let isDataless: Bool
        }

        var candidates: [Candidate] = []
        var byHash: [String: [Candidate]] = [:]
        var byLineage: [String: [Candidate]] = [:]

        for url in eligible {
            var st = stat()
            lstat(url.path, &st)
            let mtime = TimeInterval(st.st_mtimespec.tv_sec)
            let ageDays = max(0, Int(Date().timeIntervalSince1970 - mtime) / 86400)
            let fname = url.lastPathComponent
            let ext = url.pathExtension.lowercased()
            let stem = Self.canonicalStem(for: fname)
            let parent = url.deletingLastPathComponent().path
            let cKey = "\(parent)::\(stem.lowercased()).\(ext)"
            let dl = (st.st_mode & S_IFMT) == S_IFDIR ? bundleHasDataless(url) : isDatalessFile(url)
            let hash = dl ? nil : computeSHA256(for: url)

            let rec = Candidate(
                url: url, filename: fname, parentDir: parent, canonicalStem: stem,
                canonicalKey: cKey, mtime: mtime, ageDays: ageDays, hash: hash, isDataless: dl
            )
            candidates.append(rec)
            if let hash { byHash[hash, default: []].append(rec) }
            if !Self.genericBoilerplateStems.contains(stem.lowercased()) {
                byLineage[cKey, default: []].append(rec)
            }
        }

        var archivedPaths = Set<String>()
        func archive(_ rec: Candidate, subdir: String, reason: String) {
            archivedPaths.insert(rec.url.path)
            guard !dryRun else { return }
            let targetDir = rootURL.appendingPathComponent("_Archive/\(subdir)", isDirectory: true)
            try? fm.createDirectory(at: targetDir, withIntermediateDirectories: true)
            var dest = targetDir.appendingPathComponent(rec.filename)
            if fm.fileExists(atPath: dest.path) {
                let stem = dest.deletingPathExtension().lastPathComponent
                let ext = dest.pathExtension
                let stamp = Int(Date().timeIntervalSince1970)
                dest = targetDir.appendingPathComponent(ext.isEmpty ? "\(stem)_\(stamp)" : "\(stem)_\(stamp).\(ext)")
            }
            if (try? fm.moveItem(at: rec.url, to: dest)) != nil {
                let status = subdir == "Duplicates" ? "archived_duplicate" : "archived_version"
                db.upsertFile(
                    filepath: rec.url.path, fileHash: rec.hash, status: status, purpose: "",
                    tags: [], ageDays: rec.ageDays, canonicalName: rec.canonicalStem,
                    archivePath: dest.path, archiveReason: reason
                )
            }
        }

        // Exact materialized duplicates
        for (_, group) in byHash where group.count > 1 {
            let sorted = group.sorted { $0.mtime > $1.mtime }
            let newest = sorted[0]
            for dupe in sorted.dropFirst() where !archivedPaths.contains(dupe.url.path) {
                archive(dupe, subdir: "Duplicates", reason: "Exact duplicate of \(newest.filename)")
            }
        }

        // Directory-scoped iterative versions
        for (_, group) in byLineage {
            let active = group.filter { !archivedPaths.contains($0.url.path) }
            let distinctNames = Set(active.map { $0.filename })
            let anyVersioned = active.contains { Self.hasVersionMarker($0.filename) }
            if active.count > 1 && distinctNames.count > 1 && anyVersioned {
                let sorted = active.sorted { $0.mtime > $1.mtime }
                let newest = sorted[0]
                for older in sorted.dropFirst() where !archivedPaths.contains(older.url.path) {
                    archive(older, subdir: "Versions", reason: "Older iterative version of \(newest.filename)")
                }
            }
        }

        // Filter candidates needing Apple Intelligence classification
        let toClassify = candidates.filter { rec in
            if archivedPaths.contains(rec.url.path) { return false }
            if force { return true }
            let existing = db.fetchFileStatus(filepath: rec.url.path)
            let diskTags = currentFinderTags(at: rec.url)
            if existing?.status == "processed" && !diskTags.isEmpty { return false }
            return true
        }

        let vocab = db.fetchAllTags(suggested: false)
        let taggingStartedAt = Date()
        var processed = 0
        for rec in toClassify {
            onProgress(ScanProgress(
                isRunning: true,
                phase: "Tagging \(rec.filename)",
                current: processed,
                total: toClassify.count,
                phaseStartedAt: taggingStartedAt,
                lastUpdatedAt: Date()
            ))
            let text = ai.extractText(for: rec.url, isDataless: rec.isDataless)
            let relFolder = Self.relativeFolderPath(for: rec.url, rootURL: rootURL)
            let result = await ai.classify(filename: rec.filename, parentFolder: relFolder, content: text, vocabulary: vocab)
            let isAIGen = result.tags.contains { AppleIntelligenceService.normalizeTagKey($0) == "aigenerated" }
                || AppleIntelligenceService.isLikelyAIGenerated(filename: rec.filename, text: text)
            let styleStats = isAIGen ? nil : AppleIntelligenceService.analyzeWritingStyle(text: text)
            var tagsToApply = result.tags
            if tagsToApply.isEmpty, let sug = result.suggestedTags.first {
                tagsToApply = [sug]
            }

            if !dryRun {
                let status: String
                if !tagsToApply.isEmpty {
                    _ = applyFinderTags(tagsToApply, to: rec.url)
                    status = "processed"
                } else {
                    status = "untaggable"
                }
                for sug in result.suggestedTags {
                    db.upsertTag(name: sug, parent: "Uncategorized", isSuggested: true)
                }
                db.upsertFile(
                    filepath: rec.url.path, fileHash: rec.hash, status: status,
                    purpose: result.purpose, tags: tagsToApply,
                    ageDays: rec.ageDays, canonicalName: rec.canonicalStem
                )
                db.updateFileStyleStats(filepath: rec.url.path, stats: styleStats)
                if status == "processed" {
                    _ = moveToTaggedFilesIfNeeded(rec.url, rootURL: rootURL, updateDB: true)
                }
            }
            processed += 1
            onProgress(ScanProgress(
                isRunning: true,
                phase: "Tagging documents",
                current: processed,
                total: toClassify.count,
                phaseStartedAt: taggingStartedAt,
                lastUpdatedAt: Date()
            ))
        }

        // Also sweep any previously-tagged eligible files into "Tagged Files"
        if !dryRun {
            _ = organizeAlreadyTaggedFiles(in: rootURL)
        }

        var sfCount = 0
        if !dryRun {
            if organizationMode == .staticOnly {
                removeSmartFolders(in: rootURL)
            } else {
                onProgress(ScanProgress(
                    isRunning: true,
                    phase: "Syncing Smart Folders...",
                    current: processed,
                    total: toClassify.count,
                    phaseStartedAt: taggingStartedAt,
                    lastUpdatedAt: Date()
                ))
                sfCount = syncSmartFolders(in: rootURL)
            }
        }
        onProgress(ScanProgress(isRunning: false, phase: "Complete", current: processed, total: toClassify.count))
        return (cleanupReport, processed, archivedPaths.count, sfCount)
    }
}
