import Foundation
import Security

enum KeychainStore {
    private static var service: String { (Bundle.main.bundleIdentifier ?? "VoiceFlow") + ".OpenAI" }
    private static var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service, kSecAttrAccount as String: "api-key"]
    }

    static func save(_ key: String) throws {
        var item = query
        let value = key.trimmingCharacters(in: .whitespacesAndNewlines)
        let status: OSStatus
        if value.isEmpty {
            status = SecItemDelete(item as CFDictionary)
        } else {
            let attributes: [String: Any] = [kSecValueData as String: Data(value.utf8),
                kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
            let update = SecItemUpdate(item as CFDictionary, attributes as CFDictionary)
            if update == errSecItemNotFound {
                item.merge(attributes) { _, new in new }
                status = SecItemAdd(item as CFDictionary, nil)
            } else { status = update }
        }
        guard status == errSecSuccess || status == errSecItemNotFound else { throw VoiceError.message("The API key could not be saved securely.") }
    }

    static func read() throws -> String {
        var item = query
        item[kSecReturnData as String] = true
        item[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(item as CFDictionary, &result)
        if status == errSecItemNotFound { return "" }
        guard status == errSecSuccess, let data = result as? Data,
              let text = String(data: data, encoding: .utf8) else { throw VoiceError.message("The saved key could not be unlocked. Save it again.") }
        return text
    }
}
