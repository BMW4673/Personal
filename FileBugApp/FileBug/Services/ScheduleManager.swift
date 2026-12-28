import Foundation
import AppKit
import UserNotifications

enum ScheduleCadence: String, CaseIterable, Codable, Identifiable, Sendable {
    case off = "Off"
    case daily = "Daily"
    case weekly = "Weekly"
    case monthly = "Monthly"
    var id: String { rawValue }
}

enum ScheduleWindow: String, CaseIterable, Codable, Identifiable, Sendable {
    case overnight = "Overnight"
    case morning = "Morning"
    case daytime = "Daytime"

    var id: String { rawValue }
    var hour: Int {
        switch self {
        case .overnight: return 2
        case .morning: return 7
        case .daytime: return 12
        }
    }
    var minute: Int {
        switch self {
        case .overnight: return 0
        case .morning: return 30
        case .daytime: return 30
        }
    }
    var shortLabel: String {
        switch self {
        case .overnight: return "2:00 AM"
        case .morning: return "7:30 AM"
        case .daytime: return "12:30 PM"
        }
    }
}

struct ScheduleConfig: Codable, Equatable, Sendable {
    var cadence: ScheduleCadence = .off
    var window: ScheduleWindow = .overnight
    var weekdays: Set<Int> = [1] // 1 = Sun ... 7 = Sat
    var monthDay: Int = 1        // 1...28
}

/// App-Sandbox-native scheduler supporting Power Nap background activity (AC power)
/// and a 7-day Notification Center inactivity reminder.
@MainActor
final class ScheduleManager: ObservableObject {
    static let shared = ScheduleManager()

    nonisolated static let staleReminderIdentifier = "ELVate.FileBug.staleReminder"
    nonisolated static let staleIntervalSeconds: TimeInterval = 7 * 86400

    @Published var config: ScheduleConfig {
        didSet {
            saveConfig()
            recomputeNextRun()
            configureBackgroundActivity()
        }
    }
    @Published private(set) var lastRunAt: Date?
    @Published private(set) var lastCompletedScanAt: Date?
    @Published private(set) var nextRunAt: Date?

    private let configKey = "ELVate.FileBug.scheduleConfig"
    private let lastRunKey = "ELVate.FileBug.scheduleLastRun"
    private let lastCompletedKey = "ELVate.FileBug.lastCompletedScan"
    private var timer: Timer?
    private var wakeObserver: NSObjectProtocol?
    private var backgroundScheduler: NSBackgroundActivityScheduler?
    private var onTrigger: (() -> Void)?

    init() {
        if let data = UserDefaults.standard.data(forKey: configKey),
           let decoded = try? JSONDecoder().decode(ScheduleConfig.self, from: data) {
            self.config = decoded
        } else {
            self.config = ScheduleConfig()
        }
        self.lastRunAt = UserDefaults.standard.object(forKey: lastRunKey) as? Date
        self.lastCompletedScanAt = UserDefaults.standard.object(forKey: lastCompletedKey) as? Date
        recomputeNextRun()
    }

    func start(onTrigger: @escaping () -> Void) {
        self.onTrigger = onTrigger
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.checkAndRunIfDue()
            }
        }
        if wakeObserver == nil {
            wakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
                forName: NSWorkspace.didWakeNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor in
                    self?.checkAndRunIfDue()
                }
            }
        }
        configureBackgroundActivity()
        requestNotificationPermissionAndScheduleReminder()
        checkAndRunIfDue()
    }

    func markScanCompleted(at date: Date = Date()) {
        lastCompletedScanAt = date
        UserDefaults.standard.set(date, forKey: lastCompletedKey)
        scheduleStaleReminder(from: date)
    }

    func checkAndRunIfDue(now: Date = Date()) {
        guard Self.isDue(config: config, now: now, lastRun: lastRunAt) else {
            recomputeNextRun(from: now)
            return
        }
        lastRunAt = now
        UserDefaults.standard.set(now, forKey: lastRunKey)
        recomputeNextRun(from: now)
        onTrigger?()
    }

    func recomputeNextRun(from now: Date = Date()) {
        nextRunAt = Self.nextScheduledDate(config: config, after: now)
    }

    // MARK: - macOS Power Nap Background Activity

    private func configureBackgroundActivity() {
        backgroundScheduler?.invalidate()
        backgroundScheduler = nil

        guard config.cadence != .off else { return }

        let scheduler = NSBackgroundActivityScheduler(identifier: "ELVate.FileBug.scheduledHygiene")
        scheduler.repeats = true
        scheduler.interval = 4 * 3600
        scheduler.tolerance = 3600
        scheduler.qualityOfService = .utility

        scheduler.schedule { completion in
            Task { @MainActor [weak self] in
                guard let self else {
                    completion(.finished)
                    return
                }
                if Self.isDue(config: self.config, now: Date(), lastRun: self.lastRunAt) {
                    let now = Date()
                    self.lastRunAt = now
                    UserDefaults.standard.set(now, forKey: self.lastRunKey)
                    self.recomputeNextRun(from: now)
                    self.onTrigger?()
                }
                completion(.finished)
            }
        }
        self.backgroundScheduler = scheduler
    }

    // MARK: - 7-Day Notification Center Reminder

    func requestNotificationPermissionAndScheduleReminder() {
        let center = UNUserNotificationCenter.current()
        center.requestAuthorization(options: [.alert, .sound]) { [weak self] granted, _ in
            guard granted else { return }
            Task { @MainActor in
                let baseline = self?.lastCompletedScanAt ?? self?.lastRunAt ?? Date()
                self?.scheduleStaleReminder(from: baseline)
            }
        }
    }

    func scheduleStaleReminder(from referenceDate: Date) {
        let center = UNUserNotificationCenter.current()
        center.removePendingNotificationRequests(withIdentifiers: [Self.staleReminderIdentifier])

        let delay = Self.staleReminderDelay(lastScan: referenceDate, now: Date())
        let trigger = UNTimeIntervalNotificationTrigger(timeInterval: max(5, delay), repeats: false)

        let content = UNMutableNotificationContent()
        content.title = "FileBug hasn't run in a week"
        content.body = "Open FileBug to clean 0 KB files, empty folders, and keep iCloud Drive organized."
        content.sound = .default

        let req = UNNotificationRequest(
            identifier: Self.staleReminderIdentifier,
            content: content,
            trigger: trigger
        )
        center.add(req)
    }

    private func saveConfig() {
        if let data = try? JSONEncoder().encode(config) {
            UserDefaults.standard.set(data, forKey: configKey)
        }
    }

    // MARK: - Pure Schedule & Reminder Math

    nonisolated static func staleReminderDelay(lastScan: Date?, now: Date = Date()) -> TimeInterval {
        guard let lastScan else { return staleIntervalSeconds }
        let elapsed = now.timeIntervalSince(lastScan)
        return max(0, staleIntervalSeconds - elapsed)
    }

    nonisolated static func isDue(config: ScheduleConfig, now: Date, lastRun: Date?, calendar: Calendar = .current) -> Bool {
        guard config.cadence != .off else { return false }
        guard let slotToday = scheduledSlotOnDay(of: now, config: config, calendar: calendar) else { return false }
        guard now >= slotToday else { return false }
        if let lastRun, lastRun >= slotToday { return false }
        return true
    }

    nonisolated static func scheduledSlotOnDay(of date: Date, config: ScheduleConfig, calendar: Calendar = .current) -> Date? {
        let comps = calendar.dateComponents([.year, .month, .day, .weekday], from: date)
        switch config.cadence {
        case .off:
            return nil
        case .daily:
            break
        case .weekly:
            let days = config.weekdays.isEmpty ? [1] : config.weekdays
            guard let wd = comps.weekday, days.contains(wd) else { return nil }
        case .monthly:
            let targetDay = min(max(config.monthDay, 1), 28)
            guard comps.day == targetDay else { return nil }
        }
        var target = DateComponents()
        target.year = comps.year
        target.month = comps.month
        target.day = comps.day
        target.hour = config.window.hour
        target.minute = config.window.minute
        target.second = 0
        return calendar.date(from: target)
    }

    nonisolated static func nextScheduledDate(config: ScheduleConfig, after date: Date, calendar: Calendar = .current) -> Date? {
        guard config.cadence != .off else { return nil }
        for offset in 0...62 {
            guard let day = calendar.date(byAdding: .day, value: offset, to: date) else { continue }
            if let slot = scheduledSlotOnDay(of: day, config: config, calendar: calendar), slot > date {
                return slot
            }
        }
        return nil
    }
}
