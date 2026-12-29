import AppKit
import SwiftUI
import Testing
@testable import AudiobookStudio

/// The engine error banner once asked for about 1400 pt of height when the window measured its minimum size:
/// the whole split view grew past the window and the sidebar menu went off screen.
@MainActor @Test func engineProblemBannerStaysShortWhenSqueezed() throws {
    let suite = "test.layout.\(UUID().uuidString)"
    let defaults = try #require(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let model = AppModel(settings: AppSettings(defaults: defaults))
    let banner = EngineProblemBanner(error: EngineError(
        message: "The voice engine isn’t set up yet. Open the setup to install it, or choose its location in Settings.",
        engineMissing: true))
        .environment(model)

    let narrowest = NSHostingController(rootView: banner).sizeThatFits(in: CGSize(width: 0, height: 0))

    #expect(narrowest.height < 300, "banner is \(narrowest.height) pt tall at its narrowest")
}

/// The same squeeze on the book screen: a blocker or a failed Convert above the Convert bar pushed the sidebar
/// 138 to 992 pt above the window.
@MainActor @Test func convertBarBannersStayShortWhenSqueezed() throws {
    let suite = "test.layout.\(UUID().uuidString)"
    let defaults = try #require(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let model = AppModel(settings: AppSettings(defaults: defaults))
    let draft = BookDraft(url: URL(fileURLWithPath: "/b/b.epub"),
                          info: try Fixtures.decode("inspect_en.json", as: BookInfo.self), coverURL: nil)
    let disk = EngineError(message: "Not enough disk space at /Users/x/Library/Application Support/AudiobookStudio/jobs: this conversion needs about 9.4 GB and only 3.1 GB is free. Free some space or run 'audiobook-engine cache clear'.")
    for (blocker, error) in [(BookBlocker.modelMissing(engineName: "Qwen3-TTS 1.7B", downloadGb: 6.2), nil), (nil, disk)]
        as [(BookBlocker?, EngineError?)] {
        let bar = BookTotalsBar(draft: draft, blocker: blocker, convertError: error, isStarting: false,
                                onDismissError: {}, onConvert: {}).environment(model)
        let size = NSHostingController(rootView: bar).sizeThatFits(in: .zero)
        #expect(size.height < 330 && size.width <= 560, "Convert bar asks for \(size) at its narrowest")
    }
}

@MainActor @Test func missingModelsAreNoticedAfterTheSetupButNotBeforeTheListLoads() throws {
    let suite = "test.layout.\(UUID().uuidString)"
    let defaults = try #require(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let model = AppModel(settings: AppSettings(defaults: defaults))
    model.settings.setupState = .completed
    model.preload(engines: try Fixtures.decode("engines.json", as: EngineList.self))
    #expect(!model.hasNoModels)
    var list = try Fixtures.decode("models_list.json", as: ModelList.self).models
    for i in list.indices { list[i].installed = false }
    model.preload(models: list)
    #expect(model.hasNoModels)
}
