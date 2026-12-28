import Foundation
import Testing
@testable import FileBug

@Test func clutterCleanupRemovesZeroByteAndEmptyDirsWhilePreservingBundles() throws {
    let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: tmp) }

    let dbURL = tmp.appendingPathComponent("test.db")
    let db = DatabaseService(dbURL: dbURL)
    let engine = FileHygieneEngine(db: db)

    let root = tmp.appendingPathComponent("iCloud", isDirectory: true)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)

    // 0-byte junk file
    let zeroFile = root.appendingPathComponent("empty.txt")
    FileManager.default.createFile(atPath: zeroFile.path, contents: Data())

    // Empty folder with only .DS_Store
    let emptyDir = root.appendingPathComponent("untitled folder", isDirectory: true)
    try FileManager.default.createDirectory(at: emptyDir, withIntermediateDirectories: true)
    FileManager.default.createFile(atPath: emptyDir.appendingPathComponent(".DS_Store").path, contents: Data("ds".utf8))

    // Protected iWork bundle Data/ empty directory
    let bundle = root.appendingPathComponent("Doc.pages", isDirectory: true)
    let bundleData = bundle.appendingPathComponent("Data", isDirectory: true)
    try FileManager.default.createDirectory(at: bundleData, withIntermediateDirectories: true)
    FileManager.default.createFile(atPath: bundle.appendingPathComponent("Index.zip").path, contents: Data("zip".utf8))

    // Protected .localized marker
    let localized = root.appendingPathComponent(".localized")
    FileManager.default.createFile(atPath: localized.path, contents: Data())

    let report = engine.cleanClutter(in: root, dryRun: false)
    #expect(report.zeroByteCount == 1)
    #expect(report.emptyDirCount == 1)
    #expect(!FileManager.default.fileExists(atPath: zeroFile.path))
    #expect(!FileManager.default.fileExists(atPath: emptyDir.path))
    #expect(FileManager.default.fileExists(atPath: bundleData.path))
    #expect(FileManager.default.fileExists(atPath: localized.path))
}

@Test func hashSkipsZeroByteFiles() throws {
    let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: tmp) }

    let engine = FileHygieneEngine(db: DatabaseService(dbURL: tmp.appendingPathComponent("t.db")))
    let zero = tmp.appendingPathComponent("zero.pdf")
    FileManager.default.createFile(atPath: zero.path, contents: Data())
    #expect(engine.computeSHA256(for: zero) == nil)

    let real = tmp.appendingPathComponent("real.txt")
    FileManager.default.createFile(atPath: real.path, contents: Data("hello".utf8))
    #expect(engine.computeSHA256(for: real) != nil)
}

@Test func versionMarkerAndTagSanitization() {
    #expect(FileHygieneEngine.canonicalStem(for: "Proposal_v2.pdf") == "Proposal")
    #expect(FileHygieneEngine.hasVersionMarker("Proposal_v2.pdf") == true)
    #expect(FileHygieneEngine.hasVersionMarker("LICENSE.md") == false)
    #expect(AppleIntelligenceService.sanitizeTagName("../etc/passwd") == nil)
    #expect(AppleIntelligenceService.sanitizeTagName("null") == nil)
    #expect(AppleIntelligenceService.sanitizeTagName("Taxes") == "Taxes")
}

@Test func appleIDScopeIsDeterministicAndIsolated() {
    let scopeA = AppleAccountManager.hashScope("appleid:001234.abc.1")
    let scopeB = AppleAccountManager.hashScope("appleid:001234.abc.2")
    #expect(scopeA == AppleAccountManager.hashScope("appleid:001234.abc.1"))
    #expect(scopeA != scopeB)
    #expect(scopeA.count == 24)
}

@Test func finderDisplayPathFormatsICloudDriveLikeFinder() {
    let root = URL(fileURLWithPath: "/Users/brett/Library/Mobile Documents/com~apple~CloudDocs")
    let sub = URL(fileURLWithPath: "/Users/brett/Library/Mobile Documents/com~apple~CloudDocs/Finances/Taxes")
    #expect(BookmarkManager.finderDisplayPath(for: root) == "iCloud Drive")
    #expect(BookmarkManager.finderDisplayPath(for: sub) == "iCloud Drive ▸ Finances ▸ Taxes")
}

@Test func scheduleMathEvaluatesDailyWeeklyMonthlyAndWindows() throws {
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = TimeZone(secondsFromGMT: 0)!
    let dec17_8am = cal.date(from: DateComponents(year: 2026, month: 12, day: 17, hour: 8, minute: 0))!
    let dec17_7am = cal.date(from: DateComponents(year: 2026, month: 12, day: 17, hour: 7, minute: 0))!

    let dailyMorning = ScheduleConfig(cadence: .daily, window: .morning)
    #expect(ScheduleManager.isDue(config: dailyMorning, now: dec17_8am, lastRun: nil, calendar: cal) == true)
    #expect(ScheduleManager.isDue(config: dailyMorning, now: dec17_7am, lastRun: nil, calendar: cal) == false)
    #expect(ScheduleManager.isDue(config: dailyMorning, now: dec17_8am, lastRun: dec17_8am, calendar: cal) == false)

    let weeklyThuOvernight = ScheduleConfig(cadence: .weekly, window: .overnight, weekdays: [5]) // Thu = 5
    let nextThu = try #require(ScheduleManager.nextScheduledDate(config: weeklyThuOvernight, after: dec17_8am, calendar: cal))
    #expect(cal.component(.weekday, from: nextThu) == 5)
    #expect(cal.component(.hour, from: nextThu) == 2)

    let monthlyDay1 = ScheduleConfig(cadence: .monthly, window: .daytime, monthDay: 1)
    let nextMonthly = try #require(ScheduleManager.nextScheduledDate(config: monthlyDay1, after: dec17_8am, calendar: cal))
    #expect(cal.component(.day, from: nextMonthly) == 1)
    #expect(cal.component(.hour, from: nextMonthly) == 12)
}

@Test func progressCountdownFormatsRemainingTime() {
    let start = Date(timeIntervalSince1970: 1_000)
    let updated = Date(timeIntervalSince1970: 1_020) // 20s for 2 items = 10s/item
    let prog = ScanProgress(isRunning: true, phase: "Tagging", current: 2, total: 5, phaseStartedAt: start, lastUpdatedAt: updated)
    #expect(prog.formattedCountdown(at: updated) == "0:30")
    #expect(prog.formattedCountdown(at: updated.addingTimeInterval(4)) == "0:26")
}

@Test func staleReminderDelayComputesSevenDayWindow() {
    let now = Date(timeIntervalSince1970: 10_000_000)
    #expect(ScheduleManager.staleReminderDelay(lastScan: now, now: now) == 7 * 86400)
    let fiveDaysAgo = now.addingTimeInterval(-5 * 86400)
    #expect(ScheduleManager.staleReminderDelay(lastScan: fiveDaysAgo, now: now) == 2 * 86400)
    let eightDaysAgo = now.addingTimeInterval(-8 * 86400)
    #expect(ScheduleManager.staleReminderDelay(lastScan: eightDaysAgo, now: now) == 0)
}

@Test func structureBackupFlattenAndRestorePreservesLayoutAndProtectedTrees() throws {
    let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: tmp) }

    let db = DatabaseService(dbURL: tmp.appendingPathComponent("test.db"))
    let engine = FileHygieneEngine(db: db)
    let root = tmp.appendingPathComponent("iCloud", isDirectory: true)
    let backupURL = tmp.appendingPathComponent("structure_backup.json")

    let subA = root.appendingPathComponent("Finances/Taxes", isDirectory: true)
    let subB = root.appendingPathComponent("Career", isDirectory: true)
    let downloads = root.appendingPathComponent("Downloads", isDirectory: true)
    try FileManager.default.createDirectory(at: subA, withIntermediateDirectories: true)
    try FileManager.default.createDirectory(at: subB, withIntermediateDirectories: true)
    try FileManager.default.createDirectory(at: downloads, withIntermediateDirectories: true)

    let taxFile = subA.appendingPathComponent("W2.pdf")
    let careerFile = subB.appendingPathComponent("W2.pdf") // intentional collision
    let dlFile = downloads.appendingPathComponent("Installer.dmg")
    FileManager.default.createFile(atPath: taxFile.path, contents: Data("tax".utf8))
    FileManager.default.createFile(atPath: careerFile.path, contents: Data("career".utf8))
    FileManager.default.createFile(atPath: dlFile.path, contents: Data("dl".utf8))

    let flat = engine.flattenStaticFolders(in: root, scopeID: "test", createBackup: true, customBackupURL: backupURL)
    #expect(flat.movedFiles == 2)
    #expect(flat.backupSaved == true)
    #expect(FileManager.default.fileExists(atPath: dlFile.path)) // Downloads untouched
    #expect(!FileManager.default.fileExists(atPath: subA.path))

    let loaded = try #require(engine.loadStructureBackup(scopeID: "test", customURL: backupURL))
    let restored = engine.restoreStaticFolders(in: root, snapshot: loaded)
    #expect(restored.restoredFiles == 2)
    #expect(FileManager.default.fileExists(atPath: taxFile.path))
    #expect(FileManager.default.fileExists(atPath: careerFile.path))
    #expect(try String(contentsOf: taxFile, encoding: .utf8) == "tax")
    #expect(try String(contentsOf: careerFile, encoding: .utf8) == "career")
}

@Test func smartFoldersSyncIntoRootWithBlueCustomIconAndMigrateLegacyDir() throws {
    let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: tmp) }

    let db = DatabaseService(dbURL: tmp.appendingPathComponent("test.db"))
    let engine = FileHygieneEngine(db: db)
    let root = tmp.appendingPathComponent("iCloud", isDirectory: true)
    let legacyDir = root.appendingPathComponent("!Smart Folders", isDirectory: true)
    try FileManager.default.createDirectory(at: legacyDir, withIntermediateDirectories: true)

    let count = engine.syncSmartFolders(in: root)
    #expect(count > 0)
    #expect(FileManager.default.fileExists(atPath: root.appendingPathComponent("Taxes.savedSearch").path))
    #expect(!FileManager.default.fileExists(atPath: legacyDir.path))
}

@Test func heuristicSignalsDetectLumenBusinessDevelopmentAndResume() {
    let vocab = ["Career", "Resume", "BusinessDevelopment", "Proposal", "Finance"]

    let bizDev = AppleIntelligenceService.extractHeuristicSignals(
        filename: "Q3_Account_Plan.pptx",
        relativeFolder: "Lumen/Business Development/2026",
        content: "Strategic partnership roadmap and go-to-market proposal.",
        vocabulary: vocab
    )
    #expect(bizDev.matchedApproved.contains("BusinessDevelopment"))
    #expect(bizDev.matchedApproved.contains("Proposal"))
    #expect(bizDev.suggested.contains("Lumen"))

    let resume = AppleIntelligenceService.extractHeuristicSignals(
        filename: "Brett_Resume_2026.pdf",
        relativeFolder: "Documents/Personal",
        content: "",
        vocabulary: vocab
    )
    #expect(resume.matchedApproved.contains("Resume"))
    #expect(resume.matchedApproved.contains("Career"))

    let contentResume = AppleIntelligenceService.extractHeuristicSignals(
        filename: "Profile_Final.pdf",
        relativeFolder: "",
        content: "Professional Experience\nSenior Director\nEducation\nBS Computer Science\nCore Competencies\nCloud",
        vocabulary: vocab
    )
    #expect(contentResume.matchedApproved.contains("Resume"))
    #expect(contentResume.matchedApproved.contains("Career"))
}

@Test func tagNormalizationAndReconciliationMatchSpacingAndPlurals() {
    let vocab = ["BusinessDevelopment", "Resume", "Taxes", "Lumen"]
    let reconciled = AppleIntelligenceService.reconcileTags(
        ["business development", "Resumes", "lumen"],
        vocabulary: vocab
    )
    #expect(reconciled == ["BusinessDevelopment", "Resume", "Lumen"])
    #expect(AppleIntelligenceService.toPascalTag("business development") == "BusinessDevelopment")
    #expect(AppleIntelligenceService.doesRecordMatchTag(
        tag: "BusinessDevelopment",
        filepath: "/tmp/iCloud/Lumen/Business Development/Plan.docx",
        filename: "Plan.docx",
        purpose: ""
    ) == true)
    #expect(AppleIntelligenceService.doesRecordMatchTag(
        tag: "Lumen",
        filepath: "/tmp/iCloud/Lumen/Strategy.pdf",
        filename: "Strategy.pdf",
        purpose: ""
    ) == true)
}

@Test func databaseTagUpdateRenameAndMatchingApplyWorkEndToEnd() throws {
    let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: tmp) }

    let db = DatabaseService(dbURL: tmp.appendingPathComponent("test.db"))
    let engine = FileHygieneEngine(db: db)
    let root = tmp.appendingPathComponent("iCloud", isDirectory: true)
    let lumenDir = root.appendingPathComponent("Lumen/Business Development", isDirectory: true)
    try FileManager.default.createDirectory(at: lumenDir, withIntermediateDirectories: true)

    let deck = lumenDir.appendingPathComponent("PitchDeck.pptx")
    FileManager.default.createFile(atPath: deck.path, contents: Data("deck".utf8))

    db.upsertFile(
        filepath: deck.path,
        fileHash: "abc",
        status: "processed",
        purpose: "Lumen enterprise sales strategy",
        tags: ["ProjectPlanning"],
        ageDays: 10,
        canonicalName: "PitchDeck"
    )

    let matched = engine.applyTagToMatchingRecords(tag: "Lumen", in: root)
    #expect(matched == 1)
    let expectedMoved = FileHygieneEngine.taggedFilesURL(in: root).appendingPathComponent("PitchDeck.pptx")
    #expect(FileManager.default.fileExists(atPath: expectedMoved.path))
    let updated = try #require(db.fetchAllFiles().first(where: { $0.filepath == expectedMoved.path }))
    #expect(updated.tags.contains("Lumen"))

    db.renameTag(from: "ProjectPlanning", to: "BusinessDevelopment")
    let renamed = try #require(db.fetchAllFiles().first(where: { $0.filepath == expectedMoved.path }))
    #expect(renamed.tags.contains("BusinessDevelopment"))
    #expect(!renamed.tags.contains("ProjectPlanning"))
}

@Test func fidelityRetirementStatementIsNotTaggedAsCertificate() {
    let vocab = ["Finance", "Certificates", "Education", "Retirement", "Personal"]
    let heuristics = AppleIntelligenceService.extractHeuristicSignals(
        filename: "Fidelity Retirement Statement Q4.pdf",
        relativeFolder: "Financials",
        content: "Fidelity Brokerage Services LLC. 401(k) Retirement Statement. Includes certificate of deposit holdings and stock certificate disclosures.",
        vocabulary: vocab
    )
    #expect(heuristics.matchedApproved.contains("Finance"))
    #expect(heuristics.matchedApproved.contains("Retirement"))
    #expect(!heuristics.matchedApproved.contains("Certificates"))
    #expect(!heuristics.matchedApproved.contains("Education"))

    // Even if on-device AI hallucinates Certificates/Education, mergeClassification suppresses them
    let aiGuess = NativeFileClassification(
        purpose: "Fidelity retirement account statement.",
        tags: ["Certificates", "Education"],
        documentType: "Certificate",
        organizationOrProject: "Fidelity",
        suggestedNewTag: ""
    )
    let merged = AppleIntelligenceService.mergeClassification(aiGuess, heuristics: heuristics, vocabulary: vocab)
    #expect(merged.tags.contains("Finance"))
    #expect(!merged.tags.contains("Certificates"))
    #expect(!merged.tags.contains("Education"))
}

@Test func executiveResumeWithoutResumeInFilenameIsTaggedResumeNotProjectPlanning() {
    let vocab = ["Career", "Resume", "ProjectPlanning", "BusinessDevelopment"]
    let content = """
    Brett Whitney
    brett@example.com | (555) 123-4567 | linkedin.com/in/brettwhitney
    EXECUTIVE SUMMARY
    Strategic leader driving enterprise partnerships and program execution.
    EXPERIENCE
    Led cross-functional roadmap and project delivery across global teams.
    """ + String(repeating: "\nDetailed leadership accomplishment bullet point.", count: 80) + """
    EDUCATION
    Bachelor of Science, University of Minnesota
    """

    let heuristics = AppleIntelligenceService.extractHeuristicSignals(
        filename: "Brett_Whitney_Armada_2026.pdf",
        relativeFolder: "Armada",
        content: content,
        vocabulary: vocab
    )
    #expect(heuristics.matchedApproved.contains("Resume"))
    #expect(heuristics.matchedApproved.contains("Career"))
    #expect(heuristics.suggested.contains("Armada"))

    // Even if on-device AI wrongly returns ProjectPlanning, mergeClassification drops it in favor of Resume/Career
    let aiGuess = NativeFileClassification(
        purpose: "Leadership profile for Armada.",
        tags: ["ProjectPlanning"],
        documentType: "",
        organizationOrProject: "Armada",
        suggestedNewTag: ""
    )
    let merged = AppleIntelligenceService.mergeClassification(aiGuess, heuristics: heuristics, vocabulary: vocab)
    #expect(merged.tags.contains("Resume"))
    #expect(merged.tags.contains("Career"))
    #expect(!merged.tags.contains("ProjectPlanning"))
}

@Test func taggedFilesFolderReceivesProcessedFilesAndLeavesUntaggableAndProtectedDirs() throws {
    let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: tmp) }

    let db = DatabaseService(dbURL: tmp.appendingPathComponent("test.db"))
    let engine = FileHygieneEngine(db: db)
    let root = tmp.appendingPathComponent("iCloud", isDirectory: true)
    let downloads = root.appendingPathComponent("Downloads", isDirectory: true)
    try FileManager.default.createDirectory(at: downloads, withIntermediateDirectories: true)

    let taggedDoc = root.appendingPathComponent("Taxes_2026.pdf")
    let untaggedDoc = root.appendingPathComponent("MysteryScan.pdf")
    let dlDoc = downloads.appendingPathComponent("Downloaded.pdf")
    FileManager.default.createFile(atPath: taggedDoc.path, contents: Data("tax".utf8))
    FileManager.default.createFile(atPath: untaggedDoc.path, contents: Data("scan".utf8))
    FileManager.default.createFile(atPath: dlDoc.path, contents: Data("dl".utf8))
    _ = engine.setFinderTags(["Taxes", "Finance"], to: taggedDoc)

    db.upsertFile(filepath: taggedDoc.path, fileHash: "h1", status: "processed", purpose: "Tax return", tags: ["Taxes", "Finance"], ageDays: 1, canonicalName: "Taxes_2026")
    db.upsertFile(filepath: untaggedDoc.path, fileHash: "h2", status: "untaggable", purpose: "", tags: [], ageDays: 1, canonicalName: "MysteryScan")
    db.upsertFile(filepath: dlDoc.path, fileHash: "h3", status: "processed", purpose: "Downloaded", tags: ["Finance"], ageDays: 1, canonicalName: "Downloaded")

    let movedCount = engine.organizeAlreadyTaggedFiles(in: root)
    #expect(movedCount == 1)

    let movedDest = FileHygieneEngine.taggedFilesURL(in: root).appendingPathComponent("Taxes_2026.pdf")
    #expect(FileManager.default.fileExists(atPath: movedDest.path))
    #expect(!FileManager.default.fileExists(atPath: taggedDoc.path))
    #expect(FileManager.default.fileExists(atPath: untaggedDoc.path)) // Untaggable stays in master folder
    #expect(FileManager.default.fileExists(atPath: dlDoc.path)) // Protected Downloads untouched

    let dbRec = try #require(db.fetchAllFiles().first(where: { $0.filepath == movedDest.path }))
    #expect(dbRec.tags.contains("Taxes"))
    #expect(engine.currentFinderTags(at: movedDest).contains("Taxes"))

    // Moving back to root if untagged
    let backURL = engine.moveToRootIfUntagged(movedDest, rootURL: root)
    #expect(backURL.path == taggedDoc.path)
    #expect(FileManager.default.fileExists(atPath: taggedDoc.path))

    // Empty "Tagged Files" directory is protected during clutter cleanup
    let cleanup = engine.cleanClutter(in: root, dryRun: false)
    #expect(cleanup.emptyDirCount == 0)
    #expect(FileManager.default.fileExists(atPath: FileHygieneEngine.taggedFilesURL(in: root).path))

    // "Tagged Files" is never suggested as a tag
    #expect(AppleIntelligenceService.meaningfulFolderSegments(from: "Tagged Files").isEmpty)
}

@Test func orthogonalTagDimensionsAndLibraryMetricsDetectHealthAndStyleSignals() {
    #expect(AppleIntelligenceService.classifyTagDimension("Lumen") == .organization)
    #expect(AppleIntelligenceService.classifyTagDimension("Armada") == .organization)
    #expect(AppleIntelligenceService.classifyTagDimension("Finance") == .domain)
    #expect(AppleIntelligenceService.classifyTagDimension("BusinessDevelopment") == .domain)
    #expect(AppleIntelligenceService.classifyTagDimension("Resume") == .documentType)
    #expect(AppleIntelligenceService.classifyTagDimension("Proposal") == .documentType)

    let root = URL(fileURLWithPath: "/tmp/iCloud")
    let files = [
        IndexedFileRecord(
            id: 1,
            filepath: "/tmp/iCloud/Tagged Files/Lumen_Proposal_v2.pdf",
            filename: "Lumen_Proposal_v2.pdf",
            fileHash: "h1",
            status: "processed",
            purpose: "Enterprise proposal for Lumen.",
            tags: ["Lumen", "BusinessDevelopment", "Proposal"],
            ageDays: 30,
            canonicalName: "Lumen_Proposal",
            archivePath: nil,
            archiveReason: nil
        ),
        IndexedFileRecord(
            id: 2,
            filepath: "/tmp/iCloud/Fidelity_Q4.pdf",
            filename: "Fidelity_Q4.pdf",
            fileHash: "h2",
            status: "processed",
            purpose: "Retirement statement.",
            tags: ["Finance"],
            ageDays: 60,
            canonicalName: "Fidelity_Q4",
            archivePath: nil,
            archiveReason: nil
        ),
        IndexedFileRecord(
            id: 3,
            filepath: "/tmp/iCloud/Scan001.pdf",
            filename: "Scan001.pdf",
            fileHash: "h3",
            status: "untaggable",
            purpose: "",
            tags: [],
            ageDays: 90,
            canonicalName: "Scan001",
            archivePath: nil,
            archiveReason: nil
        )
    ]

    let approved = ["Lumen", "BusinessDevelopment", "Business Development", "Proposal", "Finance", "Resume", "Taxes", "Health"]
    let metrics = AppleIntelligenceService.computeLibraryMetrics(
        files: files,
        approvedTags: approved,
        suggestedTags: ["Armada"],
        rootURL: root
    )

    #expect(metrics.totalActive == 3)
    #expect(metrics.taggedCount == 2)
    #expect(metrics.untaggedCount == 1)
    #expect(metrics.inTaggedFilesCount == 1)
    #expect(metrics.outsideTaggedFilesCount == 1)
    #expect(metrics.versionedFilenameCount == 1)
    #expect(metrics.dimensionCounts[.organization] == 1)
    #expect(metrics.dimensionCounts[.domain] == 2)
    #expect(metrics.dimensionCounts[.documentType] == 1)
    #expect(metrics.healthIssues.contains(where: { $0.title.contains("Near-duplicate") }))
    #expect(metrics.healthIssues.contains(where: { $0.title.contains("untagged") }))
    #expect(metrics.healthIssues.contains(where: { $0.title.contains("outside 'Tagged Files'") }))

    let fallback = AppleIntelligenceService.fallbackLibraryInsights(metrics: metrics)
    #expect(!fallback.profileSummary.isEmpty)
    #expect(fallback.recommendations.count >= 3)
}

@Test func ooxmlCoreMetadataAndWorksheetHeadersFootersAreParsed() {
    let coreXML = """
    <?xml version="1.0" encoding="UTF-8"?>
    <cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">
        <dc:title>Lumen Partnership Strategy</dc:title>
        <dc:subject>Business Development</dc:subject>
        <dc:creator>Brett Whitney</dc:creator>
        <cp:keywords>lumen, proposal, enterprise</cp:keywords>
    </cp:coreProperties>
    """
    let meta = ZipOOXMLReader.extractCoreMetadata(Data(coreXML.utf8))
    #expect(meta.contains("Title: Lumen Partnership Strategy"))
    #expect(meta.contains("Subject: Business Development"))
    #expect(meta.contains("Author: Brett Whitney"))
    #expect(meta.contains("Keywords: lumen, proposal, enterprise"))

    let sheetXML = """
    <worksheet><headerFooter><oddHeader>Confidential - Lumen</oddHeader><oddFooter>Page 1</oddFooter></headerFooter></worksheet>
    """
    let hf = ZipOOXMLReader.extractWorksheetHeadersFooters(Data(sheetXML.utf8))
    #expect(hf.contains("Confidential - Lumen"))
    #expect(hf.contains("Page 1"))
}

@Test func writingStyleAnalysisComputesGradeLevelEaseAndTone() throws {
    let execText = """
    Our strategic roadmap aligns executive leadership and key stakeholders around enterprise growth.
    This partnership initiative strengthens revenue alignment and drives long-term strategic vision across accounts.
    Clear governance ensures disciplined execution and measurable quarterly outcomes.
    """
    let stats = try #require(AppleIntelligenceService.analyzeWritingStyle(text: execText))
    #expect(stats.wordCount >= 30)
    #expect(stats.fleschKincaidGrade >= 1.0 && stats.fleschKincaidGrade <= 20.0)
    #expect(stats.fleschReadingEase >= 0.0 && stats.fleschReadingEase <= 100.0)
    #expect(stats.toneLabel == "Executive / Strategic")
}

@Test func legacySmartOnlyModeSafelyMapsToHybrid() {
    #expect(FolderOrganizationMode.fromStoredValue(0) == .staticOnly)
    #expect(FolderOrganizationMode.fromStoredValue(1) == .hybrid)
    #expect(FolderOrganizationMode.fromStoredValue(2) == .hybrid)
    #expect(FolderOrganizationMode.fromStoredValue(nil) == .hybrid)
}

@Test func entityTimelinesLifecycleAlertsAndArchiveRetrievalWorkTogether() {
    let files = [
        IndexedFileRecord(
            id: 1, filepath: "/tmp/iCloud/Tagged Files/Lumen_Proposal.pdf", filename: "Lumen_Proposal.pdf",
            fileHash: "h1", status: "processed", purpose: "Enterprise proposal for Lumen partnership.",
            tags: ["Lumen", "Proposal", "BusinessDevelopment"], ageDays: 45, canonicalName: "Lumen_Proposal",
            archivePath: nil, archiveReason: nil
        ),
        IndexedFileRecord(
            id: 2, filepath: "/tmp/iCloud/Tagged Files/Lumen_Deck.pptx", filename: "Lumen_Deck.pptx",
            fileHash: "h2", status: "processed", purpose: "Executive pitch deck for Lumen.",
            tags: ["Lumen", "Presentation"], ageDays: 120, canonicalName: "Lumen_Deck",
            archivePath: nil, archiveReason: nil
        ),
        IndexedFileRecord(
            id: 3, filepath: "/tmp/iCloud/Tagged Files/Taxes_2018.pdf", filename: "Taxes_2018.pdf",
            fileHash: "h3", status: "processed", purpose: "Federal tax return 2018.",
            tags: ["Taxes", "Finance"], ageDays: 2800, canonicalName: "Taxes_2018",
            archivePath: nil, archiveReason: nil
        ),
        IndexedFileRecord(
            id: 4, filepath: "/tmp/iCloud/Notes_Draft.docx", filename: "Notes_Draft.docx",
            fileHash: "h4", status: "untaggable", purpose: "Rough meeting notes.",
            tags: [], ageDays: 140, canonicalName: "Notes",
            archivePath: nil, archiveReason: nil
        ),
        IndexedFileRecord(
            id: 5, filepath: "/tmp/iCloud/Tagged Files/Fidelity_Latest.pdf", filename: "Fidelity_Latest.pdf",
            fileHash: "h5", status: "processed", purpose: "Fidelity 401k retirement statement Q4.",
            tags: ["Fidelity", "Finance"], ageDays: 12, canonicalName: "Fidelity_Latest",
            archivePath: nil, archiveReason: nil
        )
    ]

    let timelines = AppleIntelligenceService.buildEntityTimelines(files: files)
    let lumenTL = timelines.first(where: { $0.entity == "Lumen" })
    #expect(lumenTL != nil)
    #expect(lumenTL?.records.count == 2)
    #expect(lumenTL?.records.first?.filename == "Lumen_Proposal.pdf") // newest first
    #expect(lumenTL?.documentTypes.contains("Proposal") == true)

    let alerts = AppleIntelligenceService.computeLifecycleAlerts(files: files)
    #expect(alerts.contains(where: { $0.category == "Retention" && $0.title.contains("tax") }))
    #expect(alerts.contains(where: { $0.category == "Draft" }))
    #expect(alerts.contains(where: { $0.category == "Gap" && $0.title.contains("Lumen") }))

    let fidelityHits = AppleIntelligenceService.retrieveRelevantRecords(for: "last Fidelity statement?", from: files)
    #expect(fidelityHits.first?.filename == "Fidelity_Latest.pdf")

    let lumenHits = AppleIntelligenceService.retrieveRelevantRecords(for: "everything about Lumen", from: files)
    #expect(lumenHits.count == 2)
}

@Test func aiGeneratedFilesAreTaggedAndExcludedFromStyleHeuristics() {
    let vocab = ["AIGenerated", "BusinessDevelopment", "ProjectPlanning"]

    // 1. Unambiguous assistant opener
    let botDraft = "Certainly! Here is a comprehensive overview of the onboarding checklist. Let me know if you'd like me to adjust the tone."
    #expect(AppleIntelligenceService.isLikelyAIGenerated(filename: "Notes.docx", text: botDraft) == true)

    // 2. Heavy LLM cliché density
    let clicheText = "In today's fast-paced world, we must delve into the ever-evolving landscape and adopt a holistic approach to seamlessly integrate systems."
    #expect(AppleIntelligenceService.isLikelyAIGenerated(filename: "Memo.pdf", text: clicheText) == true)

    // 3. Explicit AI metadata
    let metaText = "Document Metadata: Title: Summary | Creator: OpenAI ChatGPT\nQuarterly summary notes."
    #expect(AppleIntelligenceService.isLikelyAIGenerated(filename: "Summary.pdf", text: metaText) == true)

    // 4. Normal human executive doc discussing AI should NOT be flagged
    let humanText = "Our Q3 AI roadmap prioritizes on-device privacy, reliable tagging accuracy, and simpler workflows for sales teams."
    #expect(AppleIntelligenceService.isLikelyAIGenerated(filename: "Roadmap.docx", text: humanText) == false)

    // Heuristic tagging includes AIGenerated
    let signals = AppleIntelligenceService.extractHeuristicSignals(
        filename: "Memo.pdf",
        relativeFolder: "",
        content: botDraft,
        vocabulary: vocab
    )
    #expect(signals.matchedApproved.contains("AIGenerated"))
    #expect(AppleIntelligenceService.classifyTagDimension("AIGenerated") == .documentType)

    // Style metrics exclude AIGenerated files
    let files = [
        IndexedFileRecord(
            id: 1, filepath: "/tmp/iCloud/Tagged Files/Human.docx", filename: "Human.docx",
            fileHash: "h1", status: "processed", purpose: "Written by owner.",
            tags: ["BusinessDevelopment"], ageDays: 5, canonicalName: "Human",
            archivePath: nil, archiveReason: nil,
            readingGrade: 9.0, readingEase: 62.0, wordCount: 200, toneLabel: "Executive / Strategic"
        ),
        IndexedFileRecord(
            id: 2, filepath: "/tmp/iCloud/Tagged Files/BotDraft.docx", filename: "BotDraft.docx",
            fileHash: "h2", status: "processed", purpose: "Generated draft.",
            tags: ["AIGenerated", "BusinessDevelopment"], ageDays: 5, canonicalName: "BotDraft",
            archivePath: nil, archiveReason: nil,
            readingGrade: 16.0, readingEase: 22.0, wordCount: 1000, toneLabel: "Technical / Analytical"
        )
    ]
    let metrics = AppleIntelligenceService.computeLibraryMetrics(files: files, approvedTags: vocab, suggestedTags: [])
    #expect(metrics.aiGeneratedExcludedCount == 1)
    #expect(metrics.analyzedStyleDocCount == 1)
    #expect(metrics.totalAnalyzedWords == 200)
    #expect(metrics.avgReadingGrade == 9.0)
    #expect(metrics.toneBreakdown.count == 1)
    #expect(metrics.toneBreakdown.first?.tone == "Executive / Strategic")
}
