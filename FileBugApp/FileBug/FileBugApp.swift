import SwiftUI
import AppKit
import Combine
import UserNotifications

extension Notification.Name {
    static let fileBugOpenHelp = Notification.Name("ELVate.FileBug.openHelp")
}

@main
struct FileBugApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var appDelegate
    @StateObject private var vm = AppViewModel.shared
    @StateObject private var bookmarks = BookmarkManager.shared
    @StateObject private var account = AppleAccountManager.shared
    @AppStorage("ELVate.FileBug.appearance") private var appearanceRaw: String = AppearancePreference.system.rawValue
    @Environment(\.openWindow) private var openWindow

    private var preferredScheme: ColorScheme? {
        (AppearancePreference(rawValue: appearanceRaw) ?? .system).colorScheme
    }

    var body: some Scene {
        Window("FileBug", id: "dashboard") {
            DashboardView(vm: vm, bookmarks: bookmarks, account: account)
                .onReceive(NotificationCenter.default.publisher(for: .fileBugOpenHelp)) { _ in
                    openWindow(id: "help")
                }
        }
        .defaultSize(width: 960, height: 660)
        .commands {
            CommandGroup(replacing: .help) {
                Button("FileBug Help") {
                    openWindow(id: "help")
                }
                .keyboardShortcut("?", modifiers: .command)
            }
        }

        Window("FileBug Help", id: "help") {
            HelpView()
                .preferredColorScheme(preferredScheme)
        }
        .defaultSize(width: 740, height: 500)
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    private var statusItem: NSStatusItem?
    private var statusMenuItem: NSMenuItem?
    private var progressSub: AnyCancellable?
    private var windowCloseObserver: NSObjectProtocol?
    private var windowBecomeMainObserver: NSObjectProtocol?
    private var flapTimer: Timer?
    private var flapToggle = false
    private var isTerminating = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        UNUserNotificationCenter.current().delegate = self
        setupMenuBarItem()
        observeWorkingState()
        observeWindowLifecycle()
    }

    func applicationWillTerminate(_ notification: Notification) {
        isTerminating = true
        if let windowCloseObserver {
            NotificationCenter.default.removeObserver(windowCloseObserver)
        }
        if let windowBecomeMainObserver {
            NotificationCenter.default.removeObserver(windowBecomeMainObserver)
        }
    }

    private func observeWindowLifecycle() {
        windowCloseObserver = NotificationCenter.default.addObserver(
            forName: NSWindow.willCloseNotification,
            object: nil,
            queue: .main
        ) { [weak self] notification in
            let closingWindow = notification.object as? NSWindow
            Task { @MainActor [weak self] in
                guard let self else { return }
                if let closingWindow, !Self.isManagedAppWindow(closingWindow) {
                    return
                }
                self.updateActivationPolicyForOpenWindows()
            }
        }

        windowBecomeMainObserver = NotificationCenter.default.addObserver(
            forName: NSWindow.didBecomeMainNotification,
            object: nil,
            queue: .main
        ) { [weak self] notification in
            let window = notification.object as? NSWindow
            Task { @MainActor [weak self] in
                guard let self else { return }
                if let window, !Self.isManagedAppWindow(window) {
                    return
                }
                self.ensureRegularActivationPolicy()
            }
        }
    }

    static func isManagedAppWindow(_ window: NSWindow) -> Bool {
        window.styleMask.contains(.titled)
            && window.level == .normal
            && window.sheetParent == nil
    }

    static func hasOpenAppWindow(in windows: [NSWindow]) -> Bool {
        windows.contains { window in
            isManagedAppWindow(window) && (window.isVisible || window.isMiniaturized)
        }
    }

    private func ensureRegularActivationPolicy() {
        if NSApp.activationPolicy() != .regular {
            NSApp.setActivationPolicy(.regular)
        }
    }

    private func updateActivationPolicyForOpenWindows() {
        guard !isTerminating, !NSApp.isHidden else { return }
        let desired: NSApplication.ActivationPolicy = Self.hasOpenAppWindow(in: NSApp.windows) ? .regular : .accessory
        if NSApp.activationPolicy() != desired {
            NSApp.setActivationPolicy(desired)
        }
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        [.banner, .sound]
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse
    ) async {
        await MainActor.run {
            self.openMainWindow()
        }
    }

    private func observeWorkingState() {
        progressSub = AppViewModel.shared.$progress
            .map(\.isRunning)
            .removeDuplicates()
            .receive(on: RunLoop.main)
            .sink { [weak self] running in
                self?.setMenuBarFlapping(running)
            }
    }

    private func setMenuBarFlapping(_ active: Bool) {
        flapTimer?.invalidate()
        flapTimer = nil
        if active {
            flapToggle = true
            updateMenuBarIcon(openWings: true)
            flapTimer = Timer.scheduledTimer(withTimeInterval: 0.22, repeats: true) { [weak self] _ in
                Task { @MainActor in
                    guard let self else { return }
                    self.flapToggle.toggle()
                    self.updateMenuBarIcon(openWings: self.flapToggle)
                }
            }
        } else {
            updateMenuBarIcon(openWings: false)
        }
    }

    private func updateMenuBarIcon(openWings: Bool) {
        guard let button = statusItem?.button else { return }
        let name = openWings ? "MenuBarIconOpen" : "MenuBarIcon"
        if let img = NSImage(named: name) {
            img.isTemplate = true
            button.image = img
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            openMainWindow()
        }
        return true
    }

    private func setupMenuBarItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = item.button {
            if let img = NSImage(named: "MenuBarIcon") {
                img.isTemplate = true
                button.image = img
            } else {
                button.image = NSImage(systemSymbolName: "ladybug.fill", accessibilityDescription: "FileBug")
            }
            button.toolTip = "FileBug — iCloud Hygiene & Apple Intelligence"
        }

        let menu = NSMenu()
        let aiStatus = AppViewModel.shared.capabilities.available ? "Apple Intelligence Ready" : "Apple Intelligence Unavailable"
        let header = NSMenuItem(title: "FileBug · \(aiStatus)", action: nil, keyEquivalent: "")
        header.isEnabled = false
        menu.addItem(header)
        self.statusMenuItem = header
        menu.addItem(NSMenuItem.separator())

        let openItem = NSMenuItem(title: "Open FileBug Dashboard", action: #selector(openMainWindow), keyEquivalent: "o")
        openItem.target = self
        menu.addItem(openItem)

        let cleanItem = NSMenuItem(title: "Clean iCloud Clutter to Trash", action: #selector(cleanNow), keyEquivalent: "")
        cleanItem.target = self
        menu.addItem(cleanItem)

        let scanItem = NSMenuItem(title: "Clean & Scan Folder", action: #selector(scanNow), keyEquivalent: "s")
        scanItem.target = self
        menu.addItem(scanItem)

        let sfItem = NSMenuItem(title: "Sync Smart Folders", action: #selector(syncFoldersNow), keyEquivalent: "")
        sfItem.target = self
        menu.addItem(sfItem)

        menu.addItem(NSMenuItem.separator())
        let folderItem = NSMenuItem(title: "Choose Target Folder...", action: #selector(chooseFolder), keyEquivalent: "")
        folderItem.target = self
        menu.addItem(folderItem)

        let helpItem = NSMenuItem(title: "FileBug Help", action: #selector(openHelp), keyEquivalent: "?")
        helpItem.target = self
        menu.addItem(helpItem)

        menu.addItem(NSMenuItem.separator())
        let quitItem = NSMenuItem(title: "Quit FileBug", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        menu.addItem(quitItem)

        item.menu = menu
        self.statusItem = item
    }

    @objc private func openMainWindow() {
        ensureRegularActivationPolicy()
        if let existing = NSApp.windows.first(where: { $0.title == "FileBug" && Self.isManagedAppWindow($0) }) {
            if existing.isMiniaturized {
                existing.deminiaturize(nil)
            }
            existing.makeKeyAndOrderFront(nil)
        } else if let existing = NSApp.windows.first(where: { Self.isManagedAppWindow($0) && $0.title != "FileBug Help" }) {
            if existing.isMiniaturized {
                existing.deminiaturize(nil)
            }
            existing.makeKeyAndOrderFront(nil)
        }
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func openHelp() {
        ensureRegularActivationPolicy()
        if let helpWin = NSApp.windows.first(where: { $0.title == "FileBug Help" }) {
            if helpWin.isMiniaturized {
                helpWin.deminiaturize(nil)
            }
            helpWin.makeKeyAndOrderFront(nil)
        } else {
            NotificationCenter.default.post(name: .fileBugOpenHelp, object: nil)
        }
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func cleanNow() {
        openMainWindow()
        AppViewModel.shared.executeClutterCleanup()
    }

    @objc private func scanNow() {
        openMainWindow()
        AppViewModel.shared.runCleanAndScan()
    }

    @objc private func syncFoldersNow() {
        AppViewModel.shared.syncSmartFolders()
    }

    @objc private func chooseFolder() {
        openMainWindow()
        AppViewModel.shared.chooseFolder()
    }
}
