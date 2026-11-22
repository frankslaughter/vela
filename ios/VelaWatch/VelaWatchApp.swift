import SwiftUI

/// The Watch app: the buttons for the intercom that runs on the phone. It shows what the
/// phone says and sends what the wrist does. It never carries audio; watchOS has no path for that.
@main
struct VelaWatchApp: App {
    @StateObject private var phone = PhoneLink.shared
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            WatchRootView()
                .environmentObject(phone)
                .onAppear { phone.start() }
        }
        .onChange(of: scenePhase) { _, phase in
            // A wrist that drops mid-hold must not leave the microphone open or the crew muted.
            if phase != .active { phone.releaseHolds("the app left the screen") }
            if phase == .active { phone.send(.refresh) }
        }
    }
}
