import Foundation

/// What the phone tells the Watch. The whole state goes each time, and the Watch draws from the latest.
struct WatchState: Codable, Equatable {
    /// The boat the phone is on, or "" when it is not on one.
    var boat: String
    /// The boat the phone joins on sight, or nil when none is chosen.
    var wantedBoat: String?
    /// The phone was started unseen, by the Watch or the lock screen, and iOS will not give it a
    /// microphone until it is opened. The Watch says so, instead of waiting for a boat that will not come.
    var needsOpening: Bool
    /// Switched off on purpose, boat kept: not joining until switched on, from either screen.
    var isOff: Bool
    /// Connected or getting the link back.
    var isAboard: Bool
    /// Connected, not reconnecting.
    var isConnected: Bool
    /// Nothing of yours can be heard, for whatever reason.
    var isSilent: Bool
    /// The mute the person chose, in Open and VOX.
    var isMuted: Bool
    var isForceMuted: Bool
    /// The session is being recorded. Optional, so that a Watch and a phone on different versions still understand each other.
    var isRecording: Bool?
    var isHeadsetMuted: Bool
    var isMicUnavailable: Bool
    /// Hold-to-ask: the crew cannot hear you, and Vela is listening.
    var isAsking: Bool
    /// The cough switch is held.
    var isCoughing: Bool
    /// PTT: the microphone is open.
    var isTalking: Bool
    /// "open", "vox" or "ptt".
    var mode: String
    var modeLabel: String
    var channel: String
    var canChangeChannel: Bool
    var notice: String?
    /// The others on the channel, by name.
    var others: [String]
    /// Which of them are talking now.
    var speaking: [String]
    var sentAt: Date

    func encoded() -> Data {
        (try? JSONEncoder().encode(self)) ?? Data()
    }

    static func decode(_ data: Data) -> WatchState? {
        try? JSONDecoder().decode(WatchState.self, from: data)
    }
}

/// What the Watch asks the phone to do.
enum WatchCommand: String, Codable, CaseIterable {
    /// A tap or a Double Tap on the big button: toggle mute, or in PTT toggle the talk latch.
    case button
    /// PTT: the big button is held, and let go.
    case talkDown, talkUp
    /// Open and VOX: the big button is held, which mutes for as long as it is held.
    case coughDown, coughUp
    /// The Ask button is held, and let go.
    case askDown, askUp
    case nextChannel
    case nextMode
    /// Switch Vela off, or on again when it is off.
    case power
    /// Nothing to do; the Watch wants the latest state.
    case refresh

    /// Commands that hold something down, which the phone lets go of if the Watch disappears.
    var isDown: Bool { self == .talkDown || self == .coughDown || self == .askDown }
    var release: WatchCommand? {
        switch self {
        case .talkDown: .talkUp
        case .coughDown: .coughUp
        case .askDown: .askUp
        default: nil
        }
    }
}

/// Things that happen once, sent to the Watch for a haptic.
enum WatchEvent: String, Codable {
    /// Someone began talking on your channel after a quiet spell.
    case incomingTalk
    /// The "you're muted" reminder.
    case youreMuted
    /// The captain muted you.
    case forceMuted
    /// The captain released your mute.
    case forceMuteReleased
}

/// Keys of the dictionaries that cross between the phone and the Watch.
enum WatchKeys {
    /// `WatchState`, JSON-encoded.
    static let state = "state"
    /// A `WatchCommand` raw value.
    static let command = "command"
    /// A `WatchEvent` raw value.
    static let event = "event"
    /// The name of whoever began talking.
    static let name = "name"
    /// `ComplicationState`, JSON-encoded, sent with the complication budget.
    static let complication = "complication"
}
