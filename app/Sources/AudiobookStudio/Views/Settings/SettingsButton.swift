import SwiftUI

/// Opens the Settings window at one section ("Open Models").
struct SettingsButton: View {
    @Environment(AppModel.self) private var model
    @Environment(\.openSettings) private var openSettings
    let title: String
    let section: SettingsSection

    init(_ title: String, section: SettingsSection) {
        self.title = title
        self.section = section
    }

    var body: some View {
        Button(title) {
            model.settingsSection = section
            openSettings()
        }
    }
}
