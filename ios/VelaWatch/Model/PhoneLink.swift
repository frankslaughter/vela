import Foundation
import OSLog
import WatchConnectivity
import WatchKit
import WidgetKit

/// The Watch's end of the link to the phone.
///
/// The state arrives as the application context, which the system keeps for the app while it
/// is not running, and as messages while it is on screen. Commands go as messages and want
/// an answer; a command the phone cannot be reached for is dropped and the screen says so,
/// because a mute that arrives minutes late is worse than none.
@MainActor
final class PhoneLink: NSObject, ObservableObject {
    static let shared = PhoneLink()

    @Published private(set) var state: WatchState?
    /// Messages reach the phone now. False with the phone out of Bluetooth and Wi-Fi range, or Vela not running on it.
    @Published private(set) var isReachable = false
    @Published private(set) var isActivated = false
    /// Why the last command did not go, shown for a moment.
    @Published private(set) var problem: String?
    /// Someone began talking. Changes with every event, so a view can play a haptic on it.
    @Published private(set) var incomingTalker: (name: String, at: Date)?

    private let log = Logger(subsystem: "com.tower3.vela.watchkitapp", category: "phone")
    private var session: WCSession? { WCSession.isSupported() ? WCSession.default : nil }
    private var holds: Set<WatchCommand> = []
    private var problemTask: Task<Void, Never>?

    func start() {
        guard let session, session.delegate == nil else { return }
        session.delegate = self
        session.activate()
    }

    /// Sends a command. The phone answers with its state after the command took effect.
    func send(_ command: WatchCommand) {
        guard let session, session.activationState == .activated else {
            // A refresh comes with the first screen, before the session is up; the activation asks again.
            if command != .refresh { log.error("\(command.rawValue, privacy: .public) dropped: the session is not active") }
            return
        }
        if command != .refresh { log.info("Sending \(command.rawValue, privacy: .public), phone \(session.isReachable ? "reachable" : "out of reach", privacy: .public)") }
        if command.isDown { holds.insert(command) }
        if let down = WatchCommand.allCases.first(where: { $0.release == command }) { holds.remove(down) }
        guard session.isReachable else {
            if command != .refresh { showProblem("iPhone not reachable") }
            return
        }
        session.sendMessage([WatchKeys.command: command.rawValue]) { [weak self] reply in
            Task { @MainActor in self?.take(reply) }
        } errorHandler: { [weak self] error in
            Task { @MainActor in
                self?.log.error("\(command.rawValue) failed: \(String(describing: error), privacy: .public)")
                if command != .refresh { self?.showProblem("The iPhone did not answer") }
            }
        }
    }

    /// Lets go of everything held: the app is leaving the screen, or the phone is gone.
    func releaseHolds(_ why: String) {
        guard !holds.isEmpty else { return }
        log.info("Letting go: \(why, privacy: .public)")
        for held in holds {
            if let release = held.release { send(release) }
        }
        holds = []
    }

    private func showProblem(_ text: String) {
        problem = text
        WKInterfaceDevice.current().play(.failure)
        problemTask?.cancel()
        problemTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(2.5))
            guard !Task.isCancelled else { return }
            self?.problem = nil
        }
    }

    private func take(_ payload: [String: Any]) {
        if let data = payload[WatchKeys.state] as? Data, let new = WatchState.decode(data) {
            // The context can arrive after a fresher message. Keep the newest.
            if let state, state.sentAt > new.sentAt { return }
            state = new
            updateComplication(ComplicationState(boat: new.boat, isConnected: new.isConnected,
                                                 isMuted: new.isSilent, channel: new.channel, updatedAt: new.sentAt))
        }
        if let data = payload[WatchKeys.complication] as? Data, let new = ComplicationState.decode(data) {
            updateComplication(new)
        }
        if let raw = payload[WatchKeys.event] as? String, let event = WatchEvent(rawValue: raw) {
            play(event, name: payload[WatchKeys.name] as? String)
        }
    }

    /// Haptics. Only an app on screen can play them, which is why the phone sends events only then.
    private func play(_ event: WatchEvent, name: String?) {
        log.info("Haptic: \(event.rawValue, privacy: .public)\(name.map { " from \($0)" } ?? "", privacy: .public)")
        let device = WKInterfaceDevice.current()
        switch event {
        case .incomingTalk:
            device.play(.notification)
            incomingTalker = (name ?? "Someone", Date())
        case .youreMuted:
            device.play(.retry)
        case .forceMuted:
            device.play(.failure)
        case .forceMuteReleased:
            device.play(.success)
        }
    }

    private func updateComplication(_ new: ComplicationState) {
        if let old = ComplicationState.load(), old.updatedAt > new.updatedAt { return }
        new.save()
        WidgetCenter.shared.reloadAllTimelines()
    }
}

// MARK: - WCSessionDelegate

extension PhoneLink: WCSessionDelegate {
    nonisolated func session(_ session: WCSession, activationDidCompleteWith state: WCSessionActivationState, error: Error?) {
        let context = session.receivedApplicationContext
        Task { @MainActor in
            if let error { log.error("Activation failed: \(String(describing: error), privacy: .public)") }
            isActivated = state == .activated
            isReachable = session.isReachable
            take(context) // what the phone last said, kept by the system while the app was not running
            if isReachable { send(.refresh) }
        }
    }

    nonisolated func sessionReachabilityDidChange(_ session: WCSession) {
        Task { @MainActor in
            isReachable = session.isReachable
            if isReachable { send(.refresh) } else { holds = [] } // the phone lets go of holds itself
        }
    }

    nonisolated func sessionCompanionAppInstalledDidChange(_: WCSession) {}

    nonisolated func session(_: WCSession, didReceiveApplicationContext context: [String: Any]) {
        Task { @MainActor in take(context) }
    }

    nonisolated func session(_: WCSession, didReceiveMessage message: [String: Any]) {
        Task { @MainActor in take(message) }
    }

    /// The complication's own channel: the system launches the app unseen to deliver this.
    nonisolated func session(_: WCSession, didReceiveUserInfo userInfo: [String: Any] = [:]) {
        Task { @MainActor in take(userInfo) }
    }
}
