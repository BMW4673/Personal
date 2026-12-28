import Foundation
import SQLite3

final class DatabaseService: @unchecked Sendable {
    static let shared = DatabaseService()

    private var dbURL: URL
    private let customURL: URL?
    private let queue = DispatchQueue(label: "com.elvate.filebug.db")

    static let defaultSeedTags: [(name: String, parent: String?)] = [
        ("Civic", nil), ("Police", "Civic"), ("Fire", "Civic"), ("Legal", "Civic"),
        ("Education", nil), ("Coursework", "Education"), ("Certificates", "Education"),
        ("Finance", nil), ("Taxes", "Finance"), ("Receipts", "Finance"), ("Invoice", "Finance"),
        ("Military", nil), ("Orders", "Military"), ("Training", "Military"),
        ("Personal", nil), ("Health", "Personal"), ("Travel", "Personal"), ("Family", "Personal"),
        ("Career", nil), ("Resume", "Career"), ("CoverLetter", "Career"),
        ("BusinessDevelopment", nil), ("Proposal", "BusinessDevelopment"), ("Contract", "BusinessDevelopment"),
        ("Presentation", nil), ("AIGenerated", nil), ("RealEstate", nil), ("ProjectPlanning", nil),
        ("SoftwareDevelopment", nil), ("Design", nil), ("Photo", nil), ("Screenshot", nil)
    ]

    init(dbURL: URL? = nil) {
        self.customURL = dbURL
        if let dbURL {
            self.dbURL = dbURL
        } else {
            self.dbURL = Self.scopedDBURL(scopeID: "local_default")
        }
        initializeSchema()
    }

    static func scopedDBURL(scopeID: String) -> URL {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
        let baseDir = appSupport.appendingPathComponent("FileBug", isDirectory: true)
        let scopedDir = baseDir.appendingPathComponent("accounts/\(scopeID)", isDirectory: true)
        try? FileManager.default.createDirectory(at: scopedDir, withIntermediateDirectories: true)
        let target = scopedDir.appendingPathComponent("file_index.db")

        // Migrate legacy root DB once if present
        let legacy = baseDir.appendingPathComponent("file_index.db")
        if !FileManager.default.fileExists(atPath: target.path),
           FileManager.default.fileExists(atPath: legacy.path) {
            try? FileManager.default.copyItem(at: legacy, to: target)
        }
        return target
    }

    func switchAccountScope(_ scopeID: String) {
        guard customURL == nil else { return }
        let nextURL = Self.scopedDBURL(scopeID: scopeID)
        queue.sync {
            self.dbURL = nextURL
        }
        initializeSchema()
    }

    private func openConnection() throws -> OpaquePointer {
        var db: OpaquePointer?
        if sqlite3_open_v2(dbURL.path, &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX, nil) != SQLITE_OK {
            let msg = db.flatMap { String(cString: sqlite3_errmsg($0)) } ?? "Unknown SQLite error"
            if let db { sqlite3_close(db) }
            throw NSError(domain: "FileBugDB", code: 1, userInfo: [NSLocalizedDescriptionKey: msg])
        }
        guard let conn = db else {
            throw NSError(domain: "FileBugDB", code: 2, userInfo: [NSLocalizedDescriptionKey: "Nil SQLite pointer"])
        }
        sqlite3_busy_timeout(conn, 10000)
        sqlite3_exec(conn, "PRAGMA journal_mode=WAL;", nil, nil, nil)
        return conn
    }

    private func exec(_ sql: String) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            sqlite3_exec(db, sql, nil, nil, nil)
        }
    }

    private func fetchTableColumns(table: String) -> Set<String> {
        queue.sync {
            guard let db = try? openConnection() else { return [] }
            defer { sqlite3_close(db) }
            var cols = Set<String>()
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, "PRAGMA table_info(\(table));", -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                while sqlite3_step(stmt) == SQLITE_ROW {
                    if let cStr = sqlite3_column_text(stmt, 1) {
                        cols.insert(String(cString: cStr))
                    }
                }
            }
            return cols
        }
    }

    private func initializeSchema() {
        exec("""
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY,
            filepath TEXT UNIQUE,
            file_hash TEXT,
            status TEXT,
            purpose TEXT,
            tags TEXT,
            age_days INTEGER,
            canonical_name TEXT,
            archive_path TEXT,
            archive_reason TEXT,
            reading_grade REAL,
            reading_ease REAL,
            word_count INTEGER DEFAULT 0,
            tone_label TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS tags (
            id INTEGER PRIMARY KEY,
            name TEXT UNIQUE,
            parent TEXT,
            is_suggested BOOLEAN DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS cleanup_log (
            id INTEGER PRIMARY KEY,
            filepath TEXT,
            trash_path TEXT,
            category TEXT,
            reason TEXT,
            size_bytes INTEGER DEFAULT 0,
            cleaned_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        """)

        // Safe column migrations for existing databases (only add missing columns)
        let existingCols = fetchTableColumns(table: "files")
        let neededCols: [(String, String)] = [
            ("reading_grade", "REAL"),
            ("reading_ease", "REAL"),
            ("word_count", "INTEGER DEFAULT 0"),
            ("tone_label", "TEXT")
        ]
        for (col, typeSQL) in neededCols where !existingCols.contains(col) {
            exec("ALTER TABLE files ADD COLUMN \(col) \(typeSQL);")
        }

        // Seed initial taxonomy if empty
        if fetchAllTags(suggested: false).isEmpty {
            for item in Self.defaultSeedTags {
                upsertTag(name: item.name, parent: item.parent, isSuggested: false)
            }
        }
    }

    // MARK: - Tags

    func upsertTag(name: String, parent: String?, isSuggested: Bool) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = "INSERT OR IGNORE INTO tags (name, parent, is_suggested) VALUES (?, ?, ?);"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (name as NSString).utf8String, -1, nil)
                if let parent {
                    sqlite3_bind_text(stmt, 2, (parent as NSString).utf8String, -1, nil)
                } else {
                    sqlite3_bind_null(stmt, 2)
                }
                sqlite3_bind_int(stmt, 3, isSuggested ? 1 : 0)
                sqlite3_step(stmt)
            }
        }
    }

    func approveTag(_ name: String) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = "UPDATE tags SET is_suggested = 0 WHERE name = ?;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (name as NSString).utf8String, -1, nil)
                sqlite3_step(stmt)
            }
        }
    }

    func deleteTag(_ name: String) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, "DELETE FROM tags WHERE name = ?;", -1, &stmt, nil) == SQLITE_OK {
                sqlite3_bind_text(stmt, 1, (name as NSString).utf8String, -1, nil)
                sqlite3_step(stmt)
                sqlite3_finalize(stmt)
            }
        }
    }

    func fetchAllTags(suggested: Bool) -> [String] {
        queue.sync {
            guard let db = try? openConnection() else { return [] }
            defer { sqlite3_close(db) }
            var result: [String] = []
            let sql = "SELECT name FROM tags WHERE is_suggested = ? ORDER BY name ASC;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_int(stmt, 1, suggested ? 1 : 0)
                while sqlite3_step(stmt) == SQLITE_ROW {
                    if let cStr = sqlite3_column_text(stmt, 0) {
                        result.append(String(cString: cStr))
                    }
                }
            }
            return result
        }
    }

    // MARK: - Files

    func upsertFile(
        filepath: String,
        fileHash: String?,
        status: String,
        purpose: String,
        tags: [String],
        ageDays: Int,
        canonicalName: String,
        archivePath: String? = nil,
        archiveReason: String? = nil
    ) {
        let tagsData = (try? JSONEncoder().encode(tags)) ?? Data("[]".utf8)
        let tagsJSON = String(data: tagsData, encoding: .utf8) ?? "[]"

        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = """
            INSERT INTO files (filepath, file_hash, status, purpose, tags, age_days, canonical_name, archive_path, archive_reason, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(filepath) DO UPDATE SET
                file_hash = excluded.file_hash,
                status = excluded.status,
                purpose = excluded.purpose,
                tags = excluded.tags,
                age_days = excluded.age_days,
                canonical_name = excluded.canonical_name,
                archive_path = COALESCE(excluded.archive_path, files.archive_path),
                archive_reason = COALESCE(excluded.archive_reason, files.archive_reason),
                updated_at = CURRENT_TIMESTAMP;
            """
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (filepath as NSString).utf8String, -1, nil)
                if let fileHash {
                    sqlite3_bind_text(stmt, 2, (fileHash as NSString).utf8String, -1, nil)
                } else {
                    sqlite3_bind_null(stmt, 2)
                }
                sqlite3_bind_text(stmt, 3, (status as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 4, (purpose as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 5, (tagsJSON as NSString).utf8String, -1, nil)
                sqlite3_bind_int(stmt, 6, Int32(ageDays))
                sqlite3_bind_text(stmt, 7, (canonicalName as NSString).utf8String, -1, nil)
                if let archivePath {
                    sqlite3_bind_text(stmt, 8, (archivePath as NSString).utf8String, -1, nil)
                } else {
                    sqlite3_bind_null(stmt, 8)
                }
                if let archiveReason {
                    sqlite3_bind_text(stmt, 9, (archiveReason as NSString).utf8String, -1, nil)
                } else {
                    sqlite3_bind_null(stmt, 9)
                }
                sqlite3_step(stmt)
            }
        }
    }

    func fetchFileStatus(filepath: String) -> (status: String, tags: [String])? {
        queue.sync {
            guard let db = try? openConnection() else { return nil }
            defer { sqlite3_close(db) }
            let sql = "SELECT status, tags FROM files WHERE filepath = ?;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (filepath as NSString).utf8String, -1, nil)
                if sqlite3_step(stmt) == SQLITE_ROW {
                    let status = sqlite3_column_text(stmt, 0).map { String(cString: $0) } ?? ""
                    let tagsStr = sqlite3_column_text(stmt, 1).map { String(cString: $0) } ?? "[]"
                    let tags = (try? JSONDecoder().decode([String].self, from: Data(tagsStr.utf8))) ?? []
                    return (status, tags)
                }
            }
            return nil
        }
    }

    func updateFileStatus(filepath: String, status: String) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = "UPDATE files SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE filepath = ?;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (status as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 2, (filepath as NSString).utf8String, -1, nil)
                sqlite3_step(stmt)
            }
        }
    }

    func updateFileTags(filepath: String, tags: [String], status: String? = nil) {
        let tagsData = (try? JSONEncoder().encode(tags)) ?? Data("[]".utf8)
        let tagsJSON = String(data: tagsData, encoding: .utf8) ?? "[]"
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = status != nil
                ? "UPDATE files SET tags = ?, status = ?, updated_at = CURRENT_TIMESTAMP WHERE filepath = ?;"
                : "UPDATE files SET tags = ?, updated_at = CURRENT_TIMESTAMP WHERE filepath = ?;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (tagsJSON as NSString).utf8String, -1, nil)
                if let status {
                    sqlite3_bind_text(stmt, 2, (status as NSString).utf8String, -1, nil)
                    sqlite3_bind_text(stmt, 3, (filepath as NSString).utf8String, -1, nil)
                } else {
                    sqlite3_bind_text(stmt, 2, (filepath as NSString).utf8String, -1, nil)
                }
                sqlite3_step(stmt)
            }
        }
    }

    func updateFileClassification(filepath: String, purpose: String, tags: [String], status: String) {
        let tagsData = (try? JSONEncoder().encode(tags)) ?? Data("[]".utf8)
        let tagsJSON = String(data: tagsData, encoding: .utf8) ?? "[]"
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = "UPDATE files SET purpose = ?, tags = ?, status = ?, updated_at = CURRENT_TIMESTAMP WHERE filepath = ?;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (purpose as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 2, (tagsJSON as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 3, (status as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 4, (filepath as NSString).utf8String, -1, nil)
                sqlite3_step(stmt)
            }
        }
    }

    func renameTag(from oldName: String, to newName: String) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }

            // Insert or keep target tag as approved, remove old tag row
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, "INSERT OR IGNORE INTO tags (name, parent, is_suggested) VALUES (?, NULL, 0);", -1, &stmt, nil) == SQLITE_OK {
                sqlite3_bind_text(stmt, 1, (newName as NSString).utf8String, -1, nil)
                sqlite3_step(stmt)
                sqlite3_finalize(stmt)
            }
            if sqlite3_prepare_v2(db, "DELETE FROM tags WHERE name = ? AND name != ?;", -1, &stmt, nil) == SQLITE_OK {
                sqlite3_bind_text(stmt, 1, (oldName as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 2, (newName as NSString).utf8String, -1, nil)
                sqlite3_step(stmt)
                sqlite3_finalize(stmt)
            }

            // Rewrite matching tags inside files table
            var updates: [(String, String)] = []
            if sqlite3_prepare_v2(db, "SELECT filepath, tags FROM files;", -1, &stmt, nil) == SQLITE_OK {
                while sqlite3_step(stmt) == SQLITE_ROW {
                    let fp = sqlite3_column_text(stmt, 0).map { String(cString: $0) } ?? ""
                    let tagsStr = sqlite3_column_text(stmt, 1).map { String(cString: $0) } ?? "[]"
                    let tags = (try? JSONDecoder().decode([String].self, from: Data(tagsStr.utf8))) ?? []
                    if tags.contains(where: { $0.caseInsensitiveCompare(oldName) == .orderedSame }) {
                        var replaced: [String] = []
                        var seen = Set<String>()
                        for t in tags {
                            let next = t.caseInsensitiveCompare(oldName) == .orderedSame ? newName : t
                            if !seen.contains(next.lowercased()) {
                                seen.insert(next.lowercased())
                                replaced.append(next)
                            }
                        }
                        if let data = try? JSONEncoder().encode(replaced),
                           let json = String(data: data, encoding: .utf8) {
                            updates.append((fp, json))
                        }
                    }
                }
                sqlite3_finalize(stmt)
            }

            for (fp, json) in updates {
                if sqlite3_prepare_v2(db, "UPDATE files SET tags = ?, updated_at = CURRENT_TIMESTAMP WHERE filepath = ?;", -1, &stmt, nil) == SQLITE_OK {
                    sqlite3_bind_text(stmt, 1, (json as NSString).utf8String, -1, nil)
                    sqlite3_bind_text(stmt, 2, (fp as NSString).utf8String, -1, nil)
                    sqlite3_step(stmt)
                    sqlite3_finalize(stmt)
                }
            }
        }
    }

    func updateFilePath(from oldPath: String, to newPath: String) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = "UPDATE files SET filepath = ?, updated_at = CURRENT_TIMESTAMP WHERE filepath = ?;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (newPath as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 2, (oldPath as NSString).utf8String, -1, nil)
                sqlite3_step(stmt)
            }
        }
    }

    func markRestored(archivePath: String, newFilepath: String) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = """
            UPDATE files
            SET filepath = ?, status = 'pending', archive_path = NULL, archive_reason = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE archive_path = ?;
            """
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (newFilepath as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 2, (archivePath as NSString).utf8String, -1, nil)
                sqlite3_step(stmt)
            }
        }
    }

    func fetchArchiveMetadataMap() -> [String: (originalPath: String, reason: String)] {
        queue.sync {
            guard let db = try? openConnection() else { return [:] }
            defer { sqlite3_close(db) }
            var map: [String: (String, String)] = [:]
            let sql = "SELECT archive_path, filepath, archive_reason FROM files WHERE archive_path IS NOT NULL;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                while sqlite3_step(stmt) == SQLITE_ROW {
                    let ap = sqlite3_column_text(stmt, 0).map { String(cString: $0) } ?? ""
                    let fp = sqlite3_column_text(stmt, 1).map { String(cString: $0) } ?? ""
                    let rs = sqlite3_column_text(stmt, 2).map { String(cString: $0) } ?? ""
                    if !ap.isEmpty { map[ap] = (fp, rs) }
                }
            }
            return map
        }
    }

    func updateFileStyleStats(filepath: String, stats: WritingStyleStats?) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = "UPDATE files SET reading_grade = ?, reading_ease = ?, word_count = ?, tone_label = ?, updated_at = CURRENT_TIMESTAMP WHERE filepath = ?;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                if let stats {
                    sqlite3_bind_double(stmt, 1, stats.fleschKincaidGrade)
                    sqlite3_bind_double(stmt, 2, stats.fleschReadingEase)
                    sqlite3_bind_int(stmt, 3, Int32(stats.wordCount))
                    sqlite3_bind_text(stmt, 4, (stats.toneLabel as NSString).utf8String, -1, nil)
                } else {
                    sqlite3_bind_null(stmt, 1)
                    sqlite3_bind_null(stmt, 2)
                    sqlite3_bind_int(stmt, 3, 0)
                    sqlite3_bind_null(stmt, 4)
                }
                sqlite3_bind_text(stmt, 5, (filepath as NSString).utf8String, -1, nil)
                sqlite3_step(stmt)
            }
        }
    }

    func fetchAllFiles() -> [IndexedFileRecord] {
        queue.sync {
            guard let db = try? openConnection() else { return [] }
            defer { sqlite3_close(db) }
            var items: [IndexedFileRecord] = []
            let sql = "SELECT id, filepath, file_hash, status, purpose, tags, age_days, canonical_name, archive_path, archive_reason, reading_grade, reading_ease, word_count, tone_label FROM files ORDER BY updated_at DESC;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                while sqlite3_step(stmt) == SQLITE_ROW {
                    let id = sqlite3_column_int64(stmt, 0)
                    let filepath = sqlite3_column_text(stmt, 1).map { String(cString: $0) } ?? ""
                    let hash = sqlite3_column_text(stmt, 2).map { String(cString: $0) }
                    let status = sqlite3_column_text(stmt, 3).map { String(cString: $0) } ?? ""
                    let purpose = sqlite3_column_text(stmt, 4).map { String(cString: $0) } ?? ""
                    let tagsStr = sqlite3_column_text(stmt, 5).map { String(cString: $0) } ?? "[]"
                    let tags = (try? JSONDecoder().decode([String].self, from: Data(tagsStr.utf8))) ?? []
                    let age = Int(sqlite3_column_int(stmt, 6))
                    let canonical = sqlite3_column_text(stmt, 7).map { String(cString: $0) } ?? ""
                    let ap = sqlite3_column_text(stmt, 8).map { String(cString: $0) }
                    let ar = sqlite3_column_text(stmt, 9).map { String(cString: $0) }
                    let grade: Double? = sqlite3_column_type(stmt, 10) == SQLITE_NULL ? nil : sqlite3_column_double(stmt, 10)
                    let ease: Double? = sqlite3_column_type(stmt, 11) == SQLITE_NULL ? nil : sqlite3_column_double(stmt, 11)
                    let wc = Int(sqlite3_column_int(stmt, 12))
                    let tone = sqlite3_column_text(stmt, 13).map { String(cString: $0) }
                    items.append(IndexedFileRecord(
                        id: id,
                        filepath: filepath,
                        filename: URL(fileURLWithPath: filepath).lastPathComponent,
                        fileHash: hash,
                        status: status,
                        purpose: purpose,
                        tags: tags,
                        ageDays: age,
                        canonicalName: canonical,
                        archivePath: ap,
                        archiveReason: ar,
                        readingGrade: grade,
                        readingEase: ease,
                        wordCount: wc,
                        toneLabel: tone
                    ))
                }
            }
            return items
        }
    }

    // MARK: - Cleanup Log

    func logCleanup(filepath: String, trashPath: String, category: String, reason: String, sizeBytes: Int64) {
        queue.sync {
            guard let db = try? openConnection() else { return }
            defer { sqlite3_close(db) }
            let sql = "INSERT INTO cleanup_log (filepath, trash_path, category, reason, size_bytes) VALUES (?, ?, ?, ?, ?);"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, (filepath as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 2, (trashPath as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 3, (category as NSString).utf8String, -1, nil)
                sqlite3_bind_text(stmt, 4, (reason as NSString).utf8String, -1, nil)
                sqlite3_bind_int64(stmt, 5, sizeBytes)
                sqlite3_step(stmt)
            }
        }
    }

    func fetchCleanupHistory(limit: Int = 150) -> [CleanupLogEntry] {
        queue.sync {
            guard let db = try? openConnection() else { return [] }
            defer { sqlite3_close(db) }
            var entries: [CleanupLogEntry] = []
            let sql = "SELECT id, filepath, trash_path, category, reason, size_bytes, cleaned_at FROM cleanup_log ORDER BY id DESC LIMIT ?;"
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_int(stmt, 1, Int32(limit))
                while sqlite3_step(stmt) == SQLITE_ROW {
                    entries.append(CleanupLogEntry(
                        id: sqlite3_column_int64(stmt, 0),
                        filepath: sqlite3_column_text(stmt, 1).map { String(cString: $0) } ?? "",
                        trashPath: sqlite3_column_text(stmt, 2).map { String(cString: $0) } ?? "",
                        category: sqlite3_column_text(stmt, 3).map { String(cString: $0) } ?? "",
                        reason: sqlite3_column_text(stmt, 4).map { String(cString: $0) } ?? "",
                        sizeBytes: sqlite3_column_int64(stmt, 5),
                        cleanedAt: sqlite3_column_text(stmt, 6).map { String(cString: $0) } ?? ""
                    ))
                }
            }
            return entries
        }
    }
}
