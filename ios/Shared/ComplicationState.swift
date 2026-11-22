import Foundation

/// What the Watch complication shows. The Watch app writes it where the complication
/// can read it, in the app group the two share.
struct ComplicationState: Codable, Equatable {
    var boat: String
    var isConnected: Bool
    /// Nothing of yours can be heard.
    var isMuted: Bool
    var channel: String
    var updatedAt: Date

    /// Permanent once a build reaches TestFlight: the app group the Watch app and its complication share.
    static let appGroup = "group.com.tower3.vela"
    private static let key = "complicationState"
    /// The complication is believed for this long after the last word from the phone. After that
    /// it says so, because a stale "Live" is worse than no answer.
    static let trustedFor: TimeInterval = 60 * 60

    static func load() -> ComplicationState? {
        guard let data = UserDefaults(suiteName: appGroup)?.data(forKey: key) else { return nil }
        return try? JSONDecoder().decode(ComplicationState.self, from: data)
    }

    func save() {
        guard let data = try? JSONEncoder().encode(self) else { return }
        UserDefaults(suiteName: Self.appGroup)?.set(data, forKey: Self.key)
    }

    func encoded() -> Data {
        (try? JSONEncoder().encode(self)) ?? Data()
    }

    static func decode(_ data: Data) -> ComplicationState? {
        try? JSONDecoder().decode(ComplicationState.self, from: data)
    }
}
