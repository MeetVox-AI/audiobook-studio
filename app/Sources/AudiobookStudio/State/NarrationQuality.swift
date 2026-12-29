import Foundation

/// How a book is narrated, in the listener's words. Each level stands for one engine (the first of `engineIds`
/// that speaks the book's language, installed ones first); the Voices screen still offers every engine.
enum NarrationQuality: String, CaseIterable, Identifiable, Hashable, Sendable {
    case fast, balanced, best

    var id: Self { self }

    var title: String {
        switch self {
        case .fast: return "Fast"
        case .balanced: return "Balanced"
        case .best: return "Best"
        }
    }

    var summary: String {
        switch self {
        case .fast: return "Quickest, plainer reading"
        case .balanced: return "Natural reading, good speed"
        case .best: return "Most expressive, slowest"
        }
    }

    var systemImage: String {
        switch self {
        case .fast: return "hare"
        case .balanced: return "dial.medium"
        case .best: return "sparkles"
        }
    }

    var engineIds: [String] {
        switch self {
        case .fast: return ["kokoro"]
        case .balanced: return ["zonos3", "qwen3"]
        case .best: return ["fish", "voxcpm2"]
        }
    }

    /// The level `engineId` belongs to (nil: an engine only the Voices screen offers).
    static func level(of engineId: String) -> NarrationQuality? { allCases.first { $0.engineIds.contains(engineId) } }

    /// The engine this level uses for `language`; nil when none of its engines speaks it.
    func engine(for language: String, engines: [EngineInfo], models: [ModelStatus]) -> EngineInfo? {
        let able = engineIds.compactMap { id in engines.first { $0.id == id && $0.languages.contains(language) } }
        return able.first { e in models.first { $0.engine == e.id }?.installed ?? false } ?? able.first
    }
}

/// A word and how the narrator should say it, used for every book in its language (`--say WORD=SOUND`).
struct Pronunciation: Codable, Hashable, Identifiable, Sendable {
    var id = UUID()
    var word = ""
    var sound = ""

    /// nil while incomplete. The engine splits at the first "=", so a word cannot contain one.
    var argument: String? {
        let w = word.trimmingCharacters(in: .whitespacesAndNewlines)
        let s = sound.trimmingCharacters(in: .whitespacesAndNewlines)
        return w.isEmpty || s.isEmpty || w.contains("=") ? nil : "\(w)=\(s)"
    }
}

extension AppModel {
    /// The levels available for the open book.
    var narrationLevels: [(level: NarrationQuality, engine: EngineInfo)] {
        guard let language = draft?.language else { return [] }
        return NarrationQuality.allCases.compactMap { level in
            // The engine in use represents its own level, even when another one would be suggested.
            if let current = bookSelectedEngine, level.engineIds.contains(current.id), current.languages.contains(language) {
                return (level, current)
            }
            return level.engine(for: language, engines: engines, models: models).map { (level, $0) }
        }
    }

    /// Voices the current engine can read the open book with, ready to use; the chosen voice is always listed.
    var narratorGroups: [VoiceOptionGroup] {
        guard let voice = voiceSelection, let language = draft?.language else { return [] }
        let usable = voiceOptions.filter { o in
            o.engineIds.contains(voice.engineId)
                && (o.isChosen(by: voice) || (o.installed && (o.isNative(to: language) || o.speaksWithAccent(language))))
        }
        return VoiceCatalog.groups(usable, engines: engines, accentLanguage: language, favorites: settings.favoriteVoices)
    }

    /// `--say` values for a book in `language`. Older engines do not know the option.
    func pronunciationArguments(for language: String) -> [String] {
        guard engineAPI >= 5 else { return [] }
        return (settings.pronunciations[language] ?? []).compactMap(\.argument)
    }
}
