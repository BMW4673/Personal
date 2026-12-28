import SwiftUI
import AuthenticationServices

enum DashboardTab: String, CaseIterable, Identifiable {
    case overview = "Overview"
    case cleanup = "Clutter Cleanup"
    case documents = "Documents"
    case insights = "Insights"
    case archive = "Archive Vault"
    case taxonomy = "Tags"

    var id: String { rawValue }
    var icon: String {
        switch self {
        case .overview: return "gauge.with.dots.needle.33percent"
        case .cleanup: return "trash.slash"
        case .documents: return "doc.text.magnifyingglass"
        case .insights: return "sparkles.rectangle.stack"
        case .archive: return "archivebox"
        case .taxonomy: return "tag"
        }
    }
}

enum AppearancePreference: String, CaseIterable, Identifiable {
    case light = "Light"
    case system = "System"
    case dark = "Dark"

    var id: String { rawValue }
    var symbolName: String {
        switch self {
        case .light: return "sun.max.fill"
        case .system: return "circle.lefthalf.filled"
        case .dark: return "moon.fill"
        }
    }
    var colorScheme: ColorScheme? {
        switch self {
        case .system: return nil
        case .light: return .light
        case .dark: return .dark
        }
    }
    var nsAppearance: NSAppearance? {
        switch self {
        case .system: return nil
        case .light: return NSAppearance(named: .aqua)
        case .dark: return NSAppearance(named: .darkAqua)
        }
    }
}

struct DashboardView: View {
    @ObservedObject var vm: AppViewModel
    @ObservedObject var bookmarks: BookmarkManager
    @ObservedObject var account: AppleAccountManager
    @ObservedObject var schedule = ScheduleManager.shared
    @AppStorage("ELVate.FileBug.appearance") private var appearanceRaw: String = AppearancePreference.system.rawValue
    @Environment(\.openWindow) private var openWindow
    @State private var isScheduleExpanded: Bool = false
    @State private var isFoldersExpanded: Bool = false
    @State private var folderSliderValue: Double = 1
    @State private var newTagInput: String = ""
    @State private var focusedDocID: Int64? = nil
    @State private var selectedDocIDs: Set<Int64> = []
    @State private var inspectorNewTag: String = ""
    @State private var bulkTagInput: String = ""
    @State private var renameTargetTag: String? = nil
    @State private var renameDraft: String = ""
    @State private var selectedEntityName: String? = nil

    private var appearance: AppearancePreference {
        AppearancePreference(rawValue: appearanceRaw) ?? .system
    }

    var body: some View {
        NavigationSplitView {
            List(selection: $vm.selectedTab) {
                ForEach(DashboardTab.allCases) { tab in
                    Label(tab.rawValue, systemImage: tab.icon)
                        .tag(tab)
                }

                Divider()

                sidebarSectionHeader(
                    title: "Schedule",
                    systemImage: "calendar.badge.clock",
                    value: schedule.config.cadence.rawValue,
                    isExpanded: $isScheduleExpanded
                )

                if isScheduleExpanded {
                    compactScheduleView
                        .padding(.leading, 8)
                        .padding(.vertical, 4)
                }

                sidebarSectionHeader(
                    title: "Folders",
                    systemImage: "folder.badge.gearshape",
                    value: vm.organizationMode.title,
                    isExpanded: $isFoldersExpanded
                )

                if isFoldersExpanded {
                    compactFoldersView
                        .padding(.leading, 8)
                        .padding(.vertical, 4)
                }

                HStack {
                    Label("Appearance", systemImage: "circle.lefthalf.filled")
                    Spacer()
                    AppearanceThreeWaySwitch(selection: Binding(
                        get: { appearance },
                        set: { appearanceRaw = $0.rawValue }
                    ))
                }

                Toggle(isOn: Binding(
                    get: { vm.launchAtLogin },
                    set: { vm.toggleLaunchAtLogin($0) }
                )) {
                    Label("Launch at Login", systemImage: "power")
                }
                .toggleStyle(.switch)
                .controlSize(.mini)
            }
            .navigationSplitViewColumnWidth(min: 225, ideal: 245)
            .safeAreaInset(edge: .bottom) {
                VStack(alignment: .leading, spacing: 8) {
                    Divider()
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            Image(systemName: account.appleUserID != nil ? "person.crop.circle.badge.checkmark" : "apple.logo")
                                .foregroundStyle(account.appleUserID != nil ? .green : .primary)
                            Text(account.displayName ?? (account.appleUserID != nil ? "Apple ID Linked" : "Apple ID"))
                                .font(.caption.bold())
                                .lineLimit(1)
                        }
                        if let email = account.email {
                            Text(email)
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        Text(account.iCloudSignedIn ? "iCloud Account Active" : "iCloud Not Signed In")
                            .font(.caption2)
                            .foregroundStyle(account.iCloudSignedIn ? .blue : .orange)
                        Text(account.appStoreVerified)
                            .font(.caption2)
                            .foregroundStyle(.secondary)

                        if account.appleUserID != nil {
                            Button("Sign Out Apple ID") {
                                account.signOut()
                            }
                            .controlSize(.mini)
                        } else {
                            SignInWithAppleButton(.signIn) { request in
                                request.requestedScopes = [.fullName, .email]
                            } onCompletion: { result in
                                account.handleAuthorizationResult(result)
                            }
                            .signInWithAppleButtonStyle(.black)
                            .frame(height: 28)
                        }
                        if let err = account.authError {
                            Text(err).font(.caption2).foregroundStyle(.red).lineLimit(2)
                        }
                    }
                }
                .padding(12)
            }
        } detail: {
            VStack(spacing: 0) {
                headerBar
                Divider()

                if bookmarks.authorizedFolderURL == nil {
                    folderOnboardingView
                } else {
                    switch vm.selectedTab {
                    case .overview: overviewView
                    case .cleanup: cleanupView
                    case .documents: documentsView
                    case .insights: insightsView
                    case .archive: archiveView
                    case .taxonomy: taxonomyView
                    }
                }
            }
            .frame(minWidth: 740, minHeight: 540)
        }
        .preferredColorScheme(appearance.colorScheme)
        .onAppear {
            NSApp.appearance = appearance.nsAppearance
            folderSliderValue = Double(vm.organizationMode.rawValue)
        }
        .onChange(of: appearanceRaw) { _, _ in
            NSApp.appearance = appearance.nsAppearance
        }
        .onChange(of: vm.organizationMode) { _, newMode in
            folderSliderValue = Double(newMode.rawValue)
        }
    }

    // MARK: - Header

    @ViewBuilder
    private func sidebarSectionHeader(
        title: String,
        systemImage: String,
        value: String,
        isExpanded: Binding<Bool>
    ) -> some View {
        Button {
            withAnimation(.easeInOut(duration: 0.18)) {
                isExpanded.wrappedValue.toggle()
            }
        } label: {
            HStack {
                Label(title, systemImage: systemImage)
                Spacer()
                Text(value)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                Image(systemName: isExpanded.wrappedValue ? "chevron.down" : "chevron.right")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var compactScheduleView: some View {
        VStack(alignment: .leading, spacing: 6) {
            Picker("Cadence", selection: $schedule.config.cadence) {
                ForEach(ScheduleCadence.allCases) { c in
                    Text(c.rawValue).tag(c)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()

            if schedule.config.cadence != .off {
                Picker("Window", selection: $schedule.config.window) {
                    ForEach(ScheduleWindow.allCases) { w in
                        Text("\(w.rawValue) (\(w.shortLabel))").tag(w)
                    }
                }
                .labelsHidden()
                .controlSize(.small)

                if schedule.config.cadence == .weekly {
                    HStack(spacing: 3) {
                        ForEach([(1,"S"),(2,"M"),(3,"T"),(4,"W"),(5,"T"),(6,"F"),(7,"S")], id: \.0) { day, lbl in
                            let selected = schedule.config.weekdays.contains(day)
                            Button(lbl) {
                                if selected && schedule.config.weekdays.count > 1 {
                                    schedule.config.weekdays.remove(day)
                                } else {
                                    schedule.config.weekdays.insert(day)
                                }
                            }
                            .buttonStyle(.plain)
                            .font(.caption2.bold())
                            .frame(width: 22, height: 20)
                            .background(selected ? Color.blue : Color.secondary.opacity(0.15), in: RoundedRectangle(cornerRadius: 5))
                            .foregroundStyle(selected ? .white : .primary)
                        }
                    }
                } else if schedule.config.cadence == .monthly {
                    Stepper("Day \(schedule.config.monthDay)", value: $schedule.config.monthDay, in: 1...28)
                        .font(.caption)
                }

                if let next = schedule.nextRunAt {
                    Text("Next: \(next.formatted(date: .abbreviated, time: .shortened))")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private var compactFoldersView: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                if let folder = bookmarks.authorizedFolderURL {
                    Image(systemName: BookmarkManager.isICloudURL(folder) ? "icloud.fill" : "folder.fill")
                        .foregroundStyle(.blue)
                        .font(.caption)
                    Text(BookmarkManager.finderDisplayPath(for: folder))
                        .font(.caption.weight(.medium))
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .help(folder.path)
                } else {
                    Text("No folder selected")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button("Choose...") {
                    vm.chooseFolder()
                }
                .controlSize(.mini)
            }

            VStack(alignment: .leading, spacing: 5) {
                Picker("Folder Mode", selection: Binding(
                    get: { vm.organizationMode },
                    set: { vm.requestOrganizationMode($0) }
                )) {
                    Text("Tags Only").tag(FolderOrganizationMode.staticOnly)
                    Text("+ Smart Folders").tag(FolderOrganizationMode.hybrid)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .controlSize(.small)
                .disabled(vm.progress.isRunning)

                Text("iPhone & iPad Files don’t support .savedSearch Smart Folders. Physical folders are always preserved; use Tags Only for the cleanest mobile view.")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack(spacing: 6) {
                Button {
                    vm.backupFolderStructureNow()
                } label: {
                    Label("Backup Structure", systemImage: "square.and.arrow.down.on.square")
                }
                .controlSize(.mini)
                .disabled(vm.progress.isRunning || bookmarks.authorizedFolderURL == nil)
                .help("Save a structure-only snapshot of static folders so they can be recreated later (no file copies).")

                if let snap = vm.structureBackup {
                    Button {
                        vm.restoreStaticFoldersFromBackup()
                    } label: {
                        Label("Restore", systemImage: "arrow.uturn.backward.circle")
                    }
                    .controlSize(.mini)
                    .disabled(vm.progress.isRunning || bookmarks.authorizedFolderURL == nil)
                    .help("Recreate static folders from backup saved \(snap.createdAt.formatted(date: .abbreviated, time: .shortened)) (\(snap.files.count) files, \(snap.directories.count) folders).")
                }
            }
        }
    }

    private var headerBar: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                FileBugAnimatedIcon(isWorking: vm.progress.isRunning, size: 46)

                VStack(alignment: .leading, spacing: 2) {
                    Text("FileBug")
                        .font(.title2.bold())
                    HStack(spacing: 6) {
                        Circle()
                            .fill(vm.capabilities.available ? Color.green : Color.orange)
                            .frame(width: 8, height: 8)
                        Text(vm.capabilities.available
                             ? "Apple Intelligence Ready · macOS \(vm.capabilities.macOSVersion) · \(vm.capabilities.contextSize) ctx · Vision OCR"
                             : "Apple Intelligence Unavailable: \(vm.capabilities.unavailableReason ?? "Check Settings")")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }

                Spacer()

                Button("Preview Clutter") {
                    vm.selectedTab = .cleanup
                    vm.previewClutter()
                }
                .disabled(vm.progress.isRunning)

                Button {
                    vm.runCleanAndScan()
                } label: {
                    Label(vm.progress.isRunning ? "Running..." : "Clean & Scan", systemImage: "sparkles")
                }
                .buttonStyle(.borderedProminent)
                .disabled(vm.progress.isRunning)

                Button {
                    openWindow(id: "help")
                } label: {
                    Image(systemName: "questionmark.circle")
                        .font(.title3)
                }
                .buttonStyle(.borderless)
                .help("FileBug Help (⌘?)")
            }

            if vm.progress.isRunning {
                TimelineView(.periodic(from: .now, by: 1.0)) { context in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 8) {
                            Text(vm.progress.phase).font(.caption.bold())
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Spacer()
                            if vm.progress.total > 0 {
                                Text("\(vm.progress.current) / \(vm.progress.total)")
                                    .font(.caption.monospacedDigit())
                                if let eta = vm.progress.formattedCountdown(at: context.date) {
                                    Text("•  \(eta) left")
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(.secondary)
                                } else {
                                    Text("•  Estimating...")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                        ProgressView(
                            value: vm.progress.total > 0 ? Double(vm.progress.current) : 0,
                            total: vm.progress.total > 0 ? Double(vm.progress.total) : 1
                        )
                    }
                }
            } else if let banner = vm.statusBanner {
                Text(banner)
                    .font(.caption)
                    .foregroundStyle(.blue)
            }
        }
        .padding()
    }

    private var folderOnboardingView: some View {
        VStack(spacing: 16) {
            Spacer()
            Image(systemName: "icloud.and.arrow.up")
                .font(.system(size: 48))
                .foregroundStyle(.blue)
            Text("Authorize Your iCloud Drive Folder")
                .font(.title2.bold())
            Text("To keep your Mac App Store sandbox secure, choose your iCloud Drive (or target documents folder) once. FileBug will remember your permission across launches.")
                .multilineTextAlignment(.center)
                .foregroundStyle(.secondary)
                .frame(maxWidth: 440)
            Button("Select iCloud Drive Folder...") {
                vm.chooseFolder()
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            Spacer()
        }
        .padding()
    }

    // MARK: - Tabs

    private var overviewView: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(spacing: 12) {
                    Button {
                        vm.selectedTagFilter = nil
                        vm.documentStatusFilter = "processed"
                        vm.selectedTab = .documents
                    } label: {
                        statCard("Processed", count: vm.files.filter { $0.status == "processed" }.count, color: .blue)
                    }
                    .buttonStyle(.plain)

                    Button {
                        vm.selectedTab = .cleanup
                    } label: {
                        statCard("Clutter Cleaned", count: vm.cleanupHistory.count, color: .orange)
                    }
                    .buttonStyle(.plain)

                    Button {
                        vm.openUntaggedDocuments()
                    } label: {
                        statCard("Untagged / Review", count: vm.files.filter { $0.status == "untaggable" || ($0.status != "ignored" && $0.archivePath == nil && $0.tags.isEmpty) }.count, color: .red)
                    }
                    .buttonStyle(.plain)

                    Button {
                        vm.selectedTab = .archive
                    } label: {
                        statCard("Archived", count: vm.archivedItems.count, color: .purple)
                    }
                    .buttonStyle(.plain)
                }

                GroupBox("Tag Distribution (click a tag to review its documents)") {
                    if vm.tagStats.isEmpty {
                        Text("No tagged files indexed yet. Run Clean & Scan to begin.")
                            .foregroundStyle(.secondary)
                            .padding()
                            .frame(maxWidth: .infinity)
                    } else {
                        Table(vm.tagStats) {
                            TableColumn("Tag") { stat in
                                Button {
                                    vm.openDocumentsForTag(stat.name)
                                } label: {
                                    HStack(spacing: 6) {
                                        Image(systemName: "tag.fill")
                                            .font(.caption2)
                                            .foregroundStyle(.blue)
                                        Text(stat.name)
                                            .fontWeight(.medium)
                                    }
                                }
                                .buttonStyle(.plain)
                            }
                            TableColumn("Files") { Text("\($0.count)").monospacedDigit() }
                            TableColumn("Avg Age") { Text(String(format: "%.1fy", $0.avgAgeDays / 365.0)).monospacedDigit() }
                            TableColumn("") { stat in
                                Button("Review") {
                                    vm.openDocumentsForTag(stat.name)
                                }
                                .controlSize(.small)
                            }
                        }
                        .frame(minHeight: 280)
                    }
                }

                if !vm.suggestedTags.isEmpty {
                    GroupBox("Suggested Tags Discovered (\(vm.suggestedTags.count))") {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                ForEach(vm.suggestedTags.prefix(12), id: \.self) { sug in
                                    let matches = vm.suggestedMatchCounts[sug] ?? 0
                                    HStack(spacing: 6) {
                                        Button {
                                            vm.openDocumentsSearch(sug)
                                        } label: {
                                            Text(matches > 0 ? "\(sug) (\(matches))" : sug)
                                                .font(.caption.weight(.medium))
                                        }
                                        .buttonStyle(.plain)
                                        Button {
                                            vm.approveTag(sug, applyToMatches: true)
                                        } label: {
                                            Image(systemName: "plus.circle.fill")
                                                .foregroundStyle(.blue)
                                        }
                                        .buttonStyle(.plain)
                                        .help("Approve '\(sug)' and apply to \(matches) matching file(s)")
                                    }
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 5)
                                    .background(Color.blue.opacity(0.08), in: Capsule())
                                }
                            }
                            .padding(.vertical, 4)
                        }
                    }
                }
            }
            .padding()
        }
    }

    private func statCard(_ title: String, count: Int, color: Color, suffix: String = "") -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title.uppercased())
                .font(.caption.bold())
                .foregroundStyle(color)
            Text("\(count)\(suffix)")
                .font(.system(size: 28, weight: .bold, design: .rounded))
        }
        .padding()
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(color.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
    }

    private var cleanupView: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("0 KB Files, Empty Folders & Junk")
                    .font(.headline)
                Spacer()
                Button("Dry Run Preview") { vm.previewClutter() }
                Button("Move Clutter to Trash") { vm.executeClutterCleanup() }
                    .buttonStyle(.borderedProminent)
                    .tint(.orange)
            }

            if let report = vm.cleanupPreview {
                Text("\(report.dryRun ? "Preview" : "Cleaned"): \(report.items.count) item(s) — 0KB: \(report.zeroByteCount), Empty Folders: \(report.emptyDirCount), Junk: \(report.junkCount), Legacy: \(report.filebugClutterCount)")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)

                List(report.items) { item in
                    HStack {
                        VStack(alignment: .leading) {
                            Text(item.path).font(.body.monospaced()).lineLimit(1).truncationMode(.middle)
                            Text(item.reason).font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Text(item.category.rawValue)
                            .font(.caption.bold())
                            .padding(.horizontal, 8).padding(.vertical, 3)
                            .background(Color.orange.opacity(0.15), in: Capsule())
                        Button {
                            vm.revealInFinder(item.path)
                        } label: {
                            Image(systemName: "magnifyingglass")
                        }
                        .buttonStyle(.borderless)
                    }
                }
            } else {
                List(vm.cleanupHistory) { entry in
                    HStack {
                        VStack(alignment: .leading) {
                            Text(entry.filepath).font(.body.monospaced()).lineLimit(1).truncationMode(.middle)
                            Text("\(entry.reason) · \(entry.cleanedAt)").font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Text(entry.category).font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
        }
        .padding()
    }

    private var filteredDocuments: [IndexedFileRecord] {
        let query = vm.documentSearchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return vm.files.filter { rec in
            // Status filter
            if vm.documentStatusFilter != "all" {
                if vm.documentStatusFilter == "untaggable" {
                    if !(rec.status == "untaggable" || (rec.status != "ignored" && rec.archivePath == nil && rec.tags.isEmpty)) {
                        return false
                    }
                } else if rec.status != vm.documentStatusFilter {
                    return false
                }
            } else if rec.archivePath != nil {
                return false
            }

            // Tag filter
            if let tagFilter = vm.selectedTagFilter {
                if tagFilter == "__untagged__" {
                    if !rec.tags.isEmpty || rec.status == "ignored" { return false }
                } else if !rec.tags.contains(where: { $0.caseInsensitiveCompare(tagFilter) == .orderedSame }) {
                    return false
                }
            }

            // Free-text search across filename, full path, purpose, and tags
            if !query.isEmpty {
                let haystack = "\(rec.filename) \(rec.filepath) \(rec.purpose) \(rec.tags.joined(separator: " "))".lowercased()
                let tokens = query.split(separator: " ").map(String.init)
                let spacedHit = haystack.replacingOccurrences(of: "_", with: " ").replacingOccurrences(of: "-", with: " ")
                if !tokens.allSatisfy({ spacedHit.contains($0) || haystack.contains($0) }) {
                    return false
                }
            }
            return true
        }
    }

    private var documentsView: some View {
        let filtered = filteredDocuments
        let activeDoc = filtered.first(where: { $0.id == focusedDocID }) ?? filtered.first
        let selectedRecords = filtered.filter { selectedDocIDs.contains($0.id) }

        return VStack(spacing: 0) {
            // Search & Filter Toolbar
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    HStack(spacing: 6) {
                        Image(systemName: "magnifyingglass")
                            .foregroundStyle(.secondary)
                        TextField("Search filename, folder, summary, or tag (e.g. Lumen, Resume, Business Development)...", text: $vm.documentSearchQuery)
                            .textFieldStyle(.plain)
                        if !vm.documentSearchQuery.isEmpty {
                            Button {
                                vm.documentSearchQuery = ""
                            } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .foregroundStyle(.secondary)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .background(Color.secondary.opacity(0.10), in: RoundedRectangle(cornerRadius: 8))

                    Menu {
                        Button("All Tags") { vm.selectedTagFilter = nil }
                        Button("Untagged Only") { vm.selectedTagFilter = "__untagged__" }
                        Divider()
                        ForEach(vm.approvedTags, id: \.self) { tag in
                            Button("\(tag) (\(vm.tagCounts[tag] ?? 0))") {
                                vm.selectedTagFilter = tag
                            }
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "tag")
                            Text(vm.selectedTagFilter == "__untagged__" ? "Untagged" : (vm.selectedTagFilter ?? "All Tags"))
                                .lineLimit(1)
                        }
                    }
                    .frame(minWidth: 120)

                    Picker("Status", selection: $vm.documentStatusFilter) {
                        Text("All").tag("all")
                        Text("Processed").tag("processed")
                        Text("Untagged").tag("untaggable")
                        Text("Ignored").tag("ignored")
                    }
                    .pickerStyle(.segmented)
                    .frame(maxWidth: 270)
                }

                // Batch & Active Filter Row
                HStack(spacing: 8) {
                    Text("\(filtered.count) document(s)")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)

                    if let tf = vm.selectedTagFilter {
                        HStack(spacing: 4) {
                            Text(tf == "__untagged__" ? "Tag: Untagged" : "Tag: \(tf)")
                                .font(.caption2.bold())
                            Button { vm.selectedTagFilter = nil } label: {
                                Image(systemName: "xmark")
                                    .font(.caption2)
                            }
                            .buttonStyle(.plain)
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2)
                        .background(Color.blue.opacity(0.14), in: Capsule())
                        .foregroundStyle(.blue)
                    }

                    if !filtered.isEmpty {
                        Button(selectedRecords.count == filtered.count ? "Clear Selection" : "Select All (\(filtered.count))") {
                            if selectedRecords.count == filtered.count {
                                selectedDocIDs.removeAll()
                            } else {
                                selectedDocIDs = Set(filtered.map(\.id))
                            }
                        }
                        .controlSize(.mini)
                    }

                    let trimmedQuery = vm.documentSearchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !trimmedQuery.isEmpty,
                       !filtered.isEmpty,
                       let sugTag = AppleIntelligenceService.toPascalTag(trimmedQuery) {
                        Button("Tag \(filtered.count) as '\(sugTag)'") {
                            vm.addTag(sugTag, to: filtered)
                        }
                        .controlSize(.mini)
                        .buttonStyle(.bordered)
                    }

                    Spacer()

                    if !selectedRecords.isEmpty {
                        HStack(spacing: 4) {
                            TextField("Bulk tag...", text: $bulkTagInput)
                                .textFieldStyle(.roundedBorder)
                                .controlSize(.mini)
                                .frame(width: 110)
                            Button("Apply (\(selectedRecords.count))") {
                                vm.addTag(bulkTagInput, to: selectedRecords)
                                bulkTagInput = ""
                            }
                            .controlSize(.mini)
                            .buttonStyle(.borderedProminent)
                            .disabled(bulkTagInput.trimmingCharacters(in: .whitespaces).isEmpty)

                            Button("Re-tag (\(selectedRecords.count))") {
                                vm.retagFiles(selectedRecords)
                            }
                            .controlSize(.mini)
                            .disabled(vm.progress.isRunning)
                        }
                    } else if !filtered.isEmpty {
                        Button("Move Tagged") {
                            vm.moveAllTaggedFilesToFolder()
                        }
                        .controlSize(.mini)
                        .disabled(vm.progress.isRunning)
                        .help("Move all tagged files into the 'Tagged Files' folder, leaving untaggable files, folders, and Smart Folders in the master folder.")

                        Button("Re-tag Shown (\(filtered.count))") {
                            vm.retagFiles(filtered)
                        }
                        .controlSize(.mini)
                        .disabled(vm.progress.isRunning)
                    }
                }
            }
            .padding(.horizontal)
            .padding(.vertical, 10)

            Divider()

            // Split List + Inspector
            HSplitView {
                List(filtered) { rec in
                    let isFocused = (activeDoc?.id == rec.id)
                    let isChecked = selectedDocIDs.contains(rec.id)
                    HStack(alignment: .top, spacing: 8) {
                        Button {
                            if isChecked {
                                selectedDocIDs.remove(rec.id)
                            } else {
                                selectedDocIDs.insert(rec.id)
                            }
                        } label: {
                            Image(systemName: isChecked ? "checkmark.circle.fill" : "circle")
                                .foregroundStyle(isChecked ? .blue : .secondary)
                        }
                        .buttonStyle(.plain)
                        .padding(.top, 2)

                        VStack(alignment: .leading, spacing: 3) {
                            HStack(spacing: 6) {
                                Text(rec.filename)
                                    .font(.subheadline.weight(.semibold))
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                                Spacer()
                                if rec.tags.isEmpty && rec.status != "ignored" {
                                    Text("UNTAGGED")
                                        .font(.system(size: 9, weight: .bold))
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1)
                                        .background(Color.orange.opacity(0.18), in: Capsule())
                                        .foregroundStyle(.orange)
                                }
                            }

                            Text(vm.relativeDisplayPath(for: rec.filepath))
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                                .truncationMode(.middle)

                            if !rec.tags.isEmpty {
                                HStack(spacing: 4) {
                                    ForEach(rec.tags, id: \.self) { tag in
                                        Text(tag)
                                            .font(.caption2.weight(.medium))
                                            .padding(.horizontal, 6)
                                            .padding(.vertical, 1)
                                            .background(Color.blue.opacity(0.12), in: Capsule())
                                            .foregroundStyle(.blue)
                                            .onTapGesture {
                                                vm.selectedTagFilter = tag
                                            }
                                    }
                                }
                            }
                        }
                    }
                    .padding(.vertical, 4)
                    .padding(.horizontal, 6)
                    .background(isFocused ? Color.accentColor.opacity(0.12) : Color.clear, in: RoundedRectangle(cornerRadius: 6))
                    .contentShape(Rectangle())
                    .onTapGesture {
                        focusedDocID = rec.id
                    }
                }
                .frame(minWidth: 330)

                // Right Document Review Inspector
                if let doc = activeDoc {
                    documentInspector(doc)
                        .frame(minWidth: 270, idealWidth: 310, maxWidth: 380)
                } else {
                    VStack(spacing: 8) {
                        Image(systemName: "doc.text.magnifyingglass")
                            .font(.largeTitle)
                            .foregroundStyle(.secondary)
                        Text("No matching documents")
                            .foregroundStyle(.secondary)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .frame(minWidth: 270)
                }
            }
        }
    }

    @ViewBuilder
    private func documentInspector(_ doc: IndexedFileRecord) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(doc.filename)
                        .font(.headline)
                        .textSelection(.enabled)
                    Text(vm.relativeDisplayPath(for: doc.filepath))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                    HStack(spacing: 8) {
                        Text("Status: \(doc.status.capitalized)")
                        Text("·")
                        Text("Age: \(doc.ageDays)d")
                        if let grade = doc.readingGrade, doc.wordCount > 0 {
                            Text("·")
                            Text(String(format: "Grade %.1f", grade))
                        }
                    }
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    if doc.tags.contains(where: { AppleIntelligenceService.normalizeTagKey($0) == "aigenerated" }) {
                        Label("AI-Generated · excluded from style heuristics", systemImage: "wand.and.stars")
                            .font(.caption2.bold())
                            .padding(.horizontal, 7)
                            .padding(.vertical, 3)
                            .background(Color.orange.opacity(0.14), in: Capsule())
                            .foregroundStyle(.orange)
                    } else if let tone = doc.toneLabel, !tone.isEmpty, doc.wordCount > 0 {
                        Text("Style: \(tone) · \(doc.wordCount) words")
                            .font(.caption2)
                            .foregroundStyle(.blue)
                    }
                }

                HStack(spacing: 6) {
                    Button("Open") { vm.openFile(doc.filepath) }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                    Button("Reveal") { vm.revealInFinder(doc.filepath) }
                        .controlSize(.small)
                    Button("Re-tag") { vm.retagFiles([doc]) }
                        .controlSize(.small)
                        .disabled(vm.progress.isRunning)
                }

                Divider()

                VStack(alignment: .leading, spacing: 4) {
                    Text("Summary")
                        .font(.caption.bold())
                        .foregroundStyle(.secondary)
                    Text(doc.purpose.isEmpty ? "No summary recorded yet. Click Re-tag to analyze with Apple Intelligence." : doc.purpose)
                        .font(.callout)
                        .textSelection(.enabled)
                }

                Divider()

                VStack(alignment: .leading, spacing: 8) {
                    Text("Assigned Tags")
                        .font(.caption.bold())
                        .foregroundStyle(.secondary)

                    if doc.tags.isEmpty {
                        Text("No tags assigned.")
                            .font(.caption)
                            .foregroundStyle(.orange)
                    } else {
                        FlowChipLayout(spacing: 6) {
                            ForEach(doc.tags, id: \.self) { tag in
                                HStack(spacing: 4) {
                                    Text(tag)
                                        .font(.caption.weight(.medium))
                                    Button {
                                        vm.removeTag(tag, from: doc)
                                    } label: {
                                        Image(systemName: "xmark")
                                            .font(.system(size: 8, weight: .bold))
                                    }
                                    .buttonStyle(.plain)
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 4)
                                .background(Color.blue.opacity(0.14), in: Capsule())
                                .foregroundStyle(.blue)
                            }
                        }
                    }

                    HStack(spacing: 6) {
                        TextField("Add tag (e.g. Lumen, Resume)", text: $inspectorNewTag)
                            .textFieldStyle(.roundedBorder)
                            .controlSize(.small)
                            .onSubmit {
                                vm.addTag(inspectorNewTag, to: doc)
                                inspectorNewTag = ""
                            }
                        Button("Add") {
                            vm.addTag(inspectorNewTag, to: doc)
                            inspectorNewTag = ""
                        }
                        .controlSize(.small)
                        .disabled(inspectorNewTag.trimmingCharacters(in: .whitespaces).isEmpty)
                    }

                    let suggestions = vm.suggestedTagsForRecord(doc)
                    if !suggestions.isEmpty {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Detected Suggestions")
                                .font(.caption2.bold())
                                .foregroundStyle(.secondary)
                            FlowChipLayout(spacing: 5) {
                                ForEach(suggestions, id: \.self) { sug in
                                    Button {
                                        vm.addTag(sug, to: doc)
                                    } label: {
                                        Label(sug, systemImage: "plus")
                                            .font(.caption2)
                                    }
                                    .buttonStyle(.bordered)
                                    .controlSize(.mini)
                                }
                            }
                        }
                    }

                    let quickApproved = vm.approvedTags.filter { tag in
                        !doc.tags.contains(where: { $0.caseInsensitiveCompare(tag) == .orderedSame })
                    }.prefix(10)
                    if !quickApproved.isEmpty {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Quick Add Approved Tag")
                                .font(.caption2.bold())
                                .foregroundStyle(.secondary)
                            FlowChipLayout(spacing: 5) {
                                ForEach(Array(quickApproved), id: \.self) { tag in
                                    Button("+ \(tag)") {
                                        vm.addTag(tag, to: doc)
                                    }
                                    .buttonStyle(.plain)
                                    .font(.caption2)
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 3)
                                    .background(Color.secondary.opacity(0.12), in: Capsule())
                                }
                            }
                        }
                    }
                }

                Divider()

                HStack(spacing: 8) {
                    if doc.status != "ignored" {
                        Button("Ignore") { vm.ignoreFile(doc) }
                            .controlSize(.small)
                    }
                    Button("Move to Trash", role: .destructive) { vm.trashFile(doc) }
                        .controlSize(.small)
                }
            }
            .padding()
        }
    }

    private var insightsView: some View {
        let m = vm.libraryMetrics
        return ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(alignment: .center) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Library Insights")
                            .font(.title3.bold())
                        Label("100% On-Device · Analyzed locally from indexed summaries and tags", systemImage: "lock.shield")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button {
                        vm.generateInsights()
                    } label: {
                        Label(
                            vm.isGeneratingInsights ? "Analyzing..." : (vm.aiInsights == nil ? "Generate AI Insights" : "Refresh AI Insights"),
                            systemImage: "sparkles"
                        )
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(vm.isGeneratingInsights || m.totalActive == 0)
                }

                // Single-source-of-truth KPI strip
                HStack(spacing: 12) {
                    statCard("Coverage", count: Int(m.coveragePercent.rounded()), color: .blue, suffix: "%")
                    statCard("In Tagged Files", count: m.inTaggedFilesCount, color: .green)
                    statCard("Outside Folder", count: m.outsideTaggedFilesCount, color: .orange)
                    statCard("Untagged", count: m.untaggedCount, color: .red)
                }

                // #6 Private "Ask Your Archive" (100% On-Device)
                GroupBox("Ask Your Archive (100% On-Device Recall)") {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack(spacing: 8) {
                            Image(systemName: "magnifyingglass.circle.fill")
                                .foregroundStyle(.blue)
                            TextField("Ask anything about your files (e.g. 'Last Fidelity statement?', 'Everything about Lumen', 'Which resume mentions partnerships?')", text: $vm.archiveQuestion)
                                .textFieldStyle(.roundedBorder)
                                .onSubmit { vm.askYourArchive() }
                            Button(vm.isAskingArchive ? "Searching..." : "Ask") {
                                vm.askYourArchive()
                            }
                            .buttonStyle(.borderedProminent)
                            .disabled(vm.isAskingArchive || vm.archiveQuestion.trimmingCharacters(in: .whitespaces).isEmpty)
                        }
                        if let answer = vm.archiveAnswer {
                            Text(answer)
                                .font(.callout)
                                .textSelection(.enabled)
                                .padding(8)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(Color.blue.opacity(0.06), in: RoundedRectangle(cornerRadius: 8))

                            if !vm.archiveAnswerRecords.isEmpty {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text("Matched Documents (\(vm.archiveAnswerRecords.count))")
                                        .font(.caption2.bold())
                                        .foregroundStyle(.secondary)
                                    ForEach(vm.archiveAnswerRecords.prefix(6)) { rec in
                                        HStack(spacing: 8) {
                                            Text(rec.filename)
                                                .font(.caption.weight(.medium))
                                                .lineLimit(1)
                                            if !rec.tags.isEmpty {
                                                Text(rec.tags.joined(separator: ", "))
                                                    .font(.caption2)
                                                    .foregroundStyle(.blue)
                                                    .lineLimit(1)
                                            }
                                            Spacer()
                                            Button("Open") { vm.openFile(rec.filepath) }
                                                .controlSize(.mini)
                                            Button("Reveal") { vm.revealInFinder(rec.filepath) }
                                                .controlSize(.mini)
                                        }
                                    }
                                }
                            }
                        }
                    }
                    .padding(6)
                }

                // #4 Entity Timeline (End-of-Year Dossier)
                GroupBox("Entity Timeline (Everything About X)") {
                    if vm.entityTimelines.isEmpty {
                        Text("No organization or project tags indexed yet. Tag files with names like Lumen, Armada, or Fidelity to build chronological timelines.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .padding(6)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    } else {
                        let activeEntity = vm.entityTimelines.first(where: { $0.entity == selectedEntityName }) ?? vm.entityTimelines.first
                        VStack(alignment: .leading, spacing: 10) {
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 6) {
                                    ForEach(vm.entityTimelines.prefix(15)) { entry in
                                        let isSelected = (activeEntity?.entity == entry.entity)
                                        Button {
                                            selectedEntityName = entry.entity
                                        } label: {
                                            HStack(spacing: 5) {
                                                Text(entry.entity)
                                                    .font(.caption.weight(.semibold))
                                                Text("\(entry.records.count)")
                                                    .font(.caption2.monospacedDigit())
                                                    .opacity(0.8)
                                            }
                                            .padding(.horizontal, 10)
                                            .padding(.vertical, 5)
                                            .background(isSelected ? Color.blue : Color.secondary.opacity(0.14), in: Capsule())
                                            .foregroundStyle(isSelected ? .white : .primary)
                                        }
                                        .buttonStyle(.plain)
                                    }
                                }
                            }

                            if let entry = activeEntity {
                                HStack {
                                    Text("\(entry.entity) · \(entry.records.count) doc(s) · \(entry.yearSpanLabel)")
                                        .font(.caption.bold())
                                    if !entry.documentTypes.isEmpty {
                                        Text("(\(entry.documentTypes.joined(separator: " → ")))")
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    Button("View All in Documents") {
                                        vm.openDocumentsForTag(entry.entity)
                                    }
                                    .controlSize(.mini)
                                }
                                Divider()
                                ForEach(entry.records.prefix(8)) { rec in
                                    HStack(spacing: 8) {
                                        Text(rec.ageDays < 30 ? "\(rec.ageDays)d" : String(format: "%.1fy", Double(rec.ageDays) / 365.0))
                                            .font(.caption2.monospacedDigit())
                                            .foregroundStyle(.secondary)
                                            .frame(width: 40, alignment: .leading)
                                        VStack(alignment: .leading, spacing: 1) {
                                            Text(rec.filename)
                                                .font(.caption.weight(.medium))
                                                .lineLimit(1)
                                            if !rec.purpose.isEmpty {
                                                Text(rec.purpose)
                                                    .font(.caption2)
                                                    .foregroundStyle(.secondary)
                                                    .lineLimit(1)
                                            }
                                        }
                                        Spacer()
                                        Button("Open") { vm.openFile(rec.filepath) }
                                            .controlSize(.mini)
                                    }
                                }
                            }
                        }
                        .padding(6)
                    }
                }

                // #5 Lifecycle, Expiration & Retention Advisor
                GroupBox("Lifecycle, Expiration & Retention Advisor") {
                    if vm.lifecycleAlerts.isEmpty {
                        Label("No stale drafts, retention items, renewal flags, or missing paired documents detected.", systemImage: "checkmark.seal.fill")
                            .font(.caption)
                            .foregroundStyle(.green)
                            .padding(6)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    } else {
                        VStack(alignment: .leading, spacing: 8) {
                            ForEach(vm.lifecycleAlerts) { alert in
                                HStack(alignment: .top, spacing: 8) {
                                    Text(alert.category.uppercased())
                                        .font(.system(size: 9, weight: .bold))
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 2)
                                        .background((alert.severity == "warning" ? Color.orange : Color.blue).opacity(0.16), in: Capsule())
                                        .foregroundStyle(alert.severity == "warning" ? .orange : .blue)
                                        .frame(width: 72)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(alert.title)
                                            .font(.caption.bold())
                                        Text(alert.detail)
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    if let tag = alert.filterTag {
                                        Button("Review") { vm.openDocumentsForTag(tag) }
                                            .controlSize(.mini)
                                    } else if let firstPath = alert.filepaths.first {
                                        Button("Reveal") { vm.revealInFinder(firstPath) }
                                            .controlSize(.mini)
                                    }
                                }
                            }
                        }
                        .padding(6)
                    }
                }

                // On-Device AI Synthesis
                GroupBox("On-Device Profile, Writing Style & Recommendations") {
                    if let ai = vm.aiInsights {
                        VStack(alignment: .leading, spacing: 12) {
                            Text(ai.profileSummary)
                                .font(.callout)
                                .textSelection(.enabled)

                            Divider()

                            HStack(alignment: .top, spacing: 20) {
                                VStack(alignment: .leading, spacing: 6) {
                                    Label("Writing Style & Habits", systemImage: "pencil.and.outline")
                                        .font(.caption.bold())
                                        .foregroundStyle(.secondary)
                                    ForEach(ai.writingStyleNotes, id: \.self) { note in
                                        Text("• \(note)")
                                            .font(.caption)
                                            .textSelection(.enabled)
                                    }
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)

                                VStack(alignment: .leading, spacing: 6) {
                                    Label("Key Strengths & Themes", systemImage: "star")
                                        .font(.caption.bold())
                                        .foregroundStyle(.secondary)
                                    ForEach(ai.keyStrengths, id: \.self) { item in
                                        Text("• \(item)")
                                            .font(.caption)
                                            .textSelection(.enabled)
                                    }
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                            }

                            Divider()

                            VStack(alignment: .leading, spacing: 6) {
                                Label("Recommended Actions", systemImage: "checkmark.circle")
                                    .font(.caption.bold())
                                    .foregroundStyle(.blue)
                                ForEach(ai.recommendations, id: \.self) { rec in
                                    Text("• \(rec)")
                                        .font(.caption)
                                        .textSelection(.enabled)
                                }
                            }
                        }
                        .padding(6)
                    } else {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("Click **Generate AI Insights** to run on-device Apple Intelligence across your indexed summaries and tags to surface roles, writing-style patterns, recurring themes, and actionable recommendations.")
                                .font(.callout)
                                .foregroundStyle(.secondary)
                        }
                        .padding(8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }

                // Readability, Grade Level & Characteristic Tone
                GroupBox("Writing Style, Readability & Grade Level") {
                    if let avgGrade = m.avgReadingGrade, let avgEase = m.avgReadingEase, m.analyzedStyleDocCount > 0 {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack(spacing: 12) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("AVG GRADE LEVEL")
                                        .font(.caption2.bold())
                                        .foregroundStyle(.secondary)
                                    Text(String(format: "Grade %.1f", avgGrade))
                                        .font(.title3.bold())
                                }
                                Divider().frame(height: 30)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("READING EASE")
                                        .font(.caption2.bold())
                                        .foregroundStyle(.secondary)
                                    Text(String(format: "%.0f / 100", avgEase))
                                        .font(.title3.bold())
                                }
                                Divider().frame(height: 30)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("ANALYZED")
                                        .font(.caption2.bold())
                                        .foregroundStyle(.secondary)
                                    Text("\(m.analyzedStyleDocCount) docs · \(m.totalAnalyzedWords) words")
                                        .font(.subheadline.bold())
                                }
                                if m.aiGeneratedExcludedCount > 0 {
                                    Spacer()
                                    Button {
                                        vm.openDocumentsForTag("AIGenerated")
                                    } label: {
                                        Label("\(m.aiGeneratedExcludedCount) AI-generated excluded", systemImage: "wand.and.stars")
                                            .font(.caption2.bold())
                                    }
                                    .controlSize(.mini)
                                    .buttonStyle(.bordered)
                                    .tint(.orange)
                                }
                            }
                            if !m.toneBreakdown.isEmpty {
                                FlowChipLayout(spacing: 6) {
                                    ForEach(m.toneBreakdown, id: \.tone) { entry in
                                        Text("\(entry.tone): \(entry.count)")
                                            .font(.caption2.weight(.medium))
                                            .padding(.horizontal, 8)
                                            .padding(.vertical, 3)
                                            .background(Color.purple.opacity(0.12), in: Capsule())
                                            .foregroundStyle(.purple)
                                    }
                                }
                            }
                        }
                        .padding(6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    } else {
                        Text("No readability or tone metrics recorded yet. Run **Clean & Scan** or **Documents → Re-tag Shown** to compute Flesch-Kincaid grade level, reading ease, and characteristic tone locally on-device.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .padding(6)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }

                // Orthogonal Tag Taxonomy Breakdown
                GroupBox("Orthogonal Tag Taxonomy (Who / Org · Domain · Type)") {
                    HStack(alignment: .top, spacing: 12) {
                        ForEach(TagDimension.allCases) { dim in
                            let tags = m.dimensionTags[dim] ?? []
                            let assignedCount = m.dimensionCounts[dim] ?? 0
                            VStack(alignment: .leading, spacing: 6) {
                                HStack {
                                    Label(dim.rawValue, systemImage: dim.systemImage)
                                        .font(.caption.bold())
                                    Spacer()
                                    Text("\(assignedCount)")
                                        .font(.caption.monospacedDigit().bold())
                                        .foregroundStyle(.blue)
                                }
                                Text("\(tags.count) approved tag(s)")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                                FlowChipLayout(spacing: 4) {
                                    ForEach(tags.prefix(12), id: \.self) { tag in
                                        Button(tag) {
                                            vm.openDocumentsForTag(tag)
                                        }
                                        .buttonStyle(.plain)
                                        .font(.caption2)
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 2)
                                        .background(Color.secondary.opacity(0.12), in: Capsule())
                                    }
                                }
                            }
                            .padding(10)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Color.secondary.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
                        }
                    }
                    .padding(4)
                }

                // Format Mix & Style Signals + Health Audit
                HStack(alignment: .top, spacing: 12) {
                    GroupBox("Document Mix & Style Signals") {
                        VStack(alignment: .leading, spacing: 8) {
                            if !m.extensionStats.isEmpty {
                                FlowChipLayout(spacing: 6) {
                                    ForEach(m.extensionStats) { stat in
                                        Text("\(stat.ext): \(stat.count)")
                                            .font(.caption2.monospacedDigit().weight(.medium))
                                            .padding(.horizontal, 8)
                                            .padding(.vertical, 3)
                                            .background(Color.blue.opacity(0.10), in: Capsule())
                                            .foregroundStyle(.blue)
                                    }
                                }
                            }
                            ForEach(m.styleSignals, id: \.self) { sig in
                                Text("• \(sig)")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .padding(6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }

                    GroupBox("Tag Health & Hygiene") {
                        VStack(alignment: .leading, spacing: 8) {
                            if m.healthIssues.isEmpty {
                                Label("Everything looks clean and orthogonal!", systemImage: "checkmark.seal.fill")
                                    .font(.caption)
                                    .foregroundStyle(.green)
                            } else {
                                ForEach(m.healthIssues) { issue in
                                    HStack(alignment: .top, spacing: 8) {
                                        Image(systemName: issue.severity == "warning" ? "exclamationmark.triangle.fill" : "info.circle.fill")
                                            .foregroundStyle(issue.severity == "warning" ? .orange : .blue)
                                            .font(.caption)
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(issue.title)
                                                .font(.caption.bold())
                                            Text(issue.detail)
                                                .font(.caption2)
                                                .foregroundStyle(.secondary)
                                        }
                                        Spacer()
                                        if issue.actionTag == "__untagged__" {
                                            Button("Review") { vm.openUntaggedDocuments() }
                                                .controlSize(.mini)
                                        } else if issue.actionTag == "__move_tagged__" {
                                            Button("Move") { vm.moveAllTaggedFilesToFolder() }
                                                .controlSize(.mini)
                                        } else if let t = issue.actionTag {
                                            Button("View") { vm.openDocumentsForTag(t) }
                                                .controlSize(.mini)
                                        }
                                    }
                                }
                            }
                        }
                        .padding(6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
            .padding()
        }
    }

    private var archiveView: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("_Archive Vault (\(vm.archivedItems.count))").font(.headline)
                Spacer()
                Button("Refresh") { vm.refreshAll() }
            }
            List(vm.archivedItems) { item in
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("[\(item.subdir)] \(item.name)").font(.headline)
                        if !item.originalPath.isEmpty {
                            Text("Original: \(item.originalPath)").font(.caption).foregroundStyle(.secondary)
                        }
                        if !item.reason.isEmpty {
                            Text(item.reason).font(.caption).foregroundStyle(.orange)
                        }
                    }
                    Spacer()
                    Button("Reveal") { vm.revealInFinder(item.archivePath) }
                    Button("Restore") { vm.restoreArchive(item) }
                        .buttonStyle(.borderedProminent)
                }
            }
        }
        .padding()
    }

    private var taxonomyView: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                TextField("Add approved tag (e.g. Lumen, BusinessDevelopment, Resume)", text: $newTagInput)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit {
                        vm.addCustomTag(newTagInput, applyToMatches: true)
                        newTagInput = ""
                    }
                Button("Add Tag") {
                    vm.addCustomTag(newTagInput, applyToMatches: false)
                    newTagInput = ""
                }
                .disabled(newTagInput.trimmingCharacters(in: .whitespaces).isEmpty)
                Button("Add & Tag Matches") {
                    vm.addCustomTag(newTagInput, applyToMatches: true)
                    newTagInput = ""
                }
                .buttonStyle(.borderedProminent)
                .disabled(newTagInput.trimmingCharacters(in: .whitespaces).isEmpty)
                Button("Sync Smart Folders") { vm.syncSmartFolders() }
            }

            HStack(alignment: .top, spacing: 16) {
                GroupBox("Approved Tags (\(vm.approvedTags.count))") {
                    List(vm.approvedTags, id: \.self) { tag in
                        let count = vm.tagCounts[tag] ?? 0
                        let dim = AppleIntelligenceService.classifyTagDimension(tag)
                        HStack(spacing: 8) {
                            Button {
                                vm.openDocumentsForTag(tag)
                            } label: {
                                HStack(spacing: 6) {
                                    Text(tag)
                                        .fontWeight(.medium)
                                    Text(dim.shortBadge)
                                        .font(.system(size: 9, weight: .semibold))
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1)
                                        .background(Color.secondary.opacity(0.14), in: Capsule())
                                        .foregroundStyle(.secondary)
                                    Text("\(count)")
                                        .font(.caption2.monospacedDigit())
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 1)
                                        .background(Color.blue.opacity(0.12), in: Capsule())
                                        .foregroundStyle(.blue)
                                }
                            }
                            .buttonStyle(.plain)
                            .help("View documents tagged '\(tag)' (\(dim.rawValue))")

                            Spacer()

                            Button("Match") {
                                vm.applyTagToMatchingFiles(tag)
                            }
                            .controlSize(.mini)
                            .help("Apply '\(tag)' to existing indexed files whose name, folder, or summary matches")

                            Button {
                                renameTargetTag = tag
                                renameDraft = tag
                            } label: {
                                Image(systemName: "pencil")
                            }
                            .buttonStyle(.borderless)
                            .help("Rename '\(tag)'")

                            Button(role: .destructive) {
                                vm.deleteTag(tag)
                            } label: {
                                Image(systemName: "trash")
                            }
                            .buttonStyle(.borderless)
                        }
                    }
                }

                GroupBox("Suggested Tags (\(vm.suggestedTags.count))") {
                    List(vm.suggestedTags, id: \.self) { tag in
                        let matches = vm.suggestedMatchCounts[tag] ?? 0
                        HStack(spacing: 8) {
                            Button {
                                vm.openDocumentsSearch(tag)
                            } label: {
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(tag)
                                        .fontWeight(.medium)
                                    Text(matches == 1 ? "1 matching doc" : "\(matches) matching docs")
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                            }
                            .buttonStyle(.plain)
                            .help("Preview matching documents for '\(tag)'")

                            Spacer()

                            Button("Approve & Tag") {
                                vm.approveTag(tag, applyToMatches: true)
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.small)

                            Button(role: .destructive) {
                                vm.deleteTag(tag)
                            } label: {
                                Image(systemName: "xmark")
                            }
                            .buttonStyle(.borderless)
                        }
                    }
                }
            }
        }
        .padding()
        .sheet(isPresented: Binding(
            get: { renameTargetTag != nil },
            set: { if !$0 { renameTargetTag = nil } }
        )) {
            VStack(alignment: .leading, spacing: 12) {
                Text("Rename Tag '\(renameTargetTag ?? "")'")
                    .font(.headline)
                TextField("New tag name", text: $renameDraft)
                    .textFieldStyle(.roundedBorder)
                HStack {
                    Spacer()
                    Button("Cancel") { renameTargetTag = nil }
                    Button("Rename") {
                        if let old = renameTargetTag {
                            vm.renameTag(from: old, to: renameDraft)
                        }
                        renameTargetTag = nil
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(renameDraft.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            .padding()
            .frame(width: 320)
        }
    }
}

private struct AppearanceThreeWaySwitch: View {
    @Binding var selection: AppearancePreference

    private let modes: [AppearancePreference] = [.light, .system, .dark]
    private let trackWidth: CGFloat = 54
    private let trackHeight: CGFloat = 18
    private let thumbSize: CGFloat = 14

    private var activeIndex: Int {
        modes.firstIndex(of: selection) ?? 1
    }

    private var thumbOffsetX: CGFloat {
        let step = (trackWidth - thumbSize - 4) / 2
        return CGFloat(activeIndex - 1) * step
    }

    private var trackFill: Color {
        switch selection {
        case .light: return Color.orange.opacity(0.32)
        case .system: return Color.secondary.opacity(0.24)
        case .dark: return Color.indigo.opacity(0.45)
        }
    }

    var body: some View {
        ZStack {
            Capsule()
                .fill(trackFill)
                .overlay(
                    Capsule()
                        .strokeBorder(Color.primary.opacity(0.10), lineWidth: 0.5)
                )

            Circle()
                .fill(.white)
                .shadow(color: .black.opacity(0.22), radius: 1, x: 0, y: 0.5)
                .frame(width: thumbSize, height: thumbSize)
                .offset(x: thumbOffsetX)

            HStack(spacing: 0) {
                ForEach(modes) { mode in
                    Image(systemName: mode.symbolName)
                        .font(.system(size: 8.5, weight: .semibold))
                        .foregroundStyle(iconColor(for: mode))
                        .frame(width: trackWidth / 3, height: trackHeight)
                }
            }
        }
        .frame(width: trackWidth, height: trackHeight)
        .contentShape(Capsule())
        .gesture(
            DragGesture(minimumDistance: 0)
                .onChanged { value in
                    let clampedX = min(max(value.location.x, 0), trackWidth - 0.01)
                    let idx = min(max(Int(clampedX / (trackWidth / 3)), 0), 2)
                    let target = modes[idx]
                    if selection != target {
                        withAnimation(.spring(response: 0.22, dampingFraction: 0.78)) {
                            selection = target
                        }
                    }
                }
        )
        .help("Appearance: \(selection.rawValue) (Light · System · Dark)")
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Appearance")
        .accessibilityValue(selection.rawValue)
        .accessibilityAdjustableAction { direction in
            let nextIdx: Int
            switch direction {
            case .increment: nextIdx = min(activeIndex + 1, 2)
            case .decrement: nextIdx = max(activeIndex - 1, 0)
            @unknown default: return
            }
            withAnimation(.spring(response: 0.22, dampingFraction: 0.78)) {
                selection = modes[nextIdx]
            }
        }
    }

    private func iconColor(for mode: AppearancePreference) -> Color {
        if selection == mode {
            switch mode {
            case .light: return .orange
            case .system: return .black.opacity(0.82)
            case .dark: return .indigo
            }
        }
        return .secondary
    }
}

private struct FlowChipLayout: Layout {
    var spacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x > 0 && x + size.width > maxWidth {
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
        return CGSize(width: min(maxWidth, x), height: y + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowHeight: CGFloat = 0
        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x > bounds.minX && x + size.width > bounds.maxX {
                x = bounds.minX
                y += rowHeight + spacing
                rowHeight = 0
            }
            subview.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}
