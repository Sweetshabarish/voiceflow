import Foundation
import Security

enum APIKeyStore {
    private static let service = "com.voiceflow.personal.mac.openai"
    private static let account = "api-key"
    private static var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service, kSecAttrAccount as String: account]
    }
    static func read() throws -> String {
        var request = query
        request[kSecReturnData as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var value: CFTypeRef?
        let result = SecItemCopyMatching(request as CFDictionary, &value)
        if result == errSecItemNotFound { return "" }
        guard result == errSecSuccess, let data = value as? Data, let key = String(data: data, encoding: .utf8) else {
            throw FlowError.message("The API key could not be read from Keychain. Save it again in Settings.")
        }
        return key
    }
    static func save(_ key: String) throws {
        let value = key.trimmingCharacters(in: .whitespacesAndNewlines)
        if value.isEmpty {
            let result = SecItemDelete(query as CFDictionary)
            guard result == errSecSuccess || result == errSecItemNotFound else { throw FlowError.message("Keychain could not remove the API key.") }
            return
        }
        guard value.utf8.allSatisfy({ $0 > 32 && $0 < 127 }) else { throw FlowError.message("The API key contains invalid characters.") }
        let update = [kSecValueData as String: Data(value.utf8)]
        var result = SecItemUpdate(query as CFDictionary, update as CFDictionary)
        if result == errSecItemNotFound {
            var item = query
            item[kSecValueData as String] = Data(value.utf8)
            item[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
            result = SecItemAdd(item as CFDictionary, nil)
        }
        guard result == errSecSuccess else { throw FlowError.message("Keychain could not save the API key.") }
    }
}
