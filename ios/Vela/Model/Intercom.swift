import AVFAudio
import Combine
import LiveKit
import OSLog
import UIKit

/// One person on the current channel, for the who-is-talking strip.
struct Talker: Identifiable, Equatable {
    let id: String
    var name: String
    var isSpeaking: Bool
    var isMuted: Bool
    var isLocal: Bool
    /// Holding Ask: talking to Vela, not the crew. This phone has turned their seat down.
    var isAsking = false
}

/// Things the wearer needs to be told, in the ear and on the screen.
enum Notice: Equatable {
    case youreMuted
    case deadMic
    case headsetGone
    case micUnavailable
    /// Hold-to-ask: the crew cannot hear you while Vela listens.
    case asking
    /// The captain muted you from the roster. Nothing on the phone or the Watch unmutes it.
    case forceMuted
    case forceMuteReleased
    /// What Vela answered, also spoken in the ear.
    case assistant(String)

    var text: String {
        switch self {
        case let .assistant(words): words
        case .youreMuted: "You're muted"
        case .deadMic: "Your microphone is sending silence. Check that it is working."
        case .headsetGone: "Headset disconnected. You have been muted."
        case .micUnavailable: "Listening only. Your microphone is not working. Tap the big button to try again."
        case .asking: "Vela is listening. The crew cannot hear you."
        case .forceMuted: "Muted by the captain. Only the captain can release it."
        case .forceMuteReleased: "The captain released your mute. Unmute when you are ready."
        }
    }
}

/// The microphone meter, kept apart from `Intercom` so five updates a second
/// redraw one small view and not the whole screen.
@MainActor
final class MicMeter: ObservableObject {
    @Published fileprivate(set) var levelDB: Float = -120
    @Published fileprivate(set) var isGateOpen = false
}

/// The intercom itself: finds the boat, joins it, and owns mute, talk mode and channel.
@MainActor
final class Intercom: NSObject, ObservableObject {
    static let shared = Intercom()

    enum Phase: Equatable {
        case needsName
        /// Browsing for boats, not on one.
        case looking
        case joining(String)
        case connected
        /// On a boat, but the link dropped and LiveKit is getting it back.
        case reconnecting
        /// Switched off: on no boat and not joining one, until switched on. The boat is kept,
        /// so turning Vela on again needs no choosing. Unlike closing the app, this survives a relaunch.
        case off

        var isAboard: Bool { self == .connected || self == .reconnecting }
    }

    @Published private(set) var phase: Phase = .looking
    @Published private(set) var boats: [Boat] = []
    @Published private(set) var boatName = ""
    @Published private(set) var channels: [String] = []
    @Published private(set) var channel = ""
    @Published private(set) var isMuted = Preferences.isMuted
    @Published private(set) var mode = Preferences.mode
    /// PTT only: the talk button is held, or a button press latched it.
    @Published private(set) var isTalking = false
    /// On the boat and listening, but the microphone is not delivering audio. iOS refuses to
    /// start it for an app that is not on screen, and takes it away for a phone call, or when
    /// an iPad's case is closed.
    @Published private(set) var isMicUnavailable = false
    /// The headset is sending pure silence, which is what a mute button on its boom does.
    /// The phone is never told about that mute, so it is inferred, and treated as a real one.
    @Published private(set) var isHeadsetMuted = false
    /// The captain muted this phone from the roster. The boat tells the phone through an attribute
    /// on its own seat, and the phone refuses to unmute until the attribute is cleared.
    @Published private(set) var isForceMuted = false
    /// The base station is recording this session, to transcribe it. The room's metadata says so. The base
    /// station records this phone only once the phone has answered that it is showing it.
    @Published private(set) var isRecording = false
    private var recordingID: String?
    private var recordingLostTask: Task<Void, Never>?
    /// The seat attribute that carries the answer. Permanent: the contract with the base station.
    private static let recordingShownAttribute = "recording_shown"
    /// Hold-to-ask is held on the Watch: the gate is closed to the crew while Vela listens.
    /// There is no assistant yet, so for now the crew hears nothing and that is all.
    @Published private(set) var isAsking = false
    /// Hold-to-ask: the gate opens for Vela a moment after the seat is marked, under the cue,
    /// so the crew's phones have turned this seat down before the first word.
    private var isAskGateOpen = false
    private var askGateTask: Task<Void, Never>?
    private var askReplyTask: Task<Void, Never>?
    private static let askGateDelay: TimeInterval = 0.3
    private static let askReplyWait: TimeInterval = 5
    /// The seat attribute that marks a phone as asking Vela. The other phones and the assistant watch it.
    static let askingAttribute = "asking"
    /// Data messages between the assistant and the phones.
    static let assistantTopic = "vela"
    /// The cough switch is held on the Watch: muted for as long as it is held, in Open and VOX.
    @Published private(set) var isCoughing = false
    @Published private(set) var talkers: [Talker] = []
    @Published private(set) var notice: Notice?
    /// Why the last join failed, or that the boat was lost.
    @Published private(set) var problem: String?
    /// Why the search for boats is not working.
    @Published private(set) var searchProblem: String?
    @Published private(set) var quality: ConnectionQuality = .unknown
    @Published private(set) var displayName = Preferences.displayName
    @Published private(set) var usesSpeakerWithoutHeadset = Preferences.usesSpeakerWithoutHeadset
    /// Reporting to the base station's test bench and taking its commands. See `Intercom+Testing.swift`.
    @Published private(set) var isTestMode = Preferences.isTestMode
    /// How the microphone's audio is sent. Both are on for normal use; the switches are for finding lost packets.
    @Published private(set) var suppressesSilence = Preferences.suppressesSilence
    @Published private(set) var sendsRedundancy = Preferences.sendsRedundancy
    @Published private(set) var marksVoice = Preferences.marksVoice
    /// The boat to be on. Set by choosing one, cleared by leaving.
    @Published private(set) var wantedBoat = Preferences.boatName

    let meter = MicMeter()

    /// True when nothing of yours can be heard: muted, or in PTT and not talking.
    var isSilent: Bool {
        isMicUnavailable || isHeadsetMuted || isForceMuted || isAsking || isCoughing || (mode == .ptt ? !isTalking : isMuted)
    }

    let room = Room()
    /// The Watch app, a control surface. See `WatchLink`.
    let watch = WatchLink()
    private let browser = BoatBrowser()
    private let gate = MicGate()
    private let engineWatch = EngineWatch()
    private let tones = Tones()
    private let activity = ActivityController()
    /// Also written to Documents/vela-log.txt on the phone; see EventLog.
    let log = EventLog(category: "intercom")

    private var hasStarted = false
    /// The app has been on screen at least once since it was started.
    private var hasBeenOnScreen = false
    private(set) var currentBoat: Boat?
    private var joinTask: Task<Void, Never>?
    private var joinGeneration = 0
    private var retryTask: Task<Void, Never>?
    /// Seconds before the next join attempt. Doubles after each failure, so a boat that
    /// cannot be joined is not hammered; back to three seconds on any success or user action.
    private var retryDelay: Double = 3
    private var isTalkHeld = false
    private var isTalkLatched = false
    private var mutedTalk = MutedSpeechTally()
    /// When the microphone last delivered audio. It does so five times a second while live.
    private var lastGateReport = Date()
    /// Runs while the SDK puts the microphone back after a full reconnect. Nothing else may touch the track then.
    private var micRestoreTask: Task<Void, Never>?
    /// The microphone tracks there were when the link dropped.
    private var micTracksAtDrop: [LocalTrackPublication] = []
    private var micWatchTask: Task<Void, Never>?
    private var lastMicRecovery = Date.distantPast
    /// Seconds between attempts to get a stopped microphone back. Doubles after each, up to a minute.
    private var micRecoveryDelay: Double = 10
    /// Recovery normally waits for the app to be on screen, where iOS allows a microphone to
    /// start. Just after an interruption ends, or a microphone reappears, it may try unseen.
    private var mayRecoverUnseenUntil = Date.distantPast
    /// The microphone is running and the boat is wanted, so the audio engine must not be left
    /// stopped: iOS will not start it again unseen, and suspends an app whose engine is stopped.
    private var keepsAudioAlive = false
    /// When the boat was lost without being asked. The audio is kept alive from then
    /// for `keepAliveLimit`, and then let go, so a phone carried home does not listen all night.
    private var lostBoatAt: Date?
    private static let keepAliveLimit: TimeInterval = 30 * 60
    var testTask: Task<Void, Never>?
    /// For the test bench: how often this phone has joined, and lost the boat without being asked.
    private(set) var joinCount = 0
    private(set) var dropCount = 0
    /// Loudest microphone level since the last test report.
    var testMicPeakDB: Float = -120
    /// The longest stall of the microphone's audio since the last test report, in seconds.
    var testAudioStall: Double = 0
    /// For the path line in the log: what each network path had sent and dropped at the last line, and when that was.
    var testPathCounts: [String: (sent: UInt64, dropped: UInt64)] = [:]
    var testPathLoggedAt = Date.distantPast
    /// What had been heard on each track when the last line about it was logged.
    var testHeardCounts: [String: HeardCounts] = [:]
    var testHeardLoggedAt = Date.distantPast
    /// Microphone level over the last half minute, for the log.
    private var levelFloorDB: Float = 0
    private var levelPeakDB: Float = -120
    private var levelLongestSilence: Double = 0
    private var levelHistogram = MicGate.Histogram()
    private var levelMutedReports = 0
    private var levelWindowStart = Date()
    private var lastReminder = Date.distantPast
    private var mutedBeforeInterruption: Bool?
    /// What the Watch is holding down, so it can all be let go if the Watch disappears mid-hold.
    private var watchHolds: Set<WatchCommand> = []
    /// Who else is talking, and when anyone else last was: a haptic on the wrist marks talk after a quiet spell.
    private var remoteSpeaking: Set<String> = []
    private var lastRemoteSpeechAt = Date.distantPast
    /// A quiet spell this long makes the next talker worth a tap on the wrist.
    private static let quietSpellForHaptic: TimeInterval = 8
    private var noticeTask: Task<Void, Never>?
    private var cardRefreshTask: Task<Void, Never>?
    #if targetEnvironment(simulator)
    private var simulatedMicFailures = 0
    #endif

    // MARK: - Start-up

    func start() {
        guard !hasStarted else { return }
        hasStarted = true

        room.delegates.add(delegate: self)

        #if targetEnvironment(simulator)
        // The simulator's audio device hangs on some Macs. Launching with `-noAudioDevice YES`
        // runs the audio engine without one, so everything except sound can still be exercised.
        if UserDefaults.standard.bool(forKey: "noAudioDevice") {
            try? AudioManager.shared.setManualRenderingMode(true)
        }
        #endif

        // Mute through Apple's voice processing. It is fast, iOS plays its own mute and
        // unmute tones in the ear, and it can still tell when a muted person is speaking.
        try? AudioManager.shared.set(microphoneMuteMode: .voiceProcessing)
        AudioManager.shared.capturePostProcessingDelegate = gate
        AudioManager.shared.onMutedSpeechActivity = { [weak self] _, event in
            Task { @MainActor in self?.mutedSpeech(event) }
        }
        applyAudioSessionPreference()
        engineWatch.onStop = { [weak self] in
            Task { @MainActor in self?.audioEngineStopped() }
        }
        AudioManager.shared.set(engineObservers: [engineWatch, AudioManager.shared.audioSession, AudioManager.shared.mixer])

        // In PTT the talk button is the only gate. A mute saved from another mode would make it a dead button.
        if mode == .ptt, isMuted {
            isMuted = false
            Preferences.isMuted = false
        }

        gate.onReport = { [weak self] report in
            Task { @MainActor in self?.gateReported(report) }
        }
        syncGate()

        MuteIntentBridge.handler = { [weak self] in self?.buttonPressed() }
        activity.endAll()

        watch.onCommand = { [weak self] command in self?.watchCommand(command) }
        watch.onUnreachable = { [weak self] in self?.releaseWatchHolds("the Watch went out of reach") }
        watch.start()

        let center = NotificationCenter.default
        center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
            let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
            let reason = note.userInfo?[AVAudioSessionInterruptionReasonKey] as? UInt
            let options = note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt
            Task { @MainActor in
                self?.log.info("Interruption notice: reason \(reason.map(String.init) ?? "none"), options \(options.map(String.init) ?? "none")")
                self?.audioInterrupted(raw.flatMap(AVAudioSession.InterruptionType.init))
            }
        }
        center.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in
                self?.hasBeenOnScreen = true
                self?.tryAutoJoin()
            }
        }
        center.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] note in
            let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
            Task { @MainActor in self?.routeChanged(raw.flatMap(AVAudioSession.RouteChangeReason.init)) }
        }

        browser.onChange = { [weak self] boats in
            self?.boats = boats
            self?.tryAutoJoin()
        }
        browser.onProblem = { [weak self] message in self?.searchProblem = message }
        browser.start()

        phase = displayName.isEmpty ? .needsName : (Preferences.isOff ? .off : .looking)
        UIDevice.current.isBatteryMonitoringEnabled = true
        micWatchTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(2))
                self?.checkMicrophone()
            }
        }
        startTestReports()
    }

    /// The app is being closed, for example swiped away in the app switcher.
    /// Take the card off the lock screen and tell the server, so neither claims we are still here.
    func willTerminate() {
        log.info("Closing: leaving the boat")
        let room = room
        ActivityController.endAllBeforeExit { await room.disconnect() }
    }

    /// The app came to the foreground.
    func becameActive() {
        guard hasStarted else { return }
        hasBeenOnScreen = true
        publishState() // a Live Activity can only be started from the foreground
        retryDelay = 3
        // Being opened is proof that whatever interrupted the audio is over, told or not.
        if mutedBeforeInterruption != nil { audioInterrupted(.ended) }
        recoverMicrophone("the app came on screen", force: true) // only here will iOS start a microphone
        tryAutoJoin()
    }

    // MARK: - Things the person does

    func setDisplayName(_ name: String) {
        let trimmed = name.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard !trimmed.isEmpty, trimmed != displayName else { return }
        displayName = trimmed
        Preferences.displayName = trimmed
        if phase == .needsName {
            phase = .looking
            tryAutoJoin()
        } else if phase.isAboard, let boat = currentBoat {
            join(boat, channel: channel) // a new token carries the new name
        }
    }

    /// Pick a boat from the list. It becomes the boat to join on sight from now on.
    func choose(_ boat: Boat) {
        wantedBoat = boat.name
        Preferences.boatName = boat.name
        retryDelay = 3
        join(boat)
    }

    /// Switch Vela off: off the intercom, no microphone, no rejoining, until `turnOn()`.
    /// The boat is kept, which is what sets this apart from `leave()`.
    func turnOff() {
        guard phase != .off, phase != .needsName else { return }
        let boat = wantedBoat
        leave()
        wantedBoat = boat
        Preferences.boatName = boat
        Preferences.isOff = true
        phase = .off
        log.info("Vela off")
        publishState()
    }

    /// Switch Vela on again: back to joining the kept boat on sight.
    func turnOn() {
        guard phase == .off else { return }
        Preferences.isOff = false
        phase = .looking
        retryDelay = 3
        log.info("Vela on")
        tryAutoJoin()
        publishState()
    }

    /// Leave the boat and stop joining it on sight.
    func leave() {
        wantedBoat = nil
        Preferences.boatName = nil
        Preferences.isOff = false
        joinGeneration += 1
        joinTask?.cancel()
        joinTask = nil
        retryTask?.cancel()
        phase = .looking
        problem = nil
        notice = nil
        boatName = ""
        currentBoat = nil
        talkers = []
        isMicUnavailable = false
        isHeadsetMuted = false
        isForceMuted = false
        clearRecording()
        isAsking = false
        isAskGateOpen = false
        askGateTask?.cancel()
        askReplyTask?.cancel()
        isCoughing = false
        watchHolds = []
        keepsAudioAlive = false
        lostBoatAt = nil
        syncGate()
        Task {
            await room.disconnect()
            try? AudioManager.shared.stopLocalRecording() // in case it was being kept alive for a lost boat
            try? await AudioManager.shared.setRecordingAlwaysPreparedMode(false)
        }
        publishState()
    }

    func toggleMute() {
        // Only the captain releases a force mute. Say so in the ear, since the press came blind.
        if isForceMuted {
            tones.say("Muted by the captain", after: .reminder)
            return
        }
        // Nothing the app does can unmute a headset. Say so, and do not stack a second mute on top.
        if isHeadsetMuted, !isMuted {
            tones.say("Muted on the headset", after: .reminder)
            return
        }
        setMuted(!isMuted)
    }

    func setMuted(_ muted: Bool) {
        guard muted != isMuted else { return }
        if !muted, isForceMuted {
            log.info("Unmute refused: muted by the captain")
            return
        }
        isMuted = muted
        Preferences.isMuted = muted
        log.info("Muted \(muted)")
        mutedTalk.reset()
        lastReminder = .distantPast // each new mute earns its own reminder
        if !muted, notice == .youreMuted { notice = nil }
        syncGate()
        applyMicState()
        stateChanged()
    }

    func cycleMode() {
        mode = mode.next
        Preferences.mode = mode
        log.info("Mode \(self.mode.label)")
        isTalkHeld = false
        isTalkLatched = false
        isTalking = false
        // In PTT the talk button is the only gate, so a leftover mute would make it a dead button.
        if mode == .ptt, isMuted { setMuted(false) }
        // A force mute holds in every mode: in Open and VOX as a mute, in PTT by keeping the talk gate shut.
        if mode != .ptt, isForceMuted, !isMuted { setMuted(true) }
        syncGate()
        stateChanged()
    }

    func cycleChannel() {
        guard phase == .connected, channels.count > 1, let boat = currentBoat,
              let index = channels.firstIndex(of: channel)
        else { return }
        join(boat, channel: channels[(index + 1) % channels.count])
    }

    /// PTT: the on-screen talk button went down or came up.
    func setTalkHeld(_ held: Bool) {
        guard mode == .ptt, held != isTalkHeld else { return }
        isTalkHeld = held
        if held { isTalkLatched = false } // holding takes over from a latch
        updateTalking()
    }

    /// Takes effect by rejoining, because listening statistics are switched on when the room is joined.
    func setTestMode(_ on: Bool) {
        guard on != isTestMode else { return }
        isTestMode = on
        Preferences.isTestMode = on
        log.info("Test mode \(on)")
        startTestReports()
        if phase.isAboard, let boat = currentBoat { join(boat, channel: channel) }
    }

    /// Takes effect by rejoining, because the microphone's track is published with these settings.
    func setSuppressesSilence(_ on: Bool) {
        guard on != suppressesSilence else { return }
        suppressesSilence = on
        Preferences.suppressesSilence = on
        if phase.isAboard, let boat = currentBoat { join(boat, channel: channel) }
    }

    func setSendsRedundancy(_ on: Bool) {
        guard on != sendsRedundancy else { return }
        sendsRedundancy = on
        Preferences.sendsRedundancy = on
        if phase.isAboard, let boat = currentBoat { join(boat, channel: channel) }
    }

    func setMarksVoice(_ on: Bool) {
        guard on != marksVoice else { return }
        marksVoice = on
        Preferences.marksVoice = on
        if phase.isAboard, let boat = currentBoat { join(boat, channel: channel) }
    }

    func setUsesSpeakerWithoutHeadset(_ on: Bool) {
        usesSpeakerWithoutHeadset = on
        Preferences.usesSpeakerWithoutHeadset = on
        applyAudioSessionPreference()
    }

    /// The lock-screen button: one press, no looking.
    private func buttonPressed() {
        guard phase.isAboard else { return }
        if mode == .ptt {
            isTalkLatched.toggle()
            tones.play(isTalkLatched ? .rising : .low)
            updateTalking()
        } else {
            toggleMute()
        }
    }

    /// The cough switch: muted for as long as the Watch's button is held, in Open and VOX.
    /// Only the gate closes; the track and the saved mute are left as they were.
    func setCoughHeld(_ held: Bool) {
        guard held != isCoughing else { return }
        guard !held || mode != .ptt else { return } // in PTT a hold is talk, not a cough
        isCoughing = held
        log.info("Cough switch \(held ? "held" : "released")")
        syncGate()
        stateChanged()
    }

    /// Hold-to-ask: for as long as the Watch's Ask button is held, the crew cannot hear you.
    /// The assistant and its own track come in Stage 4; until then this is the half that
    /// concerns the crew, with a cue in the ear and a listening state on the screen.
    func setAsking(_ on: Bool) {
        guard on != isAsking, phase.isAboard || !on else { return }
        isAsking = on
        isAskGateOpen = false
        askGateTask?.cancel()
        log.info("Asking \(on)")
        tellBoat(asking: on)
        if on {
            tones.play(.listening)
            notice = .asking
            askReplyTask?.cancel()
            askGateTask = Task { [weak self] in
                try? await Task.sleep(for: .seconds(Self.askGateDelay))
                guard !Task.isCancelled, let self, self.isAsking else { return }
                self.isAskGateOpen = true
                self.syncGate()
            }
        } else {
            if notice == .asking { notice = nil }
            // The reply is the acknowledgement. No reply means the assistant is not running.
            askReplyTask = Task { [weak self] in
                try? await Task.sleep(for: .seconds(Self.askReplyWait))
                guard !Task.isCancelled, let self else { return }
                self.log.info("Vela did not answer")
                self.tones.say("Vela didn't answer", after: .low)
            }
        }
        syncGate()
        applyMicState() // the track carries audio while asking, whatever the mute
        stateChanged()
    }

    private func tellBoat(asking: Bool) {
        guard room.connectionState == .connected else { return }
        let room = room, log = log
        Task {
            do {
                try await room.localParticipant.set(attributes: [Self.askingAttribute: asking ? "1" : ""])
            } catch {
                log.error("The boat was not told asking is \(asking): \(String(describing: error))")
            }
        }
    }

    /// A message from the assistant: words for this ear, and anything it was asked to do.
    private func assistantSaid(_ data: Data) {
        guard let message = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        askReplyTask?.cancel()
        if let words = message["say"] as? String, !words.isEmpty {
            log.info("Vela says: \(words)")
            tones.say(words, after: .rising)
            show(.assistant(words), for: 8)
        }
        if let muted = message["mute"] as? Bool { setMuted(muted) }
        if let wanted = message["channel"] as? String, channels.contains(wanted), wanted != channel {
            // After the words: a rejoin restarts the audio, and would cut them off.
            Task { [weak self] in
                try? await Task.sleep(for: .seconds(1.5))
                guard let self, self.phase == .connected, let boat = self.currentBoat, wanted != self.channel else { return }
                self.join(boat, channel: wanted)
            }
        }
    }

    /// A command from the Watch. Holds are remembered so they can be let go if the Watch disappears.
    private func watchCommand(_ command: WatchCommand) {
        if command.isDown { watchHolds.insert(command) }
        if let down = WatchCommand.allCases.first(where: { $0.release == command }) { watchHolds.remove(down) }
        switch command {
        case .button: buttonPressed()
        case .talkDown: setTalkHeld(true)
        case .talkUp: setTalkHeld(false)
        case .coughDown: setCoughHeld(true)
        case .coughUp: setCoughHeld(false)
        case .askDown: setAsking(true)
        case .askUp: setAsking(false)
        case .nextChannel: cycleChannel()
        case .nextMode: cycleMode()
        case .power: phase == .off ? turnOn() : turnOff()
        case .refresh: publishState()
        }
    }

    /// Nothing the Watch held down may stay held once the Watch is gone.
    private func releaseWatchHolds(_ why: String) {
        guard !watchHolds.isEmpty else { return }
        log.info("Letting go of what the Watch held, \(watchHolds.map(\.rawValue).sorted().joined(separator: ", ")): \(why)")
        for held in watchHolds {
            if let release = held.release { watchCommand(release) }
        }
        watchHolds = []
    }

    /// The boat says whether the captain has this phone muted, as an attribute on its seat.
    private func syncForcedMute() {
        guard phase.isAboard else { return }
        let forced = room.localParticipant.attributes["forced_mute"] == "1"
        guard forced != isForceMuted else { return }
        isForceMuted = forced
        log.info("Force mute \(forced ? "on" : "off")")
        if forced {
            if mode == .ptt {
                isTalkHeld = false
                isTalkLatched = false
            } else if !isMuted {
                isMuted = true
                Preferences.isMuted = true
                mutedTalk.reset()
                lastReminder = .distantPast
            }
            updateTalking()
            show(.forceMuted, for: 3600)
            tones.say("Muted by the captain", after: .forced)
            watch.send(.forceMuted)
        } else {
            if notice == .forceMuted { show(.forceMuteReleased, for: 10) }
            tones.say("You can unmute", after: .rising)
            watch.send(.forceMuteReleased)
        }
        syncGate()
        applyMicState()
        stateChanged()
    }

    /// The boat says in the room's metadata whether it is recording: the session's id, or false.
    /// `answerAgain` after a fresh seat on the boat, which has forgotten the last answer.
    private func syncRecording(answerAgain: Bool = false) {
        guard phase.isAboard, room.connectionState == .connected else { return }
        let said = (room.metadata?.data(using: .utf8))
            .flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }?["recording"]
        if let id = said as? String, !id.isEmpty {
            recordingLostTask?.cancel()
            recordingLostTask = nil
            let isNews = id != recordingID
            recordingID = id
            isRecording = true
            if isNews {
                log.info("The boat is recording: session \(id)")
                tones.say("Recording is on", after: .forced)
                stateChanged()
            }
            if isNews || answerAgain { tellBoat(showingRecording: id) }
        } else if recordingID != nil {
            if said != nil {
                recordingEnded()
            } else if recordingLostTask == nil {
                // The audio server restarted and lost the notice. If it is still recording, the control
                // service says so again within seconds; until then the notice stays up.
                recordingLostTask = Task { [weak self] in
                    try? await Task.sleep(for: .seconds(10))
                    guard !Task.isCancelled else { return }
                    self?.recordingEnded()
                }
            }
        }
    }

    private func recordingEnded() {
        clearRecording()
        log.info("The boat stopped recording")
        tones.say("Recording is off", after: .low)
        tellBoat(showingRecording: "")
        stateChanged()
    }

    private func clearRecording() {
        recordingLostTask?.cancel()
        recordingLostTask = nil
        recordingID = nil
        isRecording = false
    }

    private func tellBoat(showingRecording id: String) {
        guard room.connectionState == .connected else { return }
        let room = room, log = log
        Task {
            do {
                try await room.localParticipant.set(attributes: [Self.recordingShownAttribute: id])
            } catch {
                log.error("The boat was not told the recording notice is up: \(String(describing: error))")
            }
        }
    }

    private func updateTalking() {
        let talking = (isTalkHeld || isTalkLatched) && !isForceMuted
        guard talking != isTalking else { return }
        isTalking = talking
        log.info("Talking \(talking)")
        syncGate()
        stateChanged()
    }

    // MARK: - Joining

    private func tryAutoJoin() {
        // iOS can start the app unseen, for example from the lock-screen button after
        // the app was closed. It will not give that app a microphone, and it suspends it
        // within a minute, so joining would only put a ghost on the roster. Wait to be opened.
        if !hasBeenOnScreen { hasBeenOnScreen = UIApplication.shared.applicationState == .active }
        #if targetEnvironment(simulator)
        // `-joinUnseen YES` lets a phone the Watch started in the background join anyway. The
        // simulator has no rule against it, and the Watch's UI tests start the phone that way.
        if !hasBeenOnScreen, UserDefaults.standard.bool(forKey: "joinUnseen") { hasBeenOnScreen = true }
        #endif
        guard hasBeenOnScreen else { return }
        guard phase == .looking, joinTask == nil, let wantedBoat,
              let boat = boats.first(where: { $0.name == wantedBoat })
        else { return }
        join(boat)
    }

    private func scheduleRetry() {
        retryTask?.cancel()
        let delay = retryDelay
        retryDelay = min(retryDelay * 2, 30)
        retryTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(delay))
            guard !Task.isCancelled else { return }
            self?.tryAutoJoin()
        }
    }

    /// `restartingAudio` also stops the microphone pipeline that is otherwise kept warm between
    /// connections, so the audio engine and session start again from nothing.
    private func join(_ boat: Boat, channel requested: String? = nil, restartingAudio: Bool = false) {
        joinGeneration += 1
        let generation = joinGeneration
        joinTask?.cancel()
        retryTask?.cancel()
        phase = .joining(boat.name)
        problem = nil
        if restartingAudio { keepsAudioAlive = false } // the engine is meant to stop this time
        log.info("Joining \(boat.name) at \(boat.host). Audio: \(audioSummary)")

        joinTask = Task { [weak self] in
            guard let self else { return }
            do {
                guard await LiveKitSDK.ensureDeviceAccess(for: [.audio]) else {
                    throw ControlError(message: "Vela needs the microphone. Allow it in Settings.")
                }
                let ticket = try await ControlClient.join(boat: boat,
                                                          deviceID: Preferences.deviceID,
                                                          name: displayName,
                                                          channel: requested ?? Preferences.channel)
                guard generation == joinGeneration else { return }

                stopRestoringMicrophone()
                if room.connectionState != .disconnected { await room.disconnect() }
                if restartingAudio {
                    try? AudioManager.shared.stopLocalRecording() // it may have been kept alive for a lost boat
                    try? await AudioManager.shared.setRecordingAlwaysPreparedMode(false)
                }
                guard generation == joinGeneration else { return }

                let connect = ConnectOptions(reconnectAttempts: 60, isDscpEnabled: marksVoice)
                let options = RoomOptions(
                    defaultAudioCaptureOptions: AudioCaptureOptions(echoCancellation: true, autoGainControl: true, noiseSuppression: true),
                    defaultAudioPublishOptions: micPublishOptions,
                    reportRemoteTrackStatistics: isTestMode // what this phone hears, for the test bench
                )
                try await room.connect(url: ticket.livekitURL, token: ticket.token, connectOptions: connect, roomOptions: options)
                guard generation == joinGeneration else { return }

                // A microphone that will not start is not a reason to leave: stay and listen.
                // Leaving and rejoining would only fail the same way, over and over.
                let micStarted = await startMicrophone()
                guard generation == joinGeneration else { return }
                isMicUnavailable = !micStarted
                keepsAudioAlive = micStarted
                lostBoatAt = nil
                if micStarted {
                    if notice == .micUnavailable { notice = nil }
                } else {
                    notice = .micUnavailable
                    tones.play(.warning)
                }
                retryDelay = 3

                currentBoat = boat
                boatName = ticket.boat
                channels = ticket.channels
                channel = ticket.channel
                Preferences.channel = ticket.channel
                joinTask = nil
                joinCount += 1
                lastGateReport = Date()
                phase = .connected
                publishMicState()
                log.info("Joined \(ticket.boat) on \(ticket.channel), muted \(self.isMuted), microphone \(micStarted)")
                log.info("Audio after joining: \(audioSummary)")
                log.info("Sending with silence suppression \(suppressesSilence ? "on" : "off"), redundancy \(sendsRedundancy ? "on" : "off"), voice marking \(marksVoice ? "on" : "off")")
                tones.play(.joined)
                stateChanged()
                syncForcedMute()
                syncRecording(answerAgain: true)
            } catch {
                guard generation == joinGeneration else { return }
                log.error("Join failed: \(String(describing: error))")
                joinTask = nil
                await room.disconnect()
                guard generation == joinGeneration else { return }
                phase = .looking
                problem = "Could not join \(boat.name). \(error.localizedDescription)"
                stateChanged()
                scheduleRetry()
            }
        }
    }

    // MARK: - Audio

    /// Publishes the microphone, muted if that is the saved state. False if iOS refused.
    private func startMicrophone() async -> Bool {
        #if targetEnvironment(simulator)
        // `-micFailures 2` makes the first two starts fail, to rehearse a phone that joins while locked.
        let failuresLeft = UserDefaults.standard.integer(forKey: "micFailures") - simulatedMicFailures
        if failuresLeft > 0 {
            simulatedMicFailures += 1
            log.error("Microphone did not start: simulated failure")
            return false
        }
        #endif
        do {
            // The gate is already closed if muted, so nothing leaks between publishing and muting.
            // The options are passed here as well as in the room's defaults. Left to the defaults,
            // the SDK (2.19.0) follows up with a list of the track's features that leaves them out,
            // and the audio server then switches silence suppression back on.
            try await room.localParticipant.setMicrophone(enabled: true, publishOptions: micPublishOptions)
            if isMuted { try await room.localParticipant.setMicrophone(enabled: false) }
            // Keeps the microphone pipeline warm between connections, which also keeps
            // the app alive in a pocket while it waits for the boat to come back.
            try? await AudioManager.shared.setRecordingAlwaysPreparedMode(true)
            if isTestMode { await room.localParticipant.audioTracks.first?.track?.set(reportStatistics: true) }
            return true
        } catch {
            log.error("Microphone did not start: \(String(describing: error))")
            return false
        }
    }

    // MARK: - Watching the microphone

    /// Every two seconds: is the microphone still delivering audio? Nothing else says so reliably.
    /// An interruption or a lost input stops it without an error, and the screen would go on saying LIVE.
    private func checkMicrophone() {
        guard phase == .connected else {
            lastGateReport = Date()
            releaseAudioIfBoatStaysLost()
            return
        }
        let isOnScreen = UIApplication.shared.applicationState == .active
        if isMicUnavailable {
            if isOnScreen || Date() < mayRecoverUnseenUntil { recoverMicrophone("it is still off") }
            return
        }
        // A muted microphone delivers nothing, so there is nothing to watch.
        guard !isMuted else {
            lastGateReport = Date()
            return
        }
        guard Date().timeIntervalSince(lastGateReport) > 5 else { return }

        log.error("The microphone stopped delivering audio: \(audioSummary)")
        isMicUnavailable = true
        isHeadsetMuted = false
        notice = .micUnavailable
        tones.play(.warning)
        publishMicState()
        stateChanged()
        if isOnScreen || Date() < mayRecoverUnseenUntil { recoverMicrophone("it stopped") }
    }

    /// Gets a stopped microphone back by leaving and rejoining with the audio started from nothing.
    /// Nothing gentler is known to work after an interruption.
    private func recoverMicrophone(_ why: String, force: Bool = false) {
        guard isMicUnavailable, phase == .connected, let boat = currentBoat else { return }
        guard force || Date().timeIntervalSince(lastMicRecovery) >= micRecoveryDelay else { return }
        lastMicRecovery = Date()
        micRecoveryDelay = min(micRecoveryDelay * 2, 60)
        log.info("Restarting the audio to get the microphone back: \(why)")
        join(boat, channel: channel, restartingAudio: true)
    }

    /// The audio engine stopped. If that is because the boat went away, start it again at once.
    ///
    /// When the last connection to the audio server closes, WebRTC stops recording and playing,
    /// and the engine with them. iOS will not start a stopped engine for an app that is not on
    /// screen (the rejoin then fails with error -3001), and it suspends an app whose engine stays
    /// stopped. So the microphone is started again here, sending nowhere, and the phone in a
    /// pocket stays awake and ready to rejoin. Keeping recording "always prepared" is not enough:
    /// that keeps the engine built, not running.
    private func audioEngineStopped() {
        guard keepsAudioAlive, wantedBoat != nil else { return }
        let log = log
        Task.detached { [weak self] in
            // The engine also stops for a moment whenever it is rearranged. Leave that alone.
            guard !AudioManager.shared.isEngineRunning else { return }
            do {
                try AudioManager.shared.startLocalRecording()
                log.info("The audio engine stopped. Started it again to stay ready: engine \(AudioManager.shared.isEngineRunning ? "running" : "stopped")")
                await self?.matchSystemMute("the audio engine was started again")
            } catch {
                log.error("The audio engine stopped and would not start again: \(String(describing: error))")
            }
        }
    }

    /// Half an hour after the boat was lost, stop waiting with the microphone open.
    /// The app is then suspended like any other, and rejoins when it is next opened.
    private func releaseAudioIfBoatStaysLost() {
        guard keepsAudioAlive, let lostBoatAt, Date().timeIntervalSince(lostBoatAt) > Self.keepAliveLimit else { return }
        keepsAudioAlive = false
        self.lostBoatAt = nil
        log.info("The boat has been gone for \(Int(Self.keepAliveLimit / 60)) minutes. Letting the audio go; open Vela to rejoin")
        Task {
            try? AudioManager.shared.stopLocalRecording()
            try? await AudioManager.shared.setRecordingAlwaysPreparedMode(false)
        }
    }

    /// Tells the boat what state the microphone is in, without touching the audio.
    /// The roster and the other phones show anything but "live" as muted.
    private func publishMicState() {
        guard room.connectionState == .connected else { return }
        let value = isMicUnavailable ? "off" : (isHeadsetMuted ? "headset-muted" : "live")
        let room = room, log = log
        Task {
            do {
                try await room.localParticipant.set(attributes: ["mic": value])
            } catch {
                log.error("The boat was not told the microphone is \(value): \(String(describing: error))")
            }
        }
    }

    /// How the microphone's audio is encoded and sent.
    private var micPublishOptions: AudioPublishOptions {
        AudioPublishOptions(encoding: AudioEncoding(maxBitrate: 32000), dtx: suppressesSilence, red: sendsRedundancy)
    }

    /// Hands-free profile only: it is what gives us the headset's microphone.
    private var sessionOptions: AVAudioSession.CategoryOptions {
        var options: AVAudioSession.CategoryOptions = [.allowBluetoothHFP]
        if usesSpeakerWithoutHeadset { options.insert(.defaultToSpeaker) }
        return options
    }

    private func applyAudioSessionPreference() {
        AudioManager.shared.sessionConfiguration = AudioSessionConfiguration(category: .playAndRecord,
                                                                             categoryOptions: sessionOptions,
                                                                             mode: .voiceChat)
    }

    private func syncGate() {
        // Asking with the gate open: the microphone goes to Vela whatever the mode or the mute;
        // the crew's phones have this seat turned down.
        let asking = isAsking && isAskGateOpen
        let mode = asking ? TalkMode.open : mode, isMuted = isMuted && !asking, isTalking = isTalking || asking
        let isHeldQuiet = isCoughing || (isAsking && !isAskGateOpen)
        gate.update {
            $0.mode = mode
            $0.isMuted = isMuted
            $0.isTalking = isTalking
            $0.isHeldQuiet = isHeldQuiet
        }
    }

    /// Pushes the wanted mute state to the published track. Always applies the latest
    /// value, so quick presses settle on the right answer.
    private func applyMicState() {
        // While the track is being put back, only the gate mutes. This runs again once it is back.
        guard room.connectionState == .connected, !isMicUnavailable, micRestoreTask == nil else { return }
        Task {
            try? await room.localParticipant.setMicrophone(enabled: !self.isMuted || self.isAsking, publishOptions: self.micPublishOptions)
            self.matchSystemMute("the microphone was set")
        }
    }

    /// Makes iOS's own microphone mute agree with the wanted one.
    ///
    /// The SDK (2.19.0) sets it when a published track is muted or unmuted. It is lost when the
    /// audio engine is started again with no track to go by: after a long dropout the SDK leaves a
    /// muted track down, and Vela restarts the engine to stay awake. The engine then runs unmuted,
    /// and iOS stops saying when a muted person speaks. On 2026-12-17 a phone stayed muted for
    /// 1 h 43 min after a dropout with no reminder. Nothing was sent: the track was down.
    private func matchSystemMute(_ why: String) {
        guard hasStarted, !isMicUnavailable else { return }
        let wanted = isMuted && !isAsking
        let log = log
        Task.detached {
            guard AudioManager.shared.isEngineRunning, AudioManager.shared.isMicrophoneMuted != wanted else { return }
            AudioManager.shared.isMicrophoneMuted = wanted
            let now = AudioManager.shared.isMicrophoneMuted
            if now == wanted {
                log.info("Set the system's microphone mute \(wanted ? "on" : "off"): \(why)")
            } else {
                log.error("The system's microphone mute would not go \(wanted ? "on" : "off"): \(why)")
            }
        }
    }

    /// Waits for the SDK to finish publishing the microphone again after a full reconnect, then
    /// applies the wanted mute state.
    ///
    /// The SDK (2.19.0) takes the old track down and publishes it again in a task of its own, after
    /// it has said the link is back. Asking for the microphone while there is no track makes a second
    /// one, and the SDK then brings every one of them back after the next long dropout. On 2026-12-16
    /// a phone ended up sending four copies of one voice.
    private func restoreMicrophone() {
        let old = Set(micTracksAtDrop.map(\.sid))
        let returns = micTracksAtDrop.contains { !$0.isMuted } // the SDK leaves a muted track down
        micTracksAtDrop = []
        micRestoreTask?.cancel()
        micRestoreTask = Task { [weak self] in
            let deadline = Date().addingTimeInterval(10)
            while let self, !Task.isCancelled, self.room.connectionState == .connected {
                let now = self.room.localParticipant.localAudioTracks
                if !now.contains(where: { old.contains($0.sid) }), !returns || !now.isEmpty { break }
                if Date() > deadline {
                    self.log.error("The microphone was not published again within 10 s of reconnecting")
                    break
                }
                try? await Task.sleep(for: .milliseconds(50))
            }
            guard let self, !Task.isCancelled else { return }
            self.micRestoreTask = nil
            self.dropExtraMicrophones()
            self.applyMicState()
        }
    }

    private func stopRestoringMicrophone() {
        micRestoreTask?.cancel()
        micRestoreTask = nil
    }

    /// One person, one track. A safety net: any more are copies of the same voice.
    private func dropExtraMicrophones() {
        guard micRestoreTask == nil else { return }
        let tracks = room.localParticipant.localAudioTracks
        guard tracks.count > 1, let keep = tracks.first(where: { !$0.isMuted }) ?? tracks.first else { return }
        log.error("The microphone was published \(tracks.count) times. Keeping one")
        let me = room.localParticipant, log = log
        Task {
            for extra in tracks where extra.sid != keep.sid {
                do { try await me.unpublish(publication: extra) } catch {
                    log.error("An extra microphone track would not go: \(String(describing: error))")
                }
            }
        }
    }

    private func gateReported(_ report: MicGate.Report) {
        meter.levelDB = report.levelDB
        meter.isGateOpen = report.isOpen

        lastGateReport = Date()
        if !isMicUnavailable { micRecoveryDelay = 10 }
        logLevels(report)
        testMicPeakDB = max(testMicPeakDB, report.levelDB)
        // The microphone and the loudspeaker run off one clock in the phone, so a stall here is
        // a stall in what is heard as well. Muting stops and starts the audio, so not then.
        if !isMuted {
            testAudioStall = max(testAudioStall, report.stallSeconds)
            if report.stallSeconds >= 0.1 {
                log.error("The audio stood still for \(Int(report.stallSeconds * 1000)) ms")
            }
        }

        // A headset muted on its own boom sends next to nothing, and the phone is never told.
        // A second and a half below the faint level on a headset microphone is taken as that
        // mute. It ends at the first block clearly above it; the gap between the two levels
        // keeps a stray click from flipping the state. On any other microphone, pure silence
        // is a fault to warn about.
        let isLive = !isMuted && !isMicUnavailable && phase == .connected
        if isHeadsetMuted {
            if !isLive || report.levelDB > MicGate.faintLevelDB + 6 { setHeadsetMuted(false) }
        } else if isLive, report.faintSeconds >= 1.5, isOnHeadsetMicrophone {
            setHeadsetMuted(true)
        }

        let looksDead = isLive && !isHeadsetMuted && report.silentSeconds >= 5
        if looksDead, notice == nil {
            notice = .deadMic
            tones.play(.warning)
        } else if !looksDead, notice == .deadMic {
            notice = nil
        }
    }

    private var isOnHeadsetMicrophone: Bool {
        #if targetEnvironment(simulator)
        // `-pretendHeadset YES` rehearses a muted headset: with no audio device, every microphone is silent.
        if UserDefaults.standard.bool(forKey: "pretendHeadset") { return true }
        #endif
        return AVAudioSession.sharedInstance().currentRoute.inputs.contains { $0.portType == .bluetoothHFP }
    }

    private func setHeadsetMuted(_ muted: Bool) {
        guard muted != isHeadsetMuted else { return }
        isHeadsetMuted = muted
        log.info("Headset mute \(muted ? "on" : "off")")
        // The audio track is left alone: muting it would blind the check that notices the headset coming back.
        publishMicState()
        stateChanged()
    }

    /// Every half minute, what the microphone has been delivering. It shows whether a quiet
    /// room ever reads as pure silence, which is what would make the headset check wrong.
    private func logLevels(_ report: MicGate.Report) {
        guard phase == .connected else {
            levelWindowStart = Date()
            return
        }
        levelFloorDB = min(levelFloorDB, report.levelDB)
        levelPeakDB = max(levelPeakDB, report.levelDB)
        levelLongestSilence = max(levelLongestSilence, report.silentSeconds)
        levelHistogram.add(report.histogram)
        if isHeadsetMuted { levelMutedReports += 1 }
        guard Date().timeIntervalSince(levelWindowStart) >= 30 else { return }
        log.info("Microphone over 30 s: quietest \(Int(levelFloorDB)) dB, loudest \(Int(levelPeakDB)) dB, "
            + "longest pure silence \(String(format: "%.1f", levelLongestSilence)) s, muted \(isMuted), "
            + "headset mute for \(String(format: "%.0f", Double(levelMutedReports) * 0.2)) s. Blocks by dB, \(levelHistogram.text)")
        levelHistogram = MicGate.Histogram()
        levelMutedReports = 0
        levelFloorDB = 0
        levelPeakDB = -120
        levelLongestSilence = 0
        levelWindowStart = Date()
    }

    /// iOS noticed speech while the microphone is muted.
    private func mutedSpeech(_ event: SpeechActivityEvent) {
        log.info("Speech while muted: \(String(describing: event))")
        // iOS ends a stretch of speech at every small pause, so the stretches are added up.
        let now = Date()
        switch event {
        case .started:
            mutedTalk.started(at: now)
            let wait = mutedTalk.remaining(at: now)
            Task { [weak self] in
                try? await Task.sleep(for: .seconds(wait))
                self?.remindIfTalkedEnough()
            }
        case .ended:
            mutedTalk.ended(at: now)
            remindIfTalkedEnough()
        }
    }

    private func remindIfTalkedEnough() {
        let now = Date()
        guard isMuted, phase.isAboard, mutedTalk.isEnough(at: now),
              now.timeIntervalSince(lastReminder) >= 60 // once, then quiet for a minute or until the next mute
        else { return }
        lastReminder = now
        mutedTalk.reset()
        log.info("Reminding: you're muted")
        show(.youreMuted, for: 6)
        tones.say("You're muted", after: .reminder)
        watch.send(.youreMuted)
    }

    private func show(_ notice: Notice, for seconds: Double) {
        self.notice = notice
        noticeTask?.cancel()
        noticeTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(seconds))
            guard !Task.isCancelled, self?.notice == notice else { return }
            self?.notice = nil
        }
    }

    /// A phone call or Siri took the audio: mute, and come back the way we were.
    private func audioInterrupted(_ type: AVAudioSession.InterruptionType?) {
        log.info("Audio interrupted: \(type == .began ? "began" : "ended")")
        guard phase.isAboard else { return }
        switch type {
        case .began:
            // Two reports of the same interruption must not overwrite what to come back to.
            if mutedBeforeInterruption == nil { mutedBeforeInterruption = isMuted }
            setMuted(true)
        case .ended:
            if mutedBeforeInterruption == false { setMuted(false) }
            mutedBeforeInterruption = nil
            // The microphone may not have come back with it. The watch finds out within seconds.
            lastGateReport = Date()
            mayRecoverUnseenUntil = Date().addingTimeInterval(25)
        default:
            break
        }
    }

    /// The state of the phone's audio, for the log.
    private var audioSummary: String {
        let session = AVAudioSession.sharedInstance()
        let inputs = session.currentRoute.inputs.map(\.portType.rawValue).joined(separator: "+")
        let outputs = session.currentRoute.outputs.map(\.portType.rawValue).joined(separator: "+")
        return "engine \(AudioManager.shared.isEngineRunning ? "running" : "stopped"), "
            + "\(session.category.rawValue)/\(session.mode.rawValue), \(Int(session.sampleRate)) Hz, "
            + "in \(inputs.isEmpty ? "none" : inputs), out \(outputs.isEmpty ? "none" : outputs)"
    }

    private func routeChanged(_ reason: AVAudioSession.RouteChangeReason?) {
        log.info("Audio route changed, reason \(reason?.rawValue ?? 0): \(audioSummary)")
        if !AVAudioSession.sharedInstance().currentRoute.inputs.isEmpty {
            // A microphone is there. If an interruption took it away and iOS never said it was
            // over, as happens when an iPad's case is closed and opened, this is the sign that it is.
            if mutedBeforeInterruption != nil, phase.isAboard { audioInterrupted(.ended) }
            if isMicUnavailable { mayRecoverUnseenUntil = Date().addingTimeInterval(25) }
        }
        guard reason == .oldDeviceUnavailable, phase.isAboard, !isMuted else { return }
        setMuted(true)
        show(.headsetGone, for: 10)
        tones.play(.warning)
    }

    // MARK: - State out to the rest of the phone

    private func stateChanged() {
        refreshTalkers()
        publishState()
    }

    private func refreshTalkers() {
        guard phase.isAboard else {
            talkers = []
            return
        }
        let me = room.localParticipant
        var list = [Talker(id: "me", name: displayName, isSpeaking: me.isSpeaking && !isSilent, isMuted: isSilent, isLocal: true)]
        let others = room.remoteParticipants.values.sorted {
            ($0.name ?? "").localizedCaseInsensitiveCompare($1.name ?? "") == .orderedAscending
        }
        for person in others {
            // Someone asking Vela is not talking to the crew: their seat is turned down here.
            let asking = person.attributes[Self.askingAttribute] == "1"
            for publication in person.audioTracks {
                if let track = publication.track as? RemoteAudioTrack, track.volume != (asking ? 0 : 1) { track.volume = asking ? 0 : 1 }
            }
            list.append(Talker(id: person.identity?.stringValue ?? UUID().uuidString,
                               name: person.name?.isEmpty == false ? person.name! : "Someone",
                               isSpeaking: person.isSpeaking && !asking,
                               isMuted: !person.isMicrophoneEnabled() || ["headset-muted", "off"].contains(person.attributes["mic"] ?? ""),
                               isLocal: false,
                               isAsking: asking))
        }
        talkers = list
        noticeIncomingTalk(list.filter { !$0.isLocal && $0.isSpeaking })
    }

    /// A tap on the wrist when someone starts talking after a quiet spell. Not for every
    /// sentence of a conversation: that would be a wrist buzzing all day.
    private func noticeIncomingTalk(_ speaking: [Talker]) {
        let now = Date()
        let ids = Set(speaking.map(\.id))
        let began = ids.subtracting(remoteSpeaking)
        if !began.isEmpty, now.timeIntervalSince(lastRemoteSpeechAt) >= Self.quietSpellForHaptic,
           let first = speaking.first(where: { began.contains($0.id) }) {
            watch.send(.incomingTalk, name: first.name)
        }
        if !ids.isEmpty { lastRemoteSpeechAt = now }
        remoteSpeaking = ids
    }

    /// The lock-screen Live Activity.
    private func publishState() {
        guard wantedBoat != nil, !boatName.isEmpty else {
            cardRefreshTask?.cancel()
            cardRefreshTask = nil
            activity.endAll()
            watch.send(watchState)
            watch.updateComplication(ComplicationState(boat: wantedBoat ?? "", isConnected: false, isMuted: true,
                                                       channel: "", updatedAt: Date()))
            return
        }
        // The card expires unless refreshed, so a crashed app cannot leave "Live" on the lock screen.
        if cardRefreshTask == nil {
            cardRefreshTask = Task { [weak self] in
                while !Task.isCancelled {
                    try? await Task.sleep(for: .seconds(ActivityController.refreshInterval))
                    guard !Task.isCancelled else { return }
                    self?.publishState()
                }
            }
        }
        let connected = phase == .connected
        activity.show(boat: boatName,
                      state: .init(isMuted: isSilent, isConnected: connected, channel: channel, mode: mode.label, isRecording: isRecording))
        watch.send(watchState)
        watch.updateComplication(ComplicationState(boat: boatName, isConnected: connected, isMuted: isSilent,
                                                   channel: channel, updatedAt: Date()))
    }

    private var isJoining: Bool {
        if case .joining = phase { return true }
        return false
    }

    /// Everything the Watch app draws.
    private var watchState: WatchState {
        let others = talkers.filter { !$0.isLocal }
        return WatchState(
            boat: boatName,
            wantedBoat: wantedBoat,
            needsOpening: !hasBeenOnScreen && wantedBoat != nil && phase != .off,
            isOff: phase == .off,
            // A rejoin, as for a channel change, keeps the buttons on the wrist: it is over in a second.
            isAboard: phase.isAboard || (isJoining && currentBoat != nil),
            isConnected: phase == .connected,
            isSilent: isSilent,
            isMuted: isMuted,
            isForceMuted: isForceMuted,
            isRecording: isRecording,
            isHeadsetMuted: isHeadsetMuted,
            isMicUnavailable: isMicUnavailable,
            isAsking: isAsking,
            isCoughing: isCoughing,
            isTalking: isTalking,
            mode: mode.rawValue,
            modeLabel: mode.label,
            channel: channel,
            canChangeChannel: channels.count > 1 && phase == .connected,
            notice: notice?.text,
            others: others.map(\.name),
            speaking: others.filter(\.isSpeaking).map(\.name),
            sentAt: Date()
        )
    }

    // MARK: - Connection events

    private func connectionChanged(to state: ConnectionState) {
        switch state {
        case .disconnected:
            // Only react when we did not ask for it: joins and leaves change the phase first.
            guard phase.isAboard else { return }
            log.error("Lost the boat: \(String(describing: self.room.disconnectError)). Audio: \(audioSummary)")
            dropCount += 1
            lostBoatAt = Date()
            isForceMuted = false // the boat says again on the next join
            phase = .looking
            problem = "Lost \(boatName). Rejoining when it is back in range."
            tones.play(.lost)
            stateChanged()
            scheduleRetry()
        case .reconnecting:
            reconnecting(true)
        default: // the end of a reconnect comes with its mode, in didCompleteReconnectWithMode
            break
        }
    }

    private func reconnecting(_ isReconnecting: Bool, mode: ReconnectMode = .quick) {
        if isReconnecting, phase == .connected {
            stopRestoringMicrophone()
            micTracksAtDrop = room.localParticipant.localAudioTracks
            log.error("The link dropped; reconnecting. Link quality was \(String(describing: quality))")
            phase = .reconnecting
            stateChanged()
        } else if !isReconnecting, phase == .reconnecting, room.connectionState == .connected {
            log.info("The link is back, \(mode == .full ? "after starting over" : "resumed")")
            phase = .connected
            lastGateReport = Date()
            if mode == .full { restoreMicrophone() } else { applyMicState() }
            syncRecording(answerAgain: mode == .full)
            stateChanged()
        }
    }
}

// MARK: - RoomDelegate

// LiveKit calls these off the main thread. Each one hops to the main actor and re-reads the room.
extension Intercom: RoomDelegate {
    nonisolated func room(_: Room, didUpdateConnectionState connectionState: ConnectionState, from _: ConnectionState) {
        Task { @MainActor in self.connectionChanged(to: connectionState) }
    }

    nonisolated func room(_: Room, didStartReconnectWithMode _: ReconnectMode) {
        Task { @MainActor in self.reconnecting(true) }
    }

    nonisolated func room(_: Room, didCompleteReconnectWithMode mode: ReconnectMode) {
        Task { @MainActor in self.reconnecting(false, mode: mode) }
    }

    nonisolated func room(_: Room, participant _: LocalParticipant, didPublishTrack _: LocalTrackPublication) {
        Task { @MainActor in self.dropExtraMicrophones() }
    }

    nonisolated func room(_: Room, didUpdateMetadata _: String?) {
        Task { @MainActor in self.syncRecording() }
    }

    nonisolated func room(_: Room, participantDidConnect _: RemoteParticipant) {
        Task { @MainActor in self.refreshTalkers() }
    }

    nonisolated func room(_: Room, participantDidDisconnect _: RemoteParticipant) {
        Task { @MainActor in self.refreshTalkers() }
    }

    nonisolated func room(_: Room, didUpdateSpeakingParticipants _: [Participant]) {
        Task { @MainActor in self.refreshTalkers() }
    }

    nonisolated func room(_: Room, participant _: Participant, didUpdateName _: String) {
        Task { @MainActor in self.refreshTalkers() }
    }

    nonisolated func room(_: Room, participant _: Participant, trackPublication _: TrackPublication, didUpdateIsMuted _: Bool) {
        Task { @MainActor in self.refreshTalkers() }
    }

    nonisolated func room(_: Room, participant: Participant, didUpdateAttributes _: [String: String]) {
        let isMe = participant is LocalParticipant
        Task { @MainActor in
            if isMe { self.syncForcedMute() } else { self.refreshTalkers() }
        }
    }

    nonisolated func room(_: Room, participant _: RemoteParticipant, didPublishTrack _: RemoteTrackPublication) {
        Task { @MainActor in self.refreshTalkers() }
    }

    nonisolated func room(_: Room, participant _: RemoteParticipant, didSubscribeTrack _: RemoteTrackPublication) {
        Task { @MainActor in self.refreshTalkers() } // an asker's seat is turned down as soon as it is heard
    }

    nonisolated func room(_: Room, participant _: RemoteParticipant?, didReceiveData data: Data, forTopic topic: String, encryptionType _: EncryptionType) {
        guard topic == Self.assistantTopic else { return }
        Task { @MainActor in self.assistantSaid(data) }
    }

    nonisolated func room(_: Room, participant: Participant, didUpdateConnectionQuality quality: ConnectionQuality) {
        guard participant is LocalParticipant else { return }
        Task { @MainActor in
            if quality != self.quality { self.log.info("Connection quality \(String(describing: quality)): \(self.audioSummary)") }
            self.quality = quality
        }
    }
}
