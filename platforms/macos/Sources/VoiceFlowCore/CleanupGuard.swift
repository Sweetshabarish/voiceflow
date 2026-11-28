import Foundation

public enum CleanupGuard {
    public static func accepts(original: String, edited: String) -> Bool {
        let output = edited.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !output.isEmpty, output.count <= max(original.count * 2, original.count + 40) else { return false }
        guard matches("(?<!\\w)[+-]?\\d+(?:[.,:/-]\\d+)*", original) == matches("(?<!\\w)[+-]?\\d+(?:[.,:/-]\\d+)*", output) else { return false }
        let normalize: (String) -> String = { text in
            let value = text.lowercased().replacingOccurrences(of: "’", with: "'")
            return value.replacingOccurrences(of: "\\b(?:cannot|can't|won't|shan't|\\w+n't)\\b", with: " not ", options: .regularExpression)
        }
        let negative = "\\b(?:no|not|never|without|neither|nor)\\b|नहीं|मत"
        guard matches(negative, normalize(original)).sorted() == matches(negative, normalize(output)).sorted() else { return false }
        let before = matches("\\w+", original.lowercased())
        let after = matches("\\w+", output.lowercased())
        guard !before.isEmpty, after.count <= max(before.count * 2, before.count + 6) else { return false }
        var remaining = after
        let retained = before.reduce(0) { count, word in
            guard let index = remaining.firstIndex(of: word) else { return count }
            remaining.remove(at: index)
            return count + 1
        }
        return Double(retained) / Double(before.count) >= 0.55
    }

    private static func matches(_ pattern: String, _ text: String) -> [String] {
        guard let expression = try? NSRegularExpression(pattern: pattern) else { return [] }
        let ns = text as NSString
        return expression.matches(in: text, range: NSRange(location: 0, length: ns.length)).map { ns.substring(with: $0.range) }
    }
}
