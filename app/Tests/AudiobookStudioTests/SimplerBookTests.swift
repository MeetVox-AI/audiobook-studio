import Foundation
import Testing
@testable import AudiobookStudio

// Fast / Balanced / Best, pronunciations, several books at once, chapters ready early and sentence corrections.

@MainActor
private func makeModel(engine: String? = nil) throws -> (AppModel, () -> Void) {
    let suite = "AudiobookStudioSimplerTests-\(UUID().uuidString)"
    let defaults = try #require(UserDefaults(suiteName: suite))
    let settings = AppSettings(defaults: defaults)
    if let engine { settings.enginePath = engine }
    let model = AppModel(settings: settings)
    model.monitorOptions = .testing
    return (model, { defaults.removePersistentDomain(forName: suite) })
}

@MainActor
private func fill(_ model: AppModel, api: Int = AppModel.requiredEngineAPI, book: String = "inspect_en.json") throws {
    var list = try Fixtures.decode("engines.json", as: EngineList.self)
    list.api = api
    model.draft = BookDraft(url: URL(fileURLWithPath: "/b/one.epub"), info: try Fixtures.decode(book, as: BookInfo.self), coverURL: nil)
    model.preload(engines: list, models: try Fixtures.decode("models_list.json", as: ModelList.self).models,
                  voices: try Fixtures.decode("voices_list.json", as: VoiceList.self).voices)
}

/// An engine that records its arguments and answers `convert`, `resume` and `inspect`.
private func stub(_ folder: URL) throws -> (path: String, log: URL) {
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    let log = folder.appendingPathComponent("log.txt"), url = folder.appendingPathComponent("engine")
    let inspect = Fixtures.directory.appendingPathComponent("inspect_en.json").path
    try Data("""
    #!/bin/sh
    echo "$@" >> "\(log.path)"
    case "$1" in
      inspect) cat "\(inspect)" | tr -d '\\n'; echo ;;
      convert|resume) echo '{"event":"detached","job_id":"j'$$'","job_dir":"\(folder.path)","pid":1,"events":"\(folder.path)/none.jsonl"}' ;;
      *) echo '{"event":"error","message":"no"}'; exit 1 ;;
    esac

    """.utf8).write(to: url)
    try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
    return (url.path, log)
}

@MainActor @Test func levelsStandForEnginesThatReadTheBook() throws {
    let (model, cleanup) = try makeModel()
    defer { cleanup() }
    #expect(model.narrationLevels.isEmpty)
    try fill(model)
    #expect(model.narrationLevels.map(\.engine.id) == ["kokoro", "zonos3", "fish"])
    // An installed engine of the same level wins; the engine in use stands for its level.
    var models = model.models
    for i in models.indices where models[i].engine == "zonos3" { models[i].installed = false }
    #expect(NarrationQuality.balanced.engine(for: "en", engines: model.engines, models: models)?.id == "qwen3")
    model.voiceSelection = model.voiceSelection(switchingTo: "qwen3")
    #expect(model.narrationLevels.map(\.engine.id) == ["kokoro", "qwen3", "fish"])
    #expect(NarrationQuality.fast.engine(for: "xx", engines: model.engines, models: models) == nil)
    #expect(NarrationQuality.level(of: "voxtral") == nil)
}

@MainActor @Test func narratorListOnlyHasUsableVoicesAndTheChosenOne() throws {
    let (model, cleanup) = try makeModel()
    defer { cleanup() }
    try fill(model, book: "inspect_fr.json")
    model.voiceSelection = model.voiceSelection(switchingTo: "zonos3")
    let options = model.narratorGroups.flatMap(\.options)
    #expect(!options.isEmpty && options.allSatisfy { $0.engineIds.contains("zonos3") })
    #expect(options.allSatisfy { $0.isChosen(by: model.voiceSelection) || ($0.installed && ($0.language == "fr" || $0.speaksWithAccent("fr"))) })
    #expect(options.contains { $0.isChosen(by: model.voiceSelection) })
}

@MainActor @Test func cloneOnlyEngineWithoutAVoiceBlocksTheConversion() throws {
    let (model, cleanup) = try makeModel()
    defer { cleanup() }
    try fill(model)
    #expect(model.bookBlocker(voice: VoiceSelection(engineId: "fish"), forConversion: true) == .noVoice)
    #expect(model.bookBlocker(voice: VoiceSelection(engineId: "kokoro"), forConversion: true) == nil)
}

@MainActor @Test func pronunciationsReachTheEngineAndChangeThePreview() throws {
    let (model, cleanup) = try makeModel()
    defer { cleanup() }
    try fill(model)
    let voice = try #require(model.voiceSelection)
    let before = model.voicePreviewKey(for: voice)
    model.settings.pronunciations["en"] = [Pronunciation(word: " Siobhan ", sound: "Shi vawn"), Pronunciation(word: "half"),
                                           Pronunciation(word: "a=b", sound: "c")]
    #expect(model.pronunciationArguments(for: "en") == ["Siobhan=Shi vawn"])
    #expect(model.pronunciationArguments(for: "fr").isEmpty)
    #expect(model.voicePreviewKey(for: voice) != before)
    let args = ConvertRequest(bookPath: "/b.epub", voice: voice, language: "en", sections: [1], outputFolder: nil,
                              bitrateKbps: 64, keepWork: false, say: ["Siobhan=Shi vawn"]).arguments
    #expect(args.suffix(3) == ["--say", "Siobhan=Shi vawn", "--detach"])
    try fill(model, api: 4)
    #expect(model.pronunciationArguments(for: "en").isEmpty)   // an older engine does not know --say
}

@MainActor @Test func pronunciationsAreSaved() throws {
    let suite = "AudiobookStudioSimplerTests-\(UUID().uuidString)"
    let defaults = try #require(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let entry = Pronunciation(word: "Hermione", sound: "Her my oh nee")
    AppSettings(defaults: defaults).pronunciations = ["en": [entry]]
    #expect(AppSettings(defaults: defaults).pronunciations == ["en": [entry]])
}

@MainActor @Test func severalBooksWaitTheirTurnAndConvertInOrder() async throws {
    let folder = FileManager.default.temporaryDirectory.appendingPathComponent("simpler-\(UUID().uuidString)")
    defer { try? FileManager.default.removeItem(at: folder) }
    let (engine, log) = try stub(folder)
    let (model, cleanup) = try makeModel(engine: engine)
    defer { cleanup() }
    try fill(model)
    let books = ["/b/one.epub", "/b/two.epub", "/b/notes.txt", "/b/three.pdf"].map { URL(fileURLWithPath: $0) }
    #expect(model.handleDrop(books))
    #expect(model.waitingBooks.map(\.lastPathComponent) == ["two.epub", "three.pdf"])
    #expect(model.handleDrop([books[0], books[1]]))
    #expect(model.waitingBooks.count == 2)   // the same book does not wait twice
    while model.isInspecting || model.draft == nil { try await Task.sleep(for: .milliseconds(20)) }
    try await Task.sleep(for: .milliseconds(200))

    model.voiceSelection = VoiceSelection(engineId: "kokoro", presetId: "af_heart")
    try await model.convertAllBooks()
    let converted = try String(contentsOf: log, encoding: .utf8).split(separator: "\n").filter { $0.hasPrefix("convert") }
    #expect(converted.map { $0.split(separator: " ")[1] } == ["/b/one.epub", "/b/two.epub", "/b/three.pdf"])
    #expect(model.waitingBooks.isEmpty && model.draft == nil && model.selection == .jobs)
}

@MainActor @Test func convertAllStopsAtALicenceNobodyHasRead() async throws {
    let (model, cleanup) = try makeModel(engine: "/nonexistent")
    defer { cleanup() }
    try fill(model)
    let ref = try #require(model.voices.first { $0.isInstalled && $0.lang == "en" })
    model.voiceSelection = VoiceSelection(engineId: "fish", refVoiceId: ref.id)
    try await model.convertAllBooks()   // would throw if it reached the engine
    #expect(model.draft != nil && !model.isConvertingAll)
}

@MainActor @Test func finishedJobIsRebuiltFromItsPlan() async throws {
    let folder = FileManager.default.temporaryDirectory.appendingPathComponent("simpler-\(UUID().uuidString)")
    defer { try? FileManager.default.removeItem(at: folder) }
    let (engine, log) = try stub(folder)
    let (model, cleanup) = try makeModel(engine: engine)
    defer { cleanup() }
    try fill(model)
    var job = JobStatus(jobId: "abc", book: "moved.epub", engine: "kokoro", state: "done",
                        argv: ["convert", "/b/one.epub", "--detach"], jobDir: folder.path)
    job.book = "/b/one.epub"
    _ = try await model.resumeJob(job)
    try Data("{}".utf8).write(to: folder.appendingPathComponent("plan.json"))
    _ = try await model.resumeJob(job)
    let calls = try String(contentsOf: log, encoding: .utf8).split(separator: "\n").filter { $0.contains("--detach") }
    #expect(calls == ["convert /b/one.epub --detach", "resume abc --detach"])
}

@MainActor @Test func finishedChaptersAreListedInBookOrder() {
    let monitor = JobMonitor(jobId: "x", jobDir: URL(fileURLWithPath: "/nonexistent"), pid: nil, initialState: .running,
                             client: nil, options: .testing)
    for (n, title) in [(1, "Two"), (0, "One"), (1, "Two again")] {
        var ev = EngineEvent(event: "chapter_ready")
        ev.n = n; ev.title = title; ev.path = "/c/\(n).flac"; ev.seconds = 60
        monitor.apply(ev)
    }
    #expect(monitor.readyChapters.map(\.title) == ["One", "Two again"])
    monitor.apply(EngineEvent(event: "run_start"))
    #expect(monitor.readyChapters.isEmpty)
}

@MainActor @Test func sentenceFixesFollowTheEngine() throws {
    let json = #"{"flagged":[{"section":3,"chunk":7,"issues":["x"],"text":"Bonjour.","title":"I","state":"chosen"},{"section":3,"chunk":8}],"can_fix":true,"reason":null}"#
    let listing = try EngineJSON.decoder.decode(FixListing.self, from: Data(json.utf8))
    #expect(listing.canFix && listing.flagged.map(\.id) == ["3-7", "3-8"])
    #expect(SentenceFixes.arguments("use", job: "j", item: listing.flagged[0], extra: ["--take", "2"])
        == ["fix", "use", "j", "--section", "3", "--chunk", "7", "--take", "2"])
    let fixes = SentenceFixes(jobId: "j") { EngineClient(path: "/nonexistent") }
    let take = #"{"event":"take","take":1,"path":"/t/take-1.wav","seconds":2.5,"issues":[],"matches":true,"difference":0.0}"#
    fixes.apply(try EngineJSON.decoder.decode(EngineEvent.self, from: Data(take.utf8)), to: "3-7")
    #expect(fixes.takes["3-7"]?.first?.matches == true && fixes.takes["3-7"]?.first?.seconds == 2.5)
    #expect(!fixes.needsRebuild)
}
