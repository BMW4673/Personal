import Foundation
import FoundationModels

// MARK: - Guided Generation (@Generable)

@Generable
struct NativeFileClassification {
    @Guide(description: "Concise one-sentence summary of the document's purpose based on filename, folder path, and content.")
    var purpose: String

    @Guide(description: "1 to 4 relevant tags chosen strictly from the approved vocabulary.", .count(1...4))
    var tags: [String]

    @Guide(description: "Specific document type if obvious (e.g. Resume, CoverLetter, Proposal, Contract, Invoice, Receipt, Presentation, Report, Spreadsheet, Policy), otherwise empty string.")
    var documentType: String

    @Guide(description: "Primary company, client, organization, or project name clearly identified in the folder path, filename, or content (e.g. Lumen), otherwise empty string.")
    var organizationOrProject: String

    @Guide(description: "Optional single PascalCase tag if the document needs a new category not in the approved vocabulary; otherwise empty string.")
    var suggestedNewTag: String
}

@Generable
struct LibraryInsightsSummary: Codable, Sendable {
    @Guide(description: "2 to 3 sentence high-level assessment of what the document library reflects about the owner's roles, focus areas, and work patterns.")
    var profileSummary: String

    @Guide(description: "2 to 4 concise observations about writing style, document formats, and naming habits.", .count(2...4))
    var writingStyleNotes: [String]

    @Guide(description: "2 to 4 recurring themes or strengths visible across the library.", .count(2...4))
    var keyStrengths: [String]

    @Guide(description: "3 to 5 concrete, actionable recommendations to improve tagging, organization, or document hygiene.", .count(3...5))
    var recommendations: [String]
}

struct EntityTimelineEntry: Identifiable, Hashable, Sendable {
    var id: String { entity }
    let entity: String
    let records: [IndexedFileRecord]
    let documentTypes: [String]
    let minAgeDays: Int
    let maxAgeDays: Int

    var yearSpanLabel: String {
        let nowYear = Calendar.current.component(.year, from: Date())
        let oldestYear = max(1990, nowYear - (maxAgeDays / 365))
        let newestYear = max(1990, nowYear - (minAgeDays / 365))
        return oldestYear == newestYear ? "\(newestYear)" : "\(oldestYear)–\(newestYear)"
    }
}

struct LifecycleAlert: Identifiable, Hashable, Sendable {
    let id = UUID()
    let category: String // "Retention", "Draft", "Renewal", "Gap"
    let severity: String // "warning", "info"
    let title: String
    let detail: String
    let filepaths: [String]
    let filterTag: String?
}

@Generable
struct LocalArchiveResponse: Sendable {
    @Guide(description: "Direct, concise answer grounded strictly in the provided document records.")
    var answer: String
}

// MARK: - Orthogonal Tag Taxonomy

enum TagDimension: String, CaseIterable, Identifiable, Codable, Sendable {
    case organization = "Who / Org"
    case domain = "Domain"
    case documentType = "Type"

    var id: String { rawValue }

    var shortBadge: String {
        switch self {
        case .organization: return "Org"
        case .domain: return "Domain"
        case .documentType: return "Type"
        }
    }

    var systemImage: String {
        switch self {
        case .organization: return "building.2"
        case .domain: return "square.grid.2x2"
        case .documentType: return "doc.text"
        }
    }
}

struct TagHealthIssue: Identifiable, Hashable, Sendable {
    let id = UUID()
    let severity: String // "info", "warning"
    let title: String
    let detail: String
    let actionTag: String?
}

struct FileExtensionStat: Identifiable, Hashable, Sendable {
    var id: String { ext }
    let ext: String
    let count: Int
}

struct WritingStyleStats: Codable, Hashable, Sendable {
    let wordCount: Int
    let sentenceCount: Int
    let avgWordsPerSentence: Double
    let fleschKincaidGrade: Double
    let fleschReadingEase: Double
    let toneLabel: String
}

struct LibraryMetrics: Sendable {
    var totalActive: Int = 0
    var taggedCount: Int = 0
    var untaggedCount: Int = 0
    var inTaggedFilesCount: Int = 0
    var outsideTaggedFilesCount: Int = 0
    var coveragePercent: Double = 0
    var avgAgeDays: Double = 0
    var avgReadingGrade: Double? = nil
    var avgReadingEase: Double? = nil
    var totalAnalyzedWords: Int = 0
    var analyzedStyleDocCount: Int = 0
    var aiGeneratedExcludedCount: Int = 0
    var toneBreakdown: [(tone: String, count: Int)] = []
    var dimensionCounts: [TagDimension: Int] = [:]
    var dimensionTags: [TagDimension: [String]] = [:]
    var extensionStats: [FileExtensionStat] = []
    var topThemes: [(tag: String, count: Int)] = []
    var healthIssues: [TagHealthIssue] = []
    var styleSignals: [String] = []
    var versionedFilenameCount: Int = 0
    var generatedAt: Date = Date()
}

// MARK: - Domain Models

enum ClutterCategory: String, Codable, CaseIterable, Sendable {
    case zeroByte = "0 KB File"
    case emptyDir = "Empty Folder"
    case junkFile = "Junk / Temp"
    case filebugClutter = "Legacy Artifact"
}

struct ClutterItem: Identifiable, Hashable, Sendable {
    let id = UUID()
    let path: String
    let category: ClutterCategory
    let reason: String
    let sizeBytes: Int64
    var trashPath: String?
}

struct CleanupReport: Sendable {
    let dryRun: Bool
    let targetPath: String
    let items: [ClutterItem]
    let errors: [String]

    var zeroByteCount: Int { items.filter { $0.category == .zeroByte }.count }
    var emptyDirCount: Int { items.filter { $0.category == .emptyDir }.count }
    var junkCount: Int { items.filter { $0.category == .junkFile }.count }
    var filebugClutterCount: Int { items.filter { $0.category == .filebugClutter }.count }
}

struct IndexedFileRecord: Identifiable, Hashable, Sendable {
    let id: Int64
    let filepath: String
    let filename: String
    let fileHash: String?
    let status: String
    let purpose: String
    let tags: [String]
    let ageDays: Int
    let canonicalName: String
    let archivePath: String?
    let archiveReason: String?
    var readingGrade: Double? = nil
    var readingEase: Double? = nil
    var wordCount: Int = 0
    var toneLabel: String? = nil
}

struct ArchivedItem: Identifiable, Hashable, Sendable {
    let id = UUID()
    let name: String
    let archivePath: String
    let subdir: String
    let originalPath: String
    let reason: String
}

struct CleanupLogEntry: Identifiable, Hashable, Sendable {
    let id: Int64
    let filepath: String
    let trashPath: String
    let category: String
    let reason: String
    let sizeBytes: Int64
    let cleanedAt: String
}

struct TagStat: Identifiable, Hashable, Sendable {
    var id: String { name }
    let name: String
    let count: Int
    let minAgeDays: Int
    let maxAgeDays: Int
    let avgAgeDays: Double
}

struct AppCapabilities: Sendable {
    let available: Bool
    let unavailableReason: String?
    let macOSVersion: String
    let contextSize: Int
    let supportsContentTagging: Bool
    let supportsVisionOCR: Bool
    let supportedLanguagesCount: Int
}

struct ScanProgress: Sendable {
    var isRunning: Bool = false
    var phase: String = "Idle"
    var current: Int = 0
    var total: Int = 0
    var phaseStartedAt: Date? = nil
    var lastUpdatedAt: Date = Date()

    func formattedCountdown(at now: Date = Date()) -> String? {
        guard isRunning, total > 0, current > 0, let started = phaseStartedAt else {
            return nil
        }
        let elapsedAtLastUpdate = max(0.05, lastUpdatedAt.timeIntervalSince(started))
        let avgPerItem = elapsedAtLastUpdate / Double(current)
        let baseRemaining = avgPerItem * Double(max(0, total - current))
        let tickAdjustment = max(0, now.timeIntervalSince(lastUpdatedAt))
        let secondsLeft = max(0, Int((baseRemaining - tickAdjustment).rounded(.up)))
        return Self.formatDuration(secondsLeft)
    }

    static func formatDuration(_ totalSeconds: Int) -> String {
        let clamped = max(0, totalSeconds)
        let hrs = clamped / 3600
        let mins = (clamped % 3600) / 60
        let secs = clamped % 60
        if hrs > 0 {
            return String(format: "%d:%02d:%02d", hrs, mins, secs)
        }
        return String(format: "%d:%02d", mins, secs)
    }
}

enum FolderOrganizationMode: Int, CaseIterable, Codable, Identifiable, Sendable {
    case staticOnly = 0
    case hybrid = 1

    var id: Int { rawValue }

    var title: String {
        switch self {
        case .staticOnly: return "Tags Only (iOS Best)"
        case .hybrid: return "Tags + Smart Folders"
        }
    }

    var shortDescription: String {
        switch self {
        case .staticOnly: return "Cleanest on iPhone & iPad: uses native synced Finder Tags + 'Tagged Files' with no .savedSearch files."
        case .hybrid: return "Adds macOS Finder .savedSearch Smart Folders while preserving all physical folders (Finder Tags still sync to iPhone & iPad)."
        }
    }

    /// Maps legacy `smartOnly` (2) safely to `.hybrid` so existing preferences never flatten folders.
    static func fromStoredValue(_ raw: Int?) -> FolderOrganizationMode {
        guard let raw else { return .hybrid }
        if raw == 0 { return .staticOnly }
        return .hybrid
    }
}

struct StructureBackupFileEntry: Codable, Hashable, Sendable {
    let originalRelativePath: String
    var currentRootRelativeName: String
}

struct FolderStructureSnapshot: Codable, Sendable {
    let createdAt: Date
    let rootPath: String
    let directories: [String]
    var files: [StructureBackupFileEntry]
}
