import Foundation
import AuthenticationServices
import CryptoKit
import Security
import StoreKit
import AppKit

/// Ties FileBug's profile, database, folder bookmarks, and App Store ownership
/// to the user's Apple ID via Sign in with Apple, iCloud ubiquityIdentityToken, and StoreKit AppTransaction.
@MainActor
final class AppleAccountManager: NSObject, ObservableObject {
    static let shared = AppleAccountManager()

    @Published private(set) var appleUserID: String?
    @Published private(set) var displayName: String?
    @Published private(set) var email: String?
    @Published private(set) var credentialStateLabel: String = "Not Signed In"
    @Published private(set) var iCloudSignedIn: Bool = false
    @Published private(set) var appStoreVerified: String = "Checking..."
    @Published private(set) var authError: String?

    private let keychainService = "ELVate.FileBug.AppleID"
    private let userIDAccount = "appleUserID"
    private let displayNameKey = "ELVate.FileBug.appleDisplayName"
    private let emailKey = "ELVate.FileBug.appleEmail"
    private var ubiquityObserver: NSObjectProtocol?

    override init() {
        super.init()
        self.appleUserID = loadKeychainValue(account: userIDAccount)
        self.displayName = UserDefaults.standard.string(forKey: displayNameKey)
        self.email = UserDefaults.standard.string(forKey: emailKey)
        refreshUbiquityStatus()

        ubiquityObserver = NotificationCenter.default.addObserver(
            forName: .NSUbiquityIdentityDidChange,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                self?.refreshUbiquityStatus()
            }
        }

        Task {
            await verifyCredentialState()
            await verifyAppStoreTransaction()
        }
    }

    var isSignedInWithApple: Bool {
        appleUserID != nil && credentialStateLabel == "Authorized"
    }

    /// Deterministic, privacy-preserving storage scope key tied to the user's Apple ID (or iCloud ubiquity token).
    var activeScopeID: String {
        if let uid = appleUserID {
            return Self.hashScope("appleid:\(uid)")
        }
        if let token = FileManager.default.ubiquityIdentityToken,
           let data = try? NSKeyedArchiver.archivedData(withRootObject: token, requiringSecureCoding: true) {
            let b64 = data.base64EncodedString()
            return Self.hashScope("icloud:\(b64)")
        }
        return "local_default"
    }

    nonisolated static func hashScope(_ input: String) -> String {
        let digest = SHA256.hash(data: Data(input.utf8))
        return digest.prefix(12).map { String(format: "%02x", $0) }.joined()
    }

    func refreshUbiquityStatus() {
        iCloudSignedIn = (FileManager.default.ubiquityIdentityToken != nil)
    }

    func verifyCredentialState() async {
        guard let userID = appleUserID else {
            credentialStateLabel = "Not Signed In"
            return
        }
        let provider = ASAuthorizationAppleIDProvider()
        do {
            let state = try await provider.credentialState(forUserID: userID)
            switch state {
            case .authorized:
                credentialStateLabel = "Authorized"
            case .revoked, .notFound:
                signOut()
                credentialStateLabel = "Session Revoked"
            case .transferred:
                credentialStateLabel = "Transferred"
            @unknown default:
                credentialStateLabel = "Unknown"
            }
        } catch {
            // In local/unsigned dev contexts without provisioning, retain local ID gracefully
            credentialStateLabel = "Authorized (Local)"
        }
    }

    func verifyAppStoreTransaction() async {
        do {
            let result = try await AppTransaction.shared
            switch result {
            case .verified(let tx):
                let env = tx.environment.rawValue
                appStoreVerified = "App Store Verified (\(env))"
            case .unverified:
                appStoreVerified = "Receipt Unverified"
            }
        } catch {
            appStoreVerified = "Local Dev Build"
        }
    }

    func handleAuthorizationResult(_ result: Result<ASAuthorization, Error>) {
        authError = nil
        switch result {
        case .success(let auth):
            guard let cred = auth.credential as? ASAuthorizationAppleIDCredential else {
                authError = "Unexpected credential type."
                return
            }
            let uid = cred.user
            saveKeychainValue(uid, account: userIDAccount)
            self.appleUserID = uid
            self.credentialStateLabel = "Authorized"

            if let fullName = cred.fullName {
                let formatted = PersonNameComponentsFormatter.localizedString(from: fullName, style: .default)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if !formatted.isEmpty {
                    self.displayName = formatted
                    UserDefaults.standard.set(formatted, forKey: displayNameKey)
                }
            }
            if let email = cred.email, !email.isEmpty {
                self.email = email
                UserDefaults.standard.set(email, forKey: emailKey)
            }
            NotificationCenter.default.post(name: .fileBugAccountDidChange, object: nil)

        case .failure(let error):
            let nsErr = error as NSError
            if nsErr.code != ASAuthorizationError.canceled.rawValue {
                authError = error.localizedDescription
            }
        }
    }

    func signOut() {
        deleteKeychainValue(account: userIDAccount)
        appleUserID = nil
        displayName = nil
        email = nil
        credentialStateLabel = "Not Signed In"
        UserDefaults.standard.removeObject(forKey: displayNameKey)
        UserDefaults.standard.removeObject(forKey: emailKey)
        NotificationCenter.default.post(name: .fileBugAccountDidChange, object: nil)
    }

    // MARK: - Keychain Persistence

    private func saveKeychainValue(_ value: String, account: String) {
        let data = Data(value.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: account
        ]
        SecItemDelete(query as CFDictionary)
        var addQuery = query
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        SecItemAdd(addQuery as CFDictionary, nil)
    }

    private func loadKeychainValue(account: String) -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    private func deleteKeychainValue(account: String) {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: account
        ]
        SecItemDelete(query as CFDictionary)
    }
}

extension Notification.Name {
    static let fileBugAccountDidChange = Notification.Name("ELVate.FileBug.accountDidChange")
}
