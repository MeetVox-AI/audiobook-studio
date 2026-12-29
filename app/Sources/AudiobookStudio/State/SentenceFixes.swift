import Foundation

/// `fix list JOB`: the passages the speech check was unsure about, and whether they can still be corrected.
struct FixListing: Codable, Hashable, Sendable {
    struct Item: Codable, Hashable, Identifiable, Sendable {
        var section: Int
        var chunk: Int
        var title: String?
        var issues: [String]?
        var text: String?
        /// "chosen" (another reading is picked) or "kept" (listened to, fine as it is).
        var state: String?
        var id: String { "\(section)-\(chunk)" }
    }

    var flagged: [Item]
    var canFix: Bool
    var reason: String?
}

/// One reading of a passage to listen to (`take` event). Number 0 is the one in the audiobook now.
struct SentenceTake: Hashable, Identifiable, Sendable {
    var number: Int
    var url: URL
    var seconds: Double?
    /// What speech recognition thinks; nil when it did not check.
    var matches: Bool?
    var id: Int { number }

    init?(_ ev: EngineEvent) {
        guard let n = ev.take, let path = ev.path else { return nil }
        number = n
        url = URL(fileURLWithPath: path)
        seconds = ev.seconds
        matches = ev.matches
    }
}

/// Correcting single sentences of one finished audiobook. Owned by the AppModel (`sentenceFixes[jobId]`), so new
/// readings keep being made while the person looks at another screen.
@MainActor
@Observable
final class SentenceFixes {
    let jobId: String
    private(set) var listing: FixListing?
    private(set) var takes: [String: [SentenceTake]] = [:]
    /// The passage being read again or changed (one at a time: they share the GPU).
    private(set) var busyId: String?
    private(set) var status: String?
    private(set) var error: EngineError?
    @ObservationIgnored private let client: () -> EngineClient
    @ObservationIgnored private var task: Task<Void, Never>?

    init(jobId: String, client: @escaping () -> EngineClient) {
        self.jobId = jobId
        self.client = client
    }

    /// A new reading was chosen: the audiobook file has to be rebuilt to contain it.
    var needsRebuild: Bool { listing?.flagged.contains { $0.state == "chosen" } ?? false }

    func reload() async {
        do {
            listing = try await client().json(["fix", "list", jobId], as: FixListing.self)
            error = nil
        } catch {
            if !Task.isCancelled { self.error = EngineError(error) }
        }
    }

    static func arguments(_ action: String, job: String, item: FixListing.Item, extra: [String] = []) -> [String] {
        ["fix", action, job, "--section", String(item.section), "--chunk", String(item.chunk)] + extra
    }

    /// Reads the passage again; `text` replaces its words when it differs.
    func makeTakes(_ item: FixListing.Item, text: String) {
        guard busyId == nil else { return }
        busyId = item.id
        error = nil
        status = "Starting…"
        takes[item.id] = []
        let words = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let extra = words.isEmpty || words == item.text ? [] : ["--text", words]
        let events = client().stream(Self.arguments("takes", job: jobId, item: item, extra: extra))
        task = Task { [weak self] in
            do {
                for try await ev in events { self?.apply(ev, to: item.id) }
            } catch {
                if !Task.isCancelled { self?.error = EngineError(error) }
            }
            self?.busyId = nil
            self?.status = nil
        }
    }

    func apply(_ ev: EngineEvent, to id: String) {
        switch ev.event {
        case "queued": status = ev.message ?? "Waiting for the GPU…"
        case "model_loading": status = "Loading the voice model…"
        case "model_loaded": status = "Reading the sentence again…"
        case "take": if let take = SentenceTake(ev) { takes[id, default: []].append(take) }
        default: break
        }
    }

    /// Puts a reading in the audiobook (`rebuild` afterwards), or with nil accepts the passage as it is.
    func choose(_ item: FixListing.Item, take: Int?) async {
        guard busyId == nil else { return }
        busyId = item.id
        error = nil
        let args = take.map { Self.arguments("use", job: jobId, item: item, extra: ["--take", String($0)]) }
            ?? Self.arguments("keep", job: jobId, item: item)
        do {
            _ = try await client().json(args, as: EngineEvent.self)
            takes[item.id] = nil
            await reload()
        } catch {
            self.error = EngineError(error)
        }
        busyId = nil
    }

    func cancel() {
        task?.cancel()
        task = nil
    }
}

extension JobStatus {
    /// The engine kept everything it needs to continue this job without the book file (engine API 5).
    var hasPlan: Bool {
        !jobDir.isEmpty && FileManager.default.fileExists(atPath: jobDir + "/plan.json")
    }
}

extension AppModel {
    /// Sentences of a finished job can be corrected with this engine.
    var canFixSentences: Bool { engineAPI >= 5 }

    /// The corrections of `jobId`, created on first use (call from `.task`, never from `body`).
    @discardableResult
    func openSentenceFixes(jobId: String) -> SentenceFixes {
        if let existing = sentenceFixes[jobId] { return existing }
        let fixes = SentenceFixes(jobId: jobId) { [weak self] in self?.client ?? EngineClient(path: "") }
        sentenceFixes[jobId] = fixes
        return fixes
    }
}
