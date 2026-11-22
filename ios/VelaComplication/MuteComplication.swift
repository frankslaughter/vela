import SwiftUI
import WidgetKit

/// "Am I live?" on the watch face. It shows what the Watch app last heard from the phone,
/// and after an hour without a word it says it does not know, because a stale "Live" is a lie.
struct MuteComplication: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "com.tower3.vela.mute", provider: Provider()) { entry in
            ComplicationView(entry: entry)
                .containerBackground(for: .widget) { Color.clear }
        }
        .configurationDisplayName("Vela")
        .description("Whether the crew can hear you.")
        .supportedFamilies([.accessoryCircular, .accessoryCorner, .accessoryRectangular, .accessoryInline])
    }
}

struct Entry: TimelineEntry {
    let date: Date
    let state: ComplicationState?
    /// Too long since the phone last said anything.
    let isStale: Bool
}

private struct Provider: TimelineProvider {
    func placeholder(in _: Context) -> Entry {
        Entry(date: Date(), state: ComplicationState(boat: "Boat", isConnected: true, isMuted: false, channel: "all", updatedAt: Date()), isStale: false)
    }

    func getSnapshot(in _: Context, completion: @escaping (Entry) -> Void) {
        completion(current())
    }

    func getTimeline(in _: Context, completion: @escaping (Timeline<Entry>) -> Void) {
        let now = current()
        var entries = [now]
        if let state = now.state, !now.isStale {
            let staleAt = state.updatedAt.addingTimeInterval(ComplicationState.trustedFor)
            entries.append(Entry(date: staleAt, state: state, isStale: true))
        }
        completion(Timeline(entries: entries, policy: .never)) // the app reloads it when the phone speaks
    }

    private func current() -> Entry {
        let state = ComplicationState.load()
        let stale = state.map { Date().timeIntervalSince($0.updatedAt) > ComplicationState.trustedFor } ?? false
        return Entry(date: Date(), state: state, isStale: stale)
    }
}

private struct ComplicationView: View {
    @Environment(\.widgetFamily) private var family
    let entry: Entry

    private var isKnown: Bool { entry.state != nil && !entry.isStale }
    private var isConnected: Bool { isKnown && entry.state!.isConnected }
    private var isMuted: Bool { entry.state?.isMuted ?? true }

    private var symbol: String {
        if !isKnown { return "questionmark" }
        if !isConnected { return "wifi.slash" }
        return isMuted ? "mic.slash.fill" : "mic.fill"
    }

    private var word: String {
        if !isKnown { return "Vela ?" }
        if !isConnected { return "Off boat" }
        return isMuted ? "Muted" : "Live"
    }

    private var color: Color {
        if !isKnown || !isConnected { return .gray }
        return isMuted ? .red : .green
    }

    var body: some View {
        switch family {
        case .accessoryInline:
            Label(word, systemImage: symbol)
        case .accessoryRectangular:
            HStack(spacing: 8) {
                Image(systemName: symbol)
                    .font(.title2)
                    .foregroundStyle(color)
                    .widgetAccentable()
                VStack(alignment: .leading, spacing: 0) {
                    Text(word).font(.headline)
                    if let state = entry.state, isConnected {
                        Text("\(state.channel) · \(state.boat)").font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                    } else if !isKnown {
                        Text("Open Vela").font(.caption2).foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 0)
            }
        case .accessoryCorner:
            Image(systemName: symbol)
                .font(.title2)
                .foregroundStyle(color)
                .widgetAccentable()
                .widgetLabel { Text(word) }
        default:
            ZStack {
                AccessoryWidgetBackground()
                VStack(spacing: 1) {
                    Image(systemName: symbol)
                        .font(.title3)
                        .foregroundStyle(color)
                        .widgetAccentable()
                    Text(word).font(.system(size: 10, weight: .semibold)).lineLimit(1).minimumScaleFactor(0.7)
                }
            }
        }
    }
}
