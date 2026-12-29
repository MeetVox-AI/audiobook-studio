import SwiftUI

/// Names and words the narrator gets wrong, written the way they sound. Kept per language, so a series only needs
/// them once.
struct BookPronunciationPanel: View {
    @Environment(AppModel.self) private var model
    let language: String
    @State private var isExpanded = false

    private var entries: Binding<[Pronunciation]> {
        Binding(get: { model.settings.pronunciations[language] ?? [] },
                set: { model.settings.pronunciations[language] = $0.isEmpty ? nil : $0 })
    }

    var body: some View {
        SurfaceCard {
            DisclosureGroup(isExpanded: $isExpanded) {
                VStack(alignment: .leading, spacing: Theme.Space.s + 2) {
                    Text("Write a word the way it sounds. Used for every \(Formatters.languageName(language)) book you convert.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    ForEach(entries) { $entry in
                        HStack(spacing: Theme.Space.s) {
                            TextField("Word", text: $entry.word, prompt: Text("Hermione"))
                                .accessibilityLabel("Word in the book")
                            Image(systemName: "arrow.right")
                                .foregroundStyle(.secondary)
                                .accessibilityLabel("sounds like")
                            TextField("Sounds like", text: $entry.sound, prompt: Text("Her my oh nee"))
                                .accessibilityLabel("How it sounds")
                            Button("Remove", systemImage: "minus.circle") {
                                entries.wrappedValue.removeAll { $0.id == entry.id }
                            }
                            .labelStyle(.iconOnly)
                            .buttonStyle(.borderless)
                            .accessibilityLabel("Remove the pronunciation of \(entry.word)")
                        }
                        .textFieldStyle(.roundedBorder)
                        .labelsHidden()
                    }
                    Button("Add a Word", systemImage: "plus") { entries.wrappedValue.append(Pronunciation()) }
                        .bookCardButton()
                }
                .padding(.top, Theme.Space.m)
            } label: {
                HStack(spacing: Theme.Space.s) {
                    Label("Pronunciation", systemImage: "character.bubble").font(.headline)
                    let count = entries.wrappedValue.compactMap(\.argument).count
                    Text(count == 0 ? "Names the narrator gets wrong" : count == 1 ? "1 word" : "\(count) words")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }
}
