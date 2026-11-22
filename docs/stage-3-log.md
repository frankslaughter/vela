# Stage 3 log: Watch and self-mute

Started 2026-11-20. Done when exit criterion 3's Watch half passes: mute from the wrist with wet hands and a glove, a haptic on incoming talk in a noisy room, and a force-mute from the roster page that the person cannot undo.

**Status on 2026-11-21: tried on a wrist, an Apple Watch Ultra. Everything the plan asks for passed, including the glove: it does not work the touchscreen at all, and Double Tap, which does not need the screen, mutes with it on.**

On the wrist, 2026-11-21 between 08:24 and 08:26 Hawaii time:

- **Tap to mute**: works. Mostly works with wet hands. Does not work at all with a glove on, as a capacitive screen will not.
- **Double Tap**: presses the big button in Open and in PTT, and works with the glove on, which the screen does not. That is the glove's mute.
- **The hold**: hushes while held. The phone showed "MUTED" during the hold, which reads like a mute to undo; it now says "HUSHED, While the Watch is held. Let go to talk", and the Watch "HUSHED, Let go to talk".
- **Haptic on incoming talk**: felt, as designed.
- **"You're muted"**: said in the ear and tapped on the wrist.
- **Force-mute from the roster**: as described above, on the real phone and Watch.
- **The complication**: on a face, following the phone.
- **Getting to Vela** without the app list, on the wrist: the Watch's Return to Clock setting (Settings, General, Return to Clock, then Vela) can be told to come back to Vela on wrist raise for an hour after it was last used, instead of the face, which also keeps the app on screen for the haptics; the complication on the face opens it with a tap; and on an Ultra a Shortcut of one step, Open App Vela, can be put on the Action button. Noted 2026-11-21 when the first day found Vela only in the app list; Return to Clock is the way chosen for the boat, set on the Watch itself, because it also keeps the app on screen for the haptics.
- **Starting the day**: the Watch said "Open Vela on the iPhone" until the phone app was opened once, which is the rule for a phone app the Watch starts unseen. The phone's Live Activity also shows up on the Watch in the Smart Stack, as "Vela, Muted, Open on iPhone": iOS mirrors it there. Harmless; the Watch app is the better control.


- **The Watch app** (`ios/VelaWatch`): a mute button that fills the screen, with Double Tap wired to it; a hold on it is the cough switch in Open and VOX and talk in PTT; a Hold-to-ask button under it; a second page with the channel and the mode. Haptics for someone starting to talk, for the "you're muted" reminder and for the captain's mute. A complication for the watch face showing Live, Muted or Off boat.
- **Force-mute from the roster** (`server/control.py`, `server/roster.html`): a Mute button beside each person. The phone mutes with its own tone, says "Muted by the captain" in the ear, shows it in a colour of its own on the phone and the Watch, and refuses every unmute, from the screen, the lock screen, the Watch or the test bench, until the page's Release button. The mute holds across a channel change and a rejoin.
- **Tried in the simulators**, with a paired Apple Watch Series 11 (46mm) and iPhone 17 Pro against a spare base station: every gesture reached the phone and the phone's state came back to the Watch, in about a fifth of a second each way; the force-mute, the release, the channel change under a force-mute, the incoming-talk haptic, and the complication's state. The sections below say how.
- **Not yet tried**: the Watch's battery over a day.

## What the Watch does

The Watch is a control surface for the phone, over WatchConnectivity. It carries no audio; watchOS has no path for that, as the proposal says. The phone sends its whole state (`WatchState` in `ios/Shared/WatchProtocol.swift`) whenever anything changes: as the application context, which the system keeps for the Watch app while it is not running, and as a message when the Watch app is on screen. The Watch sends commands as messages and gets the state after the command took effect in the reply, so the two screens agree.

**The big button.** A tap toggles mute, or in PTT toggles the talk latch, like the lock-screen button. A press becomes a hold a fifth of a second after the finger lands: in Open and VOX that is the cough switch, muted only while held; in PTT it is talk, and the fifth of a second is how long the microphone takes to open from the wrist. Double Tap, on a Series 9 or later, presses the big button without a touch: the button is the screen's primary action (`handGestureShortcut(.primaryAction)`, with `WKSupportsHandGestureShortcuts` in the Watch app's Info.plist). Touches are handled by hand rather than by the Button, because a Button cannot tell a tap from the end of a hold; the Button is kept for Double Tap and VoiceOver.

**Hold to ask.** The crew cannot hear you while it is held, Vela plays a short rising cue, and both screens say "Vela is listening". The assistant and its track come in Stage 4; this is the half that concerns the crew. The gate is closed, the track is left alone, so the microphone is still measured for the dead-microphone check.

**Letting go.** Anything the Watch holds down is let go of three ways: the Watch app sends the release when it leaves the screen; the big button and the Ask button send it when they go away mid-hold (as when the phone rejoins); and the phone lets go of everything the Watch held when the Watch goes out of reach. The third was seen working on 2026-11-20 at 09:13:01, when a Watch app under test was stopped mid-hold: "Letting go of what the Watch held, talkDown: the Watch went out of reach".

**Haptics.** Only a Watch app on screen can play one, so the phone sends events only while the Watch is reachable and never queues them. Someone starting to talk earns a tap when the channel has been quiet for eight seconds, not for every sentence of a conversation: a wrist buzzing all day would be taken off. Seen once in the simulator, from the test voices: "Haptic: incomingTalk from Test voice 2", and not again while the voice went on.

**The complication** (`ios/VelaComplication`) reads what the Watch app last wrote to the app group `group.com.tower3.vela`, and shows Live, Muted, Off boat, or "Vela ?" after an hour without a word from the phone. The phone sends mute and connection changes on the complication's own channel (`transferCurrentComplicationUserInfo`), which wakes the Watch app unseen to redraw; that channel is budgeted at about fifty a day, so unchanged refreshes go every 45 minutes at most, and only while more than ten transfers are left. With no complication on a face, or the budget gone, the state goes as ordinary user info and arrives when the Watch app next runs.

**Off.** Added 2026-11-21, after the first day on the wrist: the only way to be off the intercom without picking the boat again was to swipe the phone app away. A power button beside Leave on the phone, and a Turn off button on the Watch's second page, switch Vela off: off the boat, no microphone, no rejoining, the lock-screen card gone, the Watch saying "Vela is off" with a Turn on button, and the phone showing one big Turn on. Both ask first, as Leave does. The boat is kept, and the off survives a relaunch (`Preferences.isOff`); Leave is still there for forgetting the boat. The test bench shows the phase as "Switched off". Tried on the phone and the Watch the same day, both ways round.

**When the phone is not ready.** The Watch says why, plainly: no iPhone, iPhone out of reach, "Open Vela on the iPhone" when the Watch started the phone app unseen (iOS gives such an app no microphone, so it waits to be opened), "Looking for <boat>", or "Not on a boat".

## Force-mute

The control service keeps the captain's mutes in memory, by identity. Muting does three things: sets the attribute `forced_mute=1` on the phone's seat in whichever channel it is in, mutes its microphone track on the audio server so the mute takes effect before the phone acts, and puts the attribute in every join token for that phone, so a channel change or a rejoin keeps it. The phone sees the attribute on its own seat (`syncForcedMute` in `Intercom.swift`), mutes in Open and VOX or shuts the talk gate in PTT, and refuses to unmute: a press says "Muted by the captain" in the ear. Release clears the attribute; the phone plays a rising cue, says "You can unmute", and stays muted until the person unmutes. The attribute, not the track mute, is what holds: a phone could unmute a track, but this app will not clear the attribute. A restart of the control service releases everyone.

Seen on 2026-11-20: at 08:56:57 the simulator phone logged "Force mute on" within a second of the button, the roster showed "Muted by captain" with the attribute acknowledged, the Watch showed "MUTED, By the captain", and the test bench's unmute was refused. At 08:57:38 the release. At 09:18:57 a force-mute in PTT, then a channel change: the new seat carried `forced_mute=1` from the token. A release that arrives while the phone is between channels is picked up on the join: "Force mute off" at 09:19:15.

## How it was tried

Nothing on this Mac can tap a Watch simulator: Xcode 27 has no Simulator window here, and the app's own simulator tool refuses Watch devices. So the Watch is driven by a UI test target, `ios/VelaWatchUITests`, which taps the big button, holds it, holds Ask, and swipes to the second page, and checks that the button's label changes and comes back. What the phone did is in its log, `Documents/vela-log.txt`, as "Watch: button", "Watch: coughDown" and so on. Both ran on 2026-11-20 between 09:10 and 09:19, in Open and in PTT; all five tests pass.

Setting up, done once:

1. Pair the simulators: `xcrun simctl pair <watch UDID> <iPhone UDID>`, then boot both.
2. A spare base station on ports of its own, so the real one is left alone: a settings file with another boat name, `control.port = 7891`, `livekit.port = 7980`, `rtc_tcp_port = 7981` and `rtc_udp_port_range = [22000, 22999]`, started with `VELA_SETTINGS=<that file> server/start.sh`.
3. Build with the Vela scheme for the iPhone simulator, with signing on (the app group needs the entitlement), install `Vela.app` on the phone and `VelaWatch.app` from `Debug-watchsimulator` on the watch. Set the phone's name and boat with `defaults write com.tower3.vela` under `xcrun simctl spawn`, and `joinUnseen -bool true`: testing installs the iPhone app again, which stops it, and the Watch then starts it unseen; the simulator has no rule against joining then, and that default lets it.
4. `xcodebuild test -scheme VelaWatch -destination 'platform=watchOS Simulator,...'`.

Two things seen along the way:

- **The first big button swallowed taps.** It was a Button with a long-press modifier for the hold. XCUITest tapped it and the Watch sent nothing, which is what a thumb would have found. Touches are now handled by one drag gesture that times the press.
- **Joins from the background time out now and then in the simulator.** A phone app the Watch started unseen joined in under a second four times and timed out after ten seconds three times, and a channel change once; the retry three seconds later joined every time. Not investigated: the real phones' rejoins were clean through Stages 1 and 2, and a phone the Watch starts unseen does not join at all outside the simulator.

## For the wrist

The test for this stage, in the plan's words: mute from the wrist with wet hands and a glove; a haptic on incoming talk in a noisy room; force-mute from the roster and confirm the person cannot unmute. Also worth a look:

- Double Tap on the big button, in each mode. It presses the primary action, which is a tap: toggle mute, or toggle the latch in PTT.
- The hold: whether a fifth of a second feels right for PTT, and whether a tap ever reads as a hold.
- The complication on a face, and whether it keeps up with the phone through a day; the "Vela ?" after an hour would mean the phone stopped reaching it.
- The Watch's battery, as the proposal worried.
- The first signed build to a device registers the app group with the account; if Xcode complains about `group.com.tower3.vela`, add App Groups to the two Watch targets' capabilities once.
- A Watch that Xcode has never seen is not in the team's provisioning profile, and the install from the phone's Watch app then fails with nothing but a spinner. The phone's log names the cause (`sudo log collect --device-udid <phone> --last 10m`, then look for `Failed to install app com.tower3.vela.watchkitapp`: error 0xe8008015, no valid profile). The Watch's own identifier is in the same log as `DeviceGUID` in the media sync records. Register it by hand at developer.apple.com under Devices, move the cached `iOS Team Provisioning Profile: com.tower3.vela*` files out of `~/Library/Developer/Xcode/UserData/Provisioning Profiles`, and do a clean build with `-allowProvisioningUpdates` (an incremental build swaps the extensions' profiles without re-signing them, and the Watch then reports 0xe8008017, a modified sealed resource). The fresh profiles list the Watch. Done 2026-11-20 for the first Watch.

## Follow-ups

- The captain's all-call across channels and the captain role itself are still not modelled: the roster page is open to anyone on the boat's Wi-Fi, and so is its Mute button.
- The assistant track for hold-to-ask, Stage 4.
- A locked phone's reply to the Watch is quick because the phone app stays alive for the audio; a phone that has let the audio go after half an hour off the boat answers the Watch only when iOS wakes it, and the Watch then shows "iPhone out of reach" until it does.
