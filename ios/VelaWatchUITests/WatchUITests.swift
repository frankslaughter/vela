import XCTest

/// Drives the Watch app in the simulator: a tap, a hold, a hold on Ask, and a swipe to the second
/// page. There is no way to tap a Watch simulator from the command line, so this is how the
/// wrist's gestures are exercised without a wrist. It needs a paired iPhone simulator with Vela
/// set to join a boat that is running, or the Watch shows no button; what the phone did about each
/// gesture is in the phone's log. Double Tap cannot be simulated.
///
/// Testing installs Vela on the iPhone simulator again, which stops it; the Watch then starts it
/// unseen, and it joins only because of this, set once on the iPhone simulator:
///
///   xcrun simctl spawn booted defaults write com.tower3.vela joinUnseen -bool true
///
///   xcodebuild test -project Vela.xcodeproj -scheme VelaWatch \
///     -destination 'platform=watchOS Simulator,name=Apple Watch Series 11 (46mm)'
final class WatchUITests: XCTestCase {
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = false
        app = XCUIApplication()
        app.launch()
    }

    private var bigButton: XCUIElement { app.buttons["big-button"] }

    private func waitForLabel(_ label: String, _ message: String) {
        let found = bigButton.wait(for: \.label, toEqual: label, timeout: 5)
        XCTAssertTrue(found, "\(message). The button says \(bigButton.label)")
    }

    /// The big button is there and the phone's state reached the Watch.
    func testBigButtonAppears() {
        if !bigButton.waitForExistence(timeout: 15) {
            let tree = XCTAttachment(string: app.debugDescription)
            tree.name = "Screen"
            tree.lifetime = .keepAlways
            add(tree)
            print("SCREEN\n" + app.debugDescription)
            XCTFail("No big button: is the paired iPhone on a boat?")
        }
        XCTAssertTrue(["Live", "Muted"].contains(bigButton.label), "Expected Open or VOX, unmuted or muted; the button says \(bigButton.label)")
    }

    /// What a tap turns each label into: mute and back in Open and VOX, the talk latch in PTT.
    private static let afterTap = ["Live": "Muted", "Muted": "Live", "Hold To Talk": "Talking", "Talking": "Hold To Talk"]

    /// Tap, tap: muted and back, or in PTT latched and back. The phone's log shows "Watch: button" twice.
    func testTapTogglesMute() {
        XCTAssertTrue(bigButton.waitForExistence(timeout: 15))
        let before = bigButton.label
        guard let other = Self.afterTap[before] else { return XCTFail("Not a state a tap changes: \(before)") }
        bigButton.tap()
        waitForLabel(other, "The button did not change after a tap")
        bigButton.tap()
        waitForLabel(before, "The button did not change back after a second tap")
    }

    /// A hold is the cough switch in Open and VOX, and talk in PTT: the button changes while held
    /// and comes back when let go. The phone's log shows "Watch: coughDown" then "Watch: coughUp",
    /// or "Watch: talkDown" then "Watch: talkUp".
    func testHoldIsMomentary() {
        XCTAssertTrue(bigButton.waitForExistence(timeout: 15))
        if ["Muted", "Talking"].contains(bigButton.label) {
            bigButton.tap()
            waitForLabel(Self.afterTap[bigButton.label] ?? "Live", "Could not unmute or unlatch to begin with")
        }
        let before = bigButton.label
        bigButton.press(forDuration: 2)
        waitForLabel(before, "The button did not come back after the hold")
    }

    /// Hold to ask: the phone's log shows "Watch: askDown", then "Watch: askUp".
    func testHoldToAsk() {
        XCTAssertTrue(bigButton.waitForExistence(timeout: 15))
        let ask = app.buttons["ask-button"]
        XCTAssertTrue(ask.waitForExistence(timeout: 5))
        let before = bigButton.label
        ask.press(forDuration: 2)
        waitForLabel(before, "The big button did not come back after asking")
    }

    /// The second page has the channel and mode buttons.
    func testSecondPage() {
        XCTAssertTrue(bigButton.waitForExistence(timeout: 15))
        app.swipeUp()
        XCTAssertTrue(app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Channel:'")).firstMatch.waitForExistence(timeout: 5), "No channel button on the second page")
        XCTAssertTrue(app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Mode:'")).firstMatch.exists, "No mode button on the second page")
        XCTAssertTrue(app.buttons["power-button"].exists, "No Turn off button on the second page")
    }
}
