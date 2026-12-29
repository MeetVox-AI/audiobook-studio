import SwiftUI

/// The narrator for this book, chosen and heard here: how to narrate (Fast / Balanced / Best), the voice with
/// "Listen", the speech check and where the audiobook is saved. The Voices screen has the whole catalogue.
struct BookNarratorPanel: View {
    @Environment(AppModel.self) private var model
    let draft: BookDraft
    @State private var licenseRequest: LicenseRequest?

    /// A choice waiting for a non-commercial licence to be read.
    private struct LicenseRequest: Identifiable {
        let id = UUID()
        let engine: EngineInfo
        let action: VoiceAction
    }

    var body: some View {
        SurfaceCard("Narrator and output", systemImage: "person.wave.2") {
            if !model.narrationLevels.isEmpty { levels }
            voiceRow
            if let voice = model.voiceSelection, let run = model.voicePreview(for: voice), run.phase != .finished {
                VoiceSampleStatus(run: run, name: "the preview of \(voiceName)")
            }
            if model.voiceSelection != nil {
                speechCheck
            }
            if let warning = model.bookVoiceWarning(voice: model.voiceSelection, language: draft.language) {
                InlineBanner(systemImage: "exclamationmark.triangle.fill", tint: Theme.warning) {
                    Text(warning.message)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .font(.callout)
                .accessibilityElement(children: .combine)
            }
            outputRow
        }
        .sheet(item: $licenseRequest) { request in
            // The sheet saves the acknowledgement itself, then the choice is carried out.
            BookLicenseSheet(engine: request.engine) { model.performVoiceAction(request.action) }
        }
    }

    private func perform(_ action: VoiceAction) {
        if let engine = model.engineNeedingLicense(for: action) {
            licenseRequest = LicenseRequest(engine: engine, action: action)
        } else {
            model.performVoiceAction(action)
        }
    }

    // MARK: Fast / Balanced / Best

    private var levels: some View {
        HStack(alignment: .top, spacing: Theme.Space.s + 2) {
            ForEach(model.narrationLevels, id: \.level) { item in
                let summary = model.voiceEngineSummary(for: item.engine)
                NarrationLevelTile(level: item.level, engine: item.engine, detail: detail(summary),
                                   isChosen: summary.isChosen) {
                    if let v = summary.selection, !summary.isChosen { perform(.select(v)) }
                }
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Narration quality")
    }

    /// "≈ 41 min for this book", "Not downloaded (6.7 GB)" or "Speed not measured yet".
    private func detail(_ summary: VoiceEngineSummary) -> String {
        if case .notInstalled(let gb) = summary.install {
            return gb.map { "Not downloaded (\(Formatters.gigabytes($0)))" } ?? "Not downloaded"
        }
        if let estimate = summary.bookEstimate { return "\(Formatters.estimate(estimate.seconds)) for this book" }
        return "Speed not measured yet"
    }

    // MARK: Voice

    private var voiceRow: some View {
        HStack(alignment: .center, spacing: Theme.Space.m) {
            VoiceAvatar(name: model.voiceSelection == nil ? nil : voiceName, language: draft.language, size: 44)
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: Theme.Space.s) {
                    if model.narratorGroups.isEmpty {
                        Text(voiceName)
                            .font(.title3.weight(.semibold))
                            .fixedSize(horizontal: false, vertical: true)
                    } else {
                        voicePicker
                    }
                    if let engine = model.bookSelectedEngine, engine.noncommercial {
                        BookLicenseBadge(text: "NON-COMMERCIAL",
                                         help: "\(engine.name) is licensed for non-commercial use only (\(engine.license))")
                    } else if model.bookVoiceIsPersonalUseOnly(model.voiceSelection) {
                        BookLicenseBadge(text: "PERSONAL USE",
                                         help: "This voice's licence does not allow commercial use")
                    }
                }
                Text(voiceDetail)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: Theme.Space.s)
            if let voice = model.voiceSelection { listenButton(voice) }
            Button("All Voices…") { model.selection = .voices }
                .bookCardButton(prominent: model.voiceSelection == nil)
                .accessibilityHint("Opens the Voices screen")
        }
    }

    private var voicePicker: some View {
        Picker("Voice", selection: Binding(
            get: { model.narratorGroups.flatMap(\.options).first { $0.isChosen(by: model.voiceSelection) }?.id },
            set: { id in
                guard let option = model.narratorGroups.flatMap(\.options).first(where: { $0.id == id }),
                      let v = model.voiceSelection(for: option, preferredEngine: model.voiceSelection?.engineId) else { return }
                perform(.select(v))
            })) {
            if model.voiceSelection?.voiceId == nil { Text("Choose a voice").tag(String?.none) }
            ForEach(model.narratorGroups) { group in
                Section(group.title) {
                    ForEach(group.options) { option in
                        Text(model.settings.isFavoriteVoice(option.id) ? "★ \(option.name)" : option.name).tag(Optional(option.id))
                    }
                }
            }
        }
        .labelsHidden()
        .pickerStyle(.menu)
        .frame(maxWidth: 300, alignment: .leading)
        .accessibilityLabel("Voice")
    }

    /// Makes a 20-second preview of this book, then plays and stops it.
    private func listenButton(_ voice: VoiceSelection) -> some View {
        let run = model.voicePreview(for: voice)
        let url = run?.isReusablePreview == true && run?.phase == .finished ? run?.previewAudioURL : nil
        let playing = url.map(model.player.isPlaying) ?? false
        return Button {
            if let url { model.player.toggle(url) } else { perform(.preview(voice)) }
        } label: {
            Label(playing ? "Stop" : "Listen", systemImage: playing ? "stop.fill" : "play.fill")
        }
        .bookCardButton()
        .disabled(model.voicePreviewProblem(voice) != nil || run?.isRunning == true)
        .help(model.voicePreviewProblem(voice) ?? "Hear about 20 seconds of this book read by this voice")
        .accessibilityLabel(playing ? "Stop the preview" : "Listen to this voice reading the book")
    }

    private var voiceName: String {
        guard let voice = model.voiceSelection else {
            return model.loading.contains(.engines) ? "Loading voices…" : "No voice chosen"
        }
        return voice.displayName(engines: model.engines, voices: model.voices)
    }

    /// "Kokoro 82M · Speed 1.25× · 3.3× real time on this Mac".
    private var voiceDetail: String {
        guard let voice = model.voiceSelection else { return "Pick a narrator to continue." }
        var parts = [model.bookSelectedEngine?.name ?? voice.engineId]
        if abs(voice.speed - 1) > 0.001 { parts.append("Speed \(Formatters.multiplier(voice.speed))") }
        if let measured = model.engineList?.measurement(engine: voice.engineId, voice: voice.voiceId),
           let x = measured.measurement.realtimeX {
            parts.append("\(Formatters.realtime(x)) on this Mac")
        } else if model.engineList != nil {
            parts.append("Not measured on this Mac yet")
        }
        return parts.joined(separator: " · ")
    }

    private var speechCheck: some View {
        HStack(alignment: .center, spacing: Theme.Space.m) {
            IconBadge(systemImage: "text.badge.checkmark", tint: Theme.success)
            Toggle(isOn: verifyBinding) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Check every sentence with speech recognition")
                        .fixedSize(horizontal: false, vertical: true)
                    Text("About +15% time. Sentences that do not match the text are narrated again, or flagged for you to check.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .toggleStyle(.switch)
            .accessibilityLabel("Check every sentence with speech recognition")
            .accessibilityHint("About 15 percent more time. Sentences that do not match the text are narrated again.")
        }
        .padding(Theme.Space.m)
        .insetSurface()
    }

    private var verifyBinding: Binding<Bool> {
        Binding(get: { model.voiceSelection?.verify ?? false }, set: { model.voiceSelection?.verify = $0 })
    }

    // MARK: Output

    @ViewBuilder
    private var outputRow: some View {
        if let location = model.bookOutputLocation {
            HStack(alignment: .center, spacing: Theme.Space.m) {
                IconBadge(systemImage: "folder.fill", tint: Theme.accent)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Save to: \(location.title)")
                        .font(.body.weight(.medium))
                    Text(location.detail)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .help(location.folderURL.path)
                    if location.isCustom && !FileActions.exists(location.folderURL) {
                        Label("This folder does not exist. Choose another one.", systemImage: "exclamationmark.triangle.fill")
                            .font(.caption)
                            .foregroundStyle(Theme.warning)
                    }
                    Text("AAC \(model.settings.bitrateKbps) kbps .m4b with chapters (quality is set in Settings)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
                Spacer(minLength: Theme.Space.m)
                Button("Choose…") { model.chooseBookOutputFolder() }
                    .bookCardButton()
                    .accessibilityLabel("Choose the folder for the audiobook")
                if location.isCustom {
                    Button("Next to the Book") { model.settings.outputFolder = nil }
                        .bookCardButton()
                        .accessibilityLabel("Save the audiobook next to the book")
                }
            }
            .padding(Theme.Space.m)
            .insetSurface()
        }
    }
}

/// One of Fast / Balanced / Best.
private struct NarrationLevelTile: View {
    let level: NarrationQuality
    let engine: EngineInfo
    let detail: String
    let isChosen: Bool
    let choose: () -> Void

    var body: some View {
        Button(action: choose) {
            VStack(alignment: .leading, spacing: Theme.Space.xs) {
                HStack(spacing: Theme.Space.s) {
                    Image(systemName: level.systemImage)
                        .foregroundStyle(Theme.accentForeground)
                        .accessibilityHidden(true)
                    Text(level.title).font(.headline)
                    Spacer(minLength: 0)
                    Image(systemName: isChosen ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(isChosen ? AnyShapeStyle(Theme.accentForeground) : AnyShapeStyle(.tertiary))
                        .accessibilityHidden(true)
                }
                Text(level.summary)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                Text(detail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
            .multilineTextAlignment(.leading)
            .padding(Theme.Space.m)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .insetSurface()
            .overlay {
                if isChosen { RoundedRectangle.smooth(Theme.Radius.tile).strokeBorder(Theme.accent, lineWidth: 2) }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Uses \(engine.name)" + (engine.noncommercial ? ", for non-commercial use only" : ""))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(level.title). \(level.summary). \(detail)")
        .accessibilityAddTraits(isChosen ? [.isButton, .isSelected] : .isButton)
    }
}
