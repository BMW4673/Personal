import Foundation
import zlib

/// Minimal sandbox-safe ZIP central directory reader using Apple's system zlib
/// to extract OOXML text, headers, footers, notes, and core metadata from
/// .docx, .xlsx, and .pptx files without spawning subprocesses.
enum ZipOOXMLReader {
    private static let maxArchiveSize = 25 * 1024 * 1024
    private static let maxEntrySize = 8 * 1024 * 1024

    static func extractText(from url: URL) -> String {
        let ext = url.pathExtension.lowercased()
        guard ext == "xlsx" || ext == "pptx" || ext == "docx" else { return "" }
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: url.path),
              let size = attrs[.size] as? Int, size > 0, size <= maxArchiveSize,
              let archiveData = try? Data(contentsOf: url, options: .mappedIfSafe) else {
            return ""
        }

        let entries = parseCentralDirectory(archiveData)
        var sections: [String] = []

        // 1. Always extract core OOXML metadata (title, subject, author, keywords, description)
        if let metaEntry = entries["docProps/core.xml"],
           let metaData = decompressEntry(metaEntry, from: archiveData) {
            let metaText = extractCoreMetadata(metaData)
            if !metaText.isEmpty {
                sections.append("Document Metadata: \(metaText)")
            }
        }

        if ext == "pptx" {
            let allSlides = entries.keys
                .filter { $0.hasPrefix("ppt/slides/slide") && $0.hasSuffix(".xml") }
                .sorted { numericSlideOrder($0) < numericSlideOrder($1) }
            var selectedSlides = Array(allSlides.prefix(8))
            if let last = allSlides.last, !selectedSlides.contains(last) {
                selectedSlides.append(last)
            }
            var chunks: [String] = []
            for key in selectedSlides {
                if let entry = entries[key], let xmlData = decompressEntry(entry, from: archiveData) {
                    let t = extractXMLText(xmlData)
                    if !t.isEmpty { chunks.append(t) }
                }
            }
            let notes = entries.keys
                .filter { $0.hasPrefix("ppt/notesSlides/notesSlide") && $0.hasSuffix(".xml") }
                .sorted { numericSlideOrder($0) < numericSlideOrder($1) }
                .prefix(4)
            var noteChunks: [String] = []
            for key in notes {
                if let entry = entries[key], let xmlData = decompressEntry(entry, from: archiveData) {
                    let t = extractXMLText(xmlData, maxStrings: 120)
                    if !t.isEmpty { noteChunks.append(t) }
                }
            }
            if !chunks.isEmpty { sections.append(chunks.joined(separator: " ")) }
            if !noteChunks.isEmpty { sections.append("Slide Notes: \(noteChunks.joined(separator: " "))") }
        } else if ext == "xlsx" {
            if let entry = entries["xl/sharedStrings.xml"],
               let xmlData = decompressEntry(entry, from: archiveData) {
                let t = extractXMLText(xmlData, maxStrings: 400)
                if !t.isEmpty { sections.append(t) }
            }
            let sheets = entries.keys
                .filter { $0.hasPrefix("xl/worksheets/sheet") && $0.hasSuffix(".xml") }
                .sorted { numericSlideOrder($0) < numericSlideOrder($1) }
                .prefix(4)
            var hfChunks: [String] = []
            for key in sheets {
                if let entry = entries[key], let xmlData = decompressEntry(entry, from: archiveData) {
                    let hf = extractWorksheetHeadersFooters(xmlData)
                    if !hf.isEmpty { hfChunks.append(hf) }
                }
            }
            if !hfChunks.isEmpty { sections.append("Headers & Footers: \(hfChunks.joined(separator: " | "))") }
        } else if ext == "docx" {
            let hfKeys = entries.keys
                .filter { ($0.hasPrefix("word/header") || $0.hasPrefix("word/footer")) && $0.hasSuffix(".xml") }
                .sorted()
                .prefix(6)
            var hfChunks: [String] = []
            for key in hfKeys {
                if let entry = entries[key], let xmlData = decompressEntry(entry, from: archiveData) {
                    let t = extractXMLText(xmlData, maxStrings: 100)
                    if !t.isEmpty { hfChunks.append(t) }
                }
            }
            if !hfChunks.isEmpty {
                sections.append("Headers & Footers: \(hfChunks.joined(separator: " | "))")
            }
        }

        return sections.joined(separator: "\n")
    }

    static func extractCoreMetadata(_ xmlData: Data) -> String {
        let delegate = CoreMetadataXMLDelegate()
        let parser = XMLParser(data: xmlData)
        parser.delegate = delegate
        parser.parse()
        return delegate.fields.map { "\($0.label): \($0.value)" }.joined(separator: " | ")
    }

    static func extractWorksheetHeadersFooters(_ xmlData: Data) -> String {
        let delegate = WorksheetHeaderFooterDelegate()
        let parser = XMLParser(data: xmlData)
        parser.delegate = delegate
        parser.parse()
        return delegate.collected.joined(separator: " | ")
    }

    private struct ZipEntry {
        let compressionMethod: UInt16
        let compressedSize: UInt32
        let uncompressedSize: UInt32
        let localHeaderOffset: UInt32
    }

    private static func numericSlideOrder(_ name: String) -> Int {
        let digits = name.compactMap { $0.isNumber ? $0 : nil }
        return Int(String(digits)) ?? 0
    }

    private static func readUInt16(_ data: Data, at offset: Int) -> UInt16 {
        UInt16(data[offset]) | (UInt16(data[offset + 1]) << 8)
    }

    private static func readUInt32(_ data: Data, at offset: Int) -> UInt32 {
        UInt32(data[offset])
            | (UInt32(data[offset + 1]) << 8)
            | (UInt32(data[offset + 2]) << 16)
            | (UInt32(data[offset + 3]) << 24)
    }

    private static func parseCentralDirectory(_ data: Data) -> [String: ZipEntry] {
        guard data.count >= 22 else { return [:] }
        // Locate End of Central Directory signature 0x06054b50
        let minOffset = max(0, data.count - 65557)
        var eocdOffset: Int? = nil
        var idx = data.count - 22
        while idx >= minOffset {
            if data[idx] == 0x50 && data[idx + 1] == 0x4b && data[idx + 2] == 0x05 && data[idx + 3] == 0x06 {
                eocdOffset = idx
                break
            }
            idx -= 1
        }
        guard let eocd = eocdOffset else { return [:] }
        let cdOffset = Int(readUInt32(data, at: eocd + 16))
        let totalEntries = Int(readUInt16(data, at: eocd + 10))
        guard cdOffset >= 0, cdOffset < data.count else { return [:] }

        var result: [String: ZipEntry] = [:]
        var pos = cdOffset
        for _ in 0..<totalEntries {
            guard pos + 46 <= data.count, readUInt32(data, at: pos) == 0x02014b50 else { break }
            let method = readUInt16(data, at: pos + 10)
            let compSize = readUInt32(data, at: pos + 20)
            let uncompSize = readUInt32(data, at: pos + 24)
            let nameLen = Int(readUInt16(data, at: pos + 28))
            let extraLen = Int(readUInt16(data, at: pos + 30))
            let commentLen = Int(readUInt16(data, at: pos + 32))
            let localOffset = readUInt32(data, at: pos + 42)
            let nameStart = pos + 46
            guard nameStart + nameLen <= data.count else { break }
            if let name = String(data: data[nameStart..<(nameStart + nameLen)], encoding: .utf8) {
                result[name] = ZipEntry(
                    compressionMethod: method,
                    compressedSize: compSize,
                    uncompressedSize: uncompSize,
                    localHeaderOffset: localOffset
                )
            }
            pos = nameStart + nameLen + extraLen + commentLen
        }
        return result
    }

    private static func decompressEntry(_ entry: ZipEntry, from data: Data) -> Data? {
        let local = Int(entry.localHeaderOffset)
        guard local + 30 <= data.count, readUInt32(data, at: local) == 0x04034b50 else { return nil }
        let nameLen = Int(readUInt16(data, at: local + 26))
        let extraLen = Int(readUInt16(data, at: local + 28))
        let payloadStart = local + 30 + nameLen + extraLen
        let payloadEnd = payloadStart + Int(entry.compressedSize)
        guard payloadEnd <= data.count, Int(entry.uncompressedSize) <= maxEntrySize else { return nil }

        let slice = data[payloadStart..<payloadEnd]
        if entry.compressionMethod == 0 {
            return Data(slice)
        }
        guard entry.compressionMethod == 8, entry.uncompressedSize > 0 else { return nil }

        var stream = z_stream()
        var out = Data(count: Int(entry.uncompressedSize))
        let initStatus = inflateInit2_(&stream, -MAX_WBITS, ZLIB_VERSION, Int32(MemoryLayout<z_stream>.size))
        guard initStatus == Z_OK else { return nil }
        defer { inflateEnd(&stream) }

        var status: Int32 = Z_OK
        slice.withUnsafeBytes { inPtr in
            out.withUnsafeMutableBytes { outPtr in
                stream.next_in = UnsafeMutablePointer<Bytef>(mutating: inPtr.bindMemory(to: Bytef.self).baseAddress)
                stream.avail_in = uInt(slice.count)
                stream.next_out = outPtr.bindMemory(to: Bytef.self).baseAddress
                stream.avail_out = uInt(entry.uncompressedSize)
                status = inflate(&stream, Z_FINISH)
            }
        }
        guard status == Z_STREAM_END || status == Z_OK else { return nil }
        out.count = Int(stream.total_out)
        return out
    }

    private static func extractXMLText(_ xmlData: Data, maxStrings: Int = 800) -> String {
        let delegate = TextXMLParserDelegate(maxStrings: maxStrings)
        let parser = XMLParser(data: xmlData)
        parser.delegate = delegate
        parser.parse()
        return delegate.collected.joined(separator: " ")
    }

    private final class TextXMLParserDelegate: NSObject, XMLParserDelegate {
        private let maxStrings: Int
        var collected: [String] = []
        private var capturing = false
        private var current = ""

        init(maxStrings: Int) { self.maxStrings = maxStrings }

        func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?, qualifiedName qName: String?, attributes: [String: String] = [:]) {
            if elementName == "t" || elementName.hasSuffix(":t") {
                capturing = true
                current = ""
            }
        }

        func parser(_ parser: XMLParser, foundCharacters string: String) {
            if capturing { current.append(string) }
        }

        func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName qName: String?) {
            if capturing && (elementName == "t" || elementName.hasSuffix(":t")) {
                let trimmed = current.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty {
                    collected.append(trimmed)
                    if collected.count >= maxStrings {
                        parser.abortParsing()
                    }
                }
                capturing = false
            }
        }
    }

    private final class CoreMetadataXMLDelegate: NSObject, XMLParserDelegate {
        private static let labels: [String: String] = [
            "title": "Title",
            "subject": "Subject",
            "creator": "Author",
            "keywords": "Keywords",
            "description": "Description",
            "lastModifiedBy": "LastModifiedBy"
        ]
        var fields: [(label: String, value: String)] = []
        private var activeLabel: String? = nil
        private var buffer = ""

        func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?, qualifiedName qName: String?, attributes: [String: String] = [:]) {
            let local = elementName.split(separator: ":").last.map(String.init) ?? elementName
            if let label = Self.labels[local] {
                activeLabel = label
                buffer = ""
            }
        }

        func parser(_ parser: XMLParser, foundCharacters string: String) {
            if activeLabel != nil { buffer.append(string) }
        }

        func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName qName: String?) {
            let local = elementName.split(separator: ":").last.map(String.init) ?? elementName
            if let label = activeLabel, Self.labels[local] == label {
                let trimmed = buffer.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty {
                    fields.append((label, String(trimmed.prefix(180))))
                }
                activeLabel = nil
            }
        }
    }

    private final class WorksheetHeaderFooterDelegate: NSObject, XMLParserDelegate {
        private static let tags: Set<String> = ["oddHeader", "oddFooter", "firstHeader", "firstFooter"]
        var collected: [String] = []
        private var capturing = false
        private var buffer = ""

        func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?, qualifiedName qName: String?, attributes: [String: String] = [:]) {
            let local = elementName.split(separator: ":").last.map(String.init) ?? elementName
            if Self.tags.contains(local) {
                capturing = true
                buffer = ""
            }
        }

        func parser(_ parser: XMLParser, foundCharacters string: String) {
            if capturing { buffer.append(string) }
        }

        func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName qName: String?) {
            let local = elementName.split(separator: ":").last.map(String.init) ?? elementName
            if capturing && Self.tags.contains(local) {
                let trimmed = buffer.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty {
                    collected.append(String(trimmed.prefix(200)))
                }
                capturing = false
            }
        }
    }
}
