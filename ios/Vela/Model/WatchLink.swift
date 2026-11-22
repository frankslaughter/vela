import Foundation
import WatchConnectivity

/// The phone's end of the link to the Watch app.
///
/// The Watch is a control surface, not an audio endpoint: it sends commands and shows the
/// phone's state. The state goes out two ways. As the application context, which the system
/// hands to the Watch app whenever it next runs, so a Watch that was not looking catches up.
/// And as a message when the Watch app is on screen, which arrives within a fraction of a
/// second. Commands arrive as messages and are answered with the state after the command
/// took effect, so the Watch's screen never disagrees with the phone for long.
///
/// The complication has a path of its own, with a budget: see `updateComplication`.
@MainActor
final class WatchLink: NSObject, ObservableObject {
    @Published private(set) var isPaired = false
    @Published private(set) var isAppInstalled = false
    /// The Watch app is on screen and messages reach it now.
    @Published private(set) var isReachable = false

    /// A command from the Watch. Set by the intercom.
    var onCommand: ((WatchCommand) -> Void)?
    /// The Watch app went out of reach. Anything it was holding down should be let go.
    var onUnreachable: (() -> Void)?

    private let log = EventLog(category: "watch")
    private var session: WCSession? { WCSession.isSupported() ? WCSession.default : nil }
    private var lastState: WatchState?
    private var lastContextSentAt = Date.distantPast
    private var lastComplication: ComplicationState?
    private var lastComplicationPushAt = Date.distantPast

    /// The complication's own transfers are budgeted (about fifty a day). A refresh with nothing
    /// new goes out this often at most, so a Watch that missed a change is not wrong for long.
    static let complicationRefresh: TimeInterval = 45 * 60

    func start() {
        guard let session else { return }
        session.delegate = self
        session.activate()
    }

    /// The latest state. Sent only if something changed.
    func send(_ state: WatchState) {
        guard let session, session.activationState == .activated, isPaired, isAppInstalled else { return }
        var comparable = state
        comparable.sentAt = lastState?.sentAt ?? state.sentAt
        let changed = comparable != lastState
        lastState = state
        let payload: [String: Any] = [WatchKeys.state: state.encoded()]
        // The context is kept by the system and handed to the Watch app when it next runs.
        // One a minute even when nothing changed, so a Watch app that comes back sees a recent time.
        if changed || Date().timeIntervalSince(lastContextSentAt) > 60 {
            lastContextSentAt = Date()
            do {
                try session.updateApplicationContext(payload)
            } catch {
                log.error("Could not hand the Watch the state: \(String(describing: error))")
            }
        }
        if changed, session.isReachable {
            session.sendMessage(payload, replyHandler: nil) { [log] error in
                log.error("The Watch did not take the state: \(String(describing: error))")
            }
        }
    }

    /// Something that happened once, for a haptic. Only a Watch app on screen can play one,
    /// so an event is only sent when the Watch is reachable, and never queued.
    func send(_ event: WatchEvent, name: String? = nil) {
        guard let session, session.activationState == .activated, session.isReachable else { return }
        var payload: [String: Any] = [WatchKeys.event: event.rawValue]
        if let name { payload[WatchKeys.name] = name }
        session.sendMessage(payload, replyHandler: nil) { [log] error in
            log.error("The Watch did not take the event \(event.rawValue): \(String(describing: error))")
        }
    }

    /// What the complication shows. Sent with the complication budget when the state changed,
    /// which wakes the Watch app unseen to redraw it. Also sent now and then unchanged, so the
    /// complication's hour of trust is renewed while the phone is on the boat.
    func updateComplication(_ state: ComplicationState) {
        guard let session, session.activationState == .activated, isPaired, isAppInstalled else { return }
        var comparable = state
        comparable.updatedAt = lastComplication?.updatedAt ?? state.updatedAt
        let changed = comparable != lastComplication
        let due = Date().timeIntervalSince(lastComplicationPushAt) > Self.complicationRefresh
        guard changed || due else { return }
        lastComplication = state
        lastComplicationPushAt = Date()
        let payload: [String: Any] = [WatchKeys.complication: state.encoded()]
        if session.isComplicationEnabled, session.remainingComplicationUserInfoTransfers > (changed ? 0 : 10) {
            session.transferCurrentComplicationUserInfo(payload)
            log.info("Complication updated: \(state.isConnected ? (state.isMuted ? "muted" : "live") : "off"), \(session.remainingComplicationUserInfoTransfers) transfers left today")
        } else if changed {
            // No complication on the face, or the budget is spent: it arrives when the Watch app next runs.
            session.transferUserInfo(payload)
        }
    }

    private func readSession(_ session: WCSession) {
        isPaired = session.isPaired
        isAppInstalled = session.isWatchAppInstalled
        let wasReachable = isReachable
        isReachable = session.isReachable
        if wasReachable, !isReachable { onUnreachable?() }
    }
}

// MARK: - WCSessionDelegate

// The system calls these off the main thread. Each one hops to the main actor.
extension WatchLink: WCSessionDelegate {
    nonisolated func session(_ session: WCSession, activationDidCompleteWith state: WCSessionActivationState, error: Error?) {
        Task { @MainActor in
            if let error { log.error("The Watch link did not activate: \(String(describing: error))") }
            log.info("Watch link \(state == .activated ? "active" : "inactive"): paired \(session.isPaired), app installed \(session.isWatchAppInstalled), reachable \(session.isReachable), complication \(session.isComplicationEnabled)")
            readSession(session)
            // A Watch that was waiting gets the latest state at once.
            if state == .activated, let lastState {
                self.lastState = nil
                send(lastState)
            }
        }
    }

    nonisolated func sessionDidBecomeInactive(_: WCSession) {}

    /// The person switched to another Watch. Activate again for the new one.
    nonisolated func sessionDidDeactivate(_ session: WCSession) {
        session.activate()
    }

    nonisolated func sessionWatchStateDidChange(_ session: WCSession) {
        Task { @MainActor in
            log.info("Watch state changed: paired \(session.isPaired), app installed \(session.isWatchAppInstalled), complication \(session.isComplicationEnabled)")
            readSession(session)
        }
    }

    nonisolated func sessionReachabilityDidChange(_ session: WCSession) {
        Task { @MainActor in
            log.info("Watch \(session.isReachable ? "reachable" : "out of reach")")
            readSession(session)
            // The Watch app just came on screen: give it the latest without waiting to be asked.
            if session.isReachable, let lastState {
                self.lastState = nil
                send(lastState)
            }
        }
    }

    nonisolated func session(_: WCSession, didReceiveMessage message: [String: Any]) {
        Task { @MainActor in handle(message) }
    }

    nonisolated func session(_: WCSession, didReceiveMessage message: [String: Any], replyHandler: @escaping ([String: Any]) -> Void) {
        Task { @MainActor in
            handle(message)
            // The command has taken effect by now; the state in the reply is the state after it.
            if let lastState {
                replyHandler([WatchKeys.state: WatchState(copying: lastState, at: Date()).encoded()])
            } else {
                replyHandler([:])
            }
        }
    }

    private func handle(_ message: [String: Any]) {
        guard let raw = message[WatchKeys.command] as? String else { return }
        guard let command = WatchCommand(rawValue: raw) else {
            log.error("Unknown command from the Watch: \(raw)")
            return
        }
        if command != .refresh { log.info("Watch: \(raw)") }
        onCommand?(command)
    }
}

private extension WatchState {
    init(copying other: WatchState, at date: Date) {
        self = other
        sentAt = date
    }
}
