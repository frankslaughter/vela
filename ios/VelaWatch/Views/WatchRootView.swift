import SwiftUI

/// What the wrist sees: the big button when on a boat, a plain word when not.
struct WatchRootView: View {
    @EnvironmentObject private var phone: PhoneLink

    var body: some View {
        ZStack {
            Theme.background.ignoresSafeArea()
            if let state = phone.state, state.isAboard {
                TabView {
                    ControlPage(state: state)
                    ChannelPage(state: state)
                }
                .tabViewStyle(.verticalPage)
            } else {
                WaitingView(state: phone.state, isReachable: phone.isReachable)
            }
            if let problem = phone.problem {
                VStack {
                    Spacer()
                    Text(problem)
                        .font(.footnote.weight(.semibold))
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                        .background(Theme.warning, in: Capsule())
                        .foregroundStyle(.black)
                        .padding(.bottom, 6)
                }
                .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .foregroundStyle(.white)
        .animation(.easeOut(duration: 0.15), value: phone.problem)
    }
}

/// Not on a boat: say why, plainly. Off on purpose gets the button back on.
private struct WaitingView: View {
    @EnvironmentObject private var phone: PhoneLink
    let state: WatchState?
    let isReachable: Bool

    private var words: (title: String, detail: String, symbol: String) {
        if !isReachable, state == nil {
            return ("No iPhone", "Open Vela on your iPhone.", "iphone.slash")
        }
        if !isReachable {
            return ("iPhone out of reach", "Vela is not running on it, or it is too far away.", "iphone.slash")
        }
        if state?.isOff == true {
            return ("Vela is off", state?.wantedBoat.map { "Not on \($0)." } ?? "Not on the intercom.", "power")
        }
        if state?.needsOpening == true {
            return ("Open Vela on the iPhone", "It cannot use the microphone until it has been opened once.", "iphone")
        }
        if let boat = state?.wantedBoat {
            return ("Looking for \(boat)", "The phone joins it when it sees the boat's Wi-Fi.", "antenna.radiowaves.left.and.right")
        }
        return ("Not on a boat", "Pick a boat on the iPhone.", "sailboat")
    }

    var body: some View {
        let words = words
        VStack(spacing: 8) {
            Image(systemName: words.symbol)
                .font(.system(size: 34, weight: .semibold))
                .foregroundStyle(.white.opacity(0.7))
            Text(words.title)
                .font(.headline)
                .multilineTextAlignment(.center)
            Text(words.detail)
                .font(.footnote)
                .foregroundStyle(.white.opacity(0.7))
                .multilineTextAlignment(.center)
            if state?.isOff == true {
                Button { phone.send(.power) } label: {
                    Label("Turn on", systemImage: "power")
                        .font(.headline)
                        .frame(maxWidth: .infinity, minHeight: 44)
                }
                .buttonStyle(BigButtonStyle(color: Theme.live))
                .padding(.top, 4)
                .accessibilityIdentifier("power-button")
            }
        }
        .padding(.horizontal, 8)
    }
}

/// The first page: the big button, and the Ask button under it.
private struct ControlPage: View {
    @EnvironmentObject private var phone: PhoneLink
    let state: WatchState

    var body: some View {
        VStack(spacing: 6) {
            if state.isRecording == true {
                Label("Recording", systemImage: "record.circle.fill")
                    .font(.footnote.weight(.bold))
                    .foregroundStyle(.red)
            }
            BigButton(state: state)
            AskButton(state: state)
        }
        .padding(.horizontal, 4)
        .padding(.bottom, 2)
        .navigationTitle(state.boat)
        // Someone began talking on the channel: a pulse, and the name for a moment.
        .overlay(alignment: .top) {
            if let talker = phone.incomingTalker, Date().timeIntervalSince(talker.at) < 4 {
                TimelineView(.periodic(from: talker.at, by: 4)) { _ in
                    if Date().timeIntervalSince(talker.at) < 4 {
                        Label(talker.name, systemImage: "waveform")
                            .font(.footnote.weight(.semibold))
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(Theme.card, in: Capsule())
                            .transition(.opacity)
                    }
                }
            }
        }
    }
}

/// The mute toggle, or the talk button in PTT. It takes all the space it can get.
///
/// A tap toggles. A hold does the momentary thing for the mode: talk in PTT, and the cough
/// switch in Open and VOX, which mutes only while held. A press becomes a hold a fifth of a
/// second after the finger lands, which is what tells it from a tap, and in PTT that is how
/// long the microphone takes to open.
///
/// Touches are handled by hand, in `press`, because a Button's own tap cannot tell a tap from
/// the end of a hold. The Button is still there for Double Tap, on a Watch that has it: the
/// gesture presses the screen's primary action without touching it, and that is this button.
private struct BigButton: View {
    @EnvironmentObject private var phone: PhoneLink
    let state: WatchState
    @State private var press = Press()

    /// One touch on the button, from finger down to finger up.
    private struct Press {
        var began: Date?
        /// What the hold sent, once the press became one.
        var held: WatchCommand?
        var holdTask: Task<Void, Never>?
        /// A press becomes a hold after this long.
        static let holdAfter: TimeInterval = 0.2
    }

    private struct Look {
        var title: String
        var hint: String
        var symbol: String
        var color: Color
    }

    private var look: Look {
        if !state.isConnected {
            return Look(title: "OFFLINE", hint: "Getting the boat back", symbol: "wifi.slash", color: Theme.idle)
        }
        if state.isMicUnavailable {
            return Look(title: "MIC OFF", hint: "Open Vela on the phone", symbol: "mic.slash.fill", color: Theme.idle)
        }
        if state.isForceMuted {
            return Look(title: "MUTED", hint: "By the captain", symbol: "mic.slash.fill", color: Theme.forced)
        }
        if state.isHeadsetMuted {
            return Look(title: "MUTED", hint: "On the headset", symbol: "mic.slash.fill", color: Theme.muted)
        }
        if state.isAsking {
            return Look(title: "ASKING", hint: "Vela is listening", symbol: "waveform.and.mic", color: Theme.asking)
        }
        if state.isCoughing {
            return Look(title: "HUSHED", hint: "Let go to talk", symbol: "mic.slash.fill", color: Theme.muted)
        }
        switch state.mode {
        case "ptt":
            return state.isTalking
                ? Look(title: "TALKING", hint: "Let go to stop", symbol: "mic.fill", color: Theme.live)
                : Look(title: "HOLD TO TALK", hint: "Tap to latch", symbol: "mic.slash.fill", color: Theme.idle)
        default:
            return state.isMuted
                ? Look(title: "MUTED", hint: "Tap to unmute", symbol: "mic.slash.fill", color: Theme.muted)
                : Look(title: "LIVE", hint: "Tap to mute · hold to hush", symbol: "mic.fill", color: Theme.live)
        }
    }

    private var canAct: Bool { state.isConnected && !state.isMicUnavailable }

    var body: some View {
        let look = look
        Button {
            // Only Double Tap and assistive technologies reach this: a finger is handled below.
            guard canAct else { return }
            phone.send(.button)
        } label: {
            VStack(spacing: 4) {
                Image(systemName: look.symbol)
                    .font(.system(size: 30, weight: .semibold))
                Text(look.title)
                    .font(.system(size: 22, weight: .heavy, design: .rounded))
                    .minimumScaleFactor(0.5)
                    .lineLimit(1)
                Text(look.hint)
                    .font(.caption2)
                    .opacity(0.85)
                    .lineLimit(2)
                    .multilineTextAlignment(.center)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .padding(6)
        }
        .buttonStyle(BigButtonStyle(color: look.color, isPressed: press.began != nil))
        .frame(maxHeight: .infinity)
        .handGestureShortcut(.primaryAction, isEnabled: canAct)
        // Takes the touch before the Button does, so a tap and the end of a hold are told apart.
        .highPriorityGesture(
            DragGesture(minimumDistance: 0)
                .onChanged { _ in fingerDown() }
                .onEnded { _ in fingerUp() },
            isEnabled: canAct
        )
        .sensoryFeedback(.impact(weight: .heavy), trigger: state.isSilent)
        .animation(.easeOut(duration: 0.12), value: look.title)
        .accessibilityLabel(look.title.capitalized)
        .accessibilityHint(look.hint)
        .accessibilityIdentifier("big-button")
        // A button that goes away mid-hold never sees the finger lift. Let go for it.
        .onDisappear {
            press.holdTask?.cancel()
            press = Press()
            phone.releaseHolds("the big button went away")
        }
    }

    private func fingerDown() {
        guard press.began == nil else { return }
        press.began = Date()
        press.holdTask = Task {
            try? await Task.sleep(for: .seconds(Press.holdAfter))
            guard !Task.isCancelled, press.began != nil, press.held == nil else { return }
            let command: WatchCommand = state.mode == "ptt" ? .talkDown : .coughDown
            press.held = command
            phone.send(command)
        }
    }

    private func fingerUp() {
        guard press.began != nil else { return }
        press.holdTask?.cancel()
        if let held = press.held, let release = held.release {
            phone.send(release)
        } else {
            phone.send(.button) // a tap
        }
        press = Press()
    }
}

private struct BigButtonStyle: ButtonStyle {
    let color: Color
    var isPressed = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .background(color.opacity(configuration.isPressed || isPressed ? 0.75 : 1), in: RoundedRectangle(cornerRadius: 18))
    }
}

/// Hold to ask Vela. While held, the crew cannot hear you.
private struct AskButton: View {
    @EnvironmentObject private var phone: PhoneLink
    let state: WatchState
    @State private var isHeld = false

    private var canAct: Bool { state.isConnected && !state.isMicUnavailable }

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "sparkles")
            Text(state.isAsking ? "Listening" : "Hold to ask")
                .lineLimit(1)
        }
        .font(.footnote.weight(.semibold))
        .frame(maxWidth: .infinity, minHeight: 36)
        .background(state.isAsking ? Theme.asking : Theme.card, in: Capsule())
        .opacity(canAct ? 1 : 0.4)
        .contentShape(Capsule())
        .gesture(
            DragGesture(minimumDistance: 0)
                .onChanged { _ in
                    guard !isHeld else { return }
                    isHeld = true
                    phone.send(.askDown)
                }
                .onEnded { _ in
                    isHeld = false
                    phone.send(.askUp)
                },
            isEnabled: canAct
        )
        .onDisappear {
            isHeld = false
            phone.releaseHolds("the Ask button went away")
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Ask Vela")
        .accessibilityHint("Hold while you speak")
        .accessibilityAddTraits(.isButton)
        .accessibilityIdentifier("ask-button")
    }
}

/// The second page: channel and mode, and who is on the channel.
private struct ChannelPage: View {
    @EnvironmentObject private var phone: PhoneLink
    let state: WatchState
    @State private var isConfirmingOff = false

    var body: some View {
        VStack(spacing: 6) {
            SettingButton(title: "Channel", value: state.channel, symbol: "person.2.fill", enabled: state.canChangeChannel) {
                phone.send(.nextChannel)
            }
            SettingButton(title: "Mode", value: state.modeLabel, symbol: "waveform", enabled: state.isConnected) {
                phone.send(.nextMode)
            }
            Text(whoIsOn)
                .font(.caption2)
                .foregroundStyle(.white.opacity(0.7))
                .lineLimit(2)
                .multilineTextAlignment(.center)
                .frame(maxWidth: .infinity)
            // Off the intercom until turned on again, here or on the phone. Asked first: it is one swipe
            // from the big button, and a wet thumb should not take someone off the boat.
            Button { isConfirmingOff = true } label: {
                Label("Turn off", systemImage: "power")
                    .font(.footnote.weight(.semibold))
                    .frame(maxWidth: .infinity, minHeight: 36)
            }
            .buttonStyle(BigButtonStyle(color: Theme.card))
            .accessibilityIdentifier("power-button")
            .confirmationDialog("Turn Vela off?", isPresented: $isConfirmingOff, titleVisibility: .visible) {
                Button("Turn off", role: .destructive) { phone.send(.power) }
                Button("Stay on", role: .cancel) {}
            }
        }
        .padding(.horizontal, 4)
        .navigationTitle(state.boat)
    }

    private var whoIsOn: String {
        if state.others.isEmpty { return "Only you on \(state.boat)" }
        if !state.speaking.isEmpty { return "\(state.speaking.joined(separator: ", ")) talking" }
        return "On \(state.boat) with \(state.others.joined(separator: ", "))"
    }
}

private struct SettingButton: View {
    let title: String
    let value: String
    let symbol: String
    let enabled: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(spacing: 2) {
                Label(title.uppercased(), systemImage: symbol)
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.white.opacity(0.7))
                Text(value)
                    .font(.system(size: 24, weight: .bold, design: .rounded))
                    .lineLimit(1)
                    .minimumScaleFactor(0.6)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .buttonStyle(BigButtonStyle(color: Theme.card))
        .frame(maxHeight: .infinity)
        .disabled(!enabled)
        .opacity(enabled ? 1 : 0.5)
        .sensoryFeedback(.selection, trigger: value)
        .accessibilityLabel("\(title): \(value)")
        .accessibilityHint("Changes the \(title.lowercased())")
    }
}
