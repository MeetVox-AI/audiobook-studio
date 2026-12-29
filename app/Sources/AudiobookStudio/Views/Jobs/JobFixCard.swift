import SwiftUI

/// The sentences the speech check was unsure about: hear them, have them read again (with other words if needed),
/// choose a reading, then rebuild the audiobook without narrating the rest again.
struct JobFixCard: View {
    @Environment(AppModel.self) private var model
    let job: JobStatus
    // The list is loaded by JobDetailView: this card is empty until then, and an empty view runs no task.
    @State private var isRebuilding = false
    @State private var rebuildError: EngineError?
    @State private var licenseEngine: EngineInfo?

    var body: some View {
        Group {
            if let fixes = model.sentenceFixes[job.jobId] { card(fixes) }
        }
        .sheet(item: $licenseEngine) { engine in BookLicenseSheet(engine: engine) { rebuild() } }
    }

    @ViewBuilder
    private func card(_ fixes: SentenceFixes) -> some View {
        let items = fixes.listing?.flagged ?? []
        if !items.isEmpty || fixes.error != nil {
            SurfaceCard("Sentences to check", systemImage: "text.badge.checkmark") {
                Text("Speech recognition did not hear these as written. Listen, then keep them or choose a better reading.")
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if let reason = fixes.listing?.reason, fixes.listing?.canFix == false {
                    OpsNotice(text: reason, systemImage: "info.circle.fill", tint: Theme.warning)
                }
                LazyVStack(alignment: .leading, spacing: Theme.Space.m) {
                    ForEach(items) { item in
                        SentenceFixRow(item: item, fixes: fixes, canFix: fixes.listing?.canFix ?? false, makeTakes: { text in
                            fixes.makeTakes(item, text: text)
                        })
                    }
                }
                if let error = fixes.error { OpsErrorBox(error: error) }
                if fixes.needsRebuild {
                    HStack(spacing: Theme.Space.m) {
                        Button(isRebuilding ? "Rebuilding…" : "Rebuild Audiobook") {
                            if let engine = model.licenseToAcknowledge(beforeResuming: job) { licenseEngine = engine } else { rebuild() }
                        }
                        .jobsCardButton(prominent: true)
                        .controlSize(.large)
                        .disabled(isRebuilding || fixes.busyId != nil)
                        Text("Puts the chosen readings in the file. The rest is not narrated again.")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                if let rebuildError { OpsErrorBox(error: rebuildError) { self.rebuildError = nil } }
            }
        }
    }

    private func rebuild() {
        isRebuilding = true
        rebuildError = nil
        Task {
            do { try await model.resumeJob(job) } catch { rebuildError = EngineError(error) }
            isRebuilding = false
        }
    }
}

private struct SentenceFixRow: View {
    let item: FixListing.Item
    let fixes: SentenceFixes
    let canFix: Bool
    let makeTakes: (String) -> Void
    @State private var text = ""

    var body: some View {
        let takes = fixes.takes[item.id] ?? []
        let busy = fixes.busyId == item.id
        VStack(alignment: .leading, spacing: Theme.Space.s) {
            HStack(alignment: .firstTextBaseline) {
                Text(item.title ?? "Passage \(item.chunk + 1)").font(.callout.weight(.semibold))
                Spacer()
                if let state = item.state {
                    Label(state == "chosen" ? "New reading chosen" : "Kept as it is", systemImage: "checkmark.circle.fill")
                        .font(.caption)
                        .foregroundStyle(Theme.success)
                }
            }
            if canFix {
                TextField("Words to read", text: $text, axis: .vertical)
                    .textFieldStyle(.roundedBorder)
                    .lineLimit(1...8)
                    .disabled(busy)
                    .accessibilityLabel("Words the narrator reads")
            } else {
                Text(item.text ?? "")
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let issues = item.issues, !issues.isEmpty {
                Text(issues.joined(separator: "; "))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(takes) { take in
                HStack(spacing: Theme.Space.m) {
                    VoicePlayButton(url: take.url, name: name(take))
                        .controlSize(.small)
                    Text(name(take)).font(.callout)
                    if let matches = take.matches {
                        Label(matches ? "Matches the words" : "May not match", systemImage: matches ? "checkmark" : "questionmark")
                            .font(.caption)
                            .foregroundStyle(matches ? Theme.success : Theme.warning)
                    }
                    Spacer()
                    if take.number > 0 {
                        Button("Use This One") { Task { await fixes.choose(item, take: take.number) } }
                            .jobsCardButton()
                            .controlSize(.small)
                            .disabled(fixes.busyId != nil)
                            .accessibilityLabel("Use \(name(take))")
                    }
                }
            }
            if canFix {
                HStack(spacing: Theme.Space.m) {
                    Button(takes.isEmpty ? "Listen and Read Again" : "Read Again") { makeTakes(text) }
                        .jobsCardButton()
                        .disabled(fixes.busyId != nil)
                        .help("Plays the current reading and makes three new ones. Change the words first if a name is misread.")
                    if item.state == nil {
                        Button("Keep As It Is") { Task { await fixes.choose(item, take: nil) } }
                            .jobsCardButton()
                            .disabled(fixes.busyId != nil)
                    }
                    if busy {
                        ProgressView().controlSize(.small)
                        Text(fixes.status ?? "Saving…").font(.callout).foregroundStyle(.secondary)
                    }
                }
                .controlSize(.small)
            }
        }
        .padding(Theme.Space.m)
        .insetSurface()
        .onChange(of: item.text, initial: true) { _, new in text = new ?? "" }
    }

    private func name(_ take: SentenceTake) -> String {
        take.number == 0 ? "In the audiobook now" : "New reading \(take.number)"
    }
}

/// Finished chapters, to listen to while the rest is narrated.
struct JobReadyChaptersCard: View {
    @Environment(AppModel.self) private var model
    let monitor: JobMonitor

    var body: some View {
        if !monitor.readyChapters.isEmpty {
            SurfaceCard("Listen while it converts", systemImage: "headphones") {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: Theme.Space.s) {
                        ForEach(monitor.readyChapters, id: \.n) { chapter in
                            if let path = chapter.path {
                                HStack(spacing: Theme.Space.m) {
                                    VoicePlayButton(url: URL(fileURLWithPath: path), name: chapter.title ?? "this chapter")
                                        .controlSize(.small)
                                    Text(chapter.title ?? "Chapter \((chapter.n ?? 0) + 1)").lineLimit(1)
                                    Spacer()
                                    if let s = chapter.seconds {
                                        Text(Formatters.duration(s)).foregroundStyle(.secondary).monospacedDigit()
                                    }
                                }
                            }
                        }
                    }
                }
                .frame(height: min(220, CGFloat(monitor.readyChapters.count) * 34))
                if let message = model.player.errorMessage {
                    Text(message).font(.caption).foregroundStyle(Theme.danger)
                }
            }
        }
    }
}
