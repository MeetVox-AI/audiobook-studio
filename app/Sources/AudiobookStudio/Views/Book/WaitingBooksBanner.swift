import SwiftUI

/// Books opened together with this one: they follow one by one, or are all converted now.
struct WaitingBooksBanner: View {
    @Environment(AppModel.self) private var model
    /// nil on the empty screen (the book before could not be opened): only "Open Next" makes sense.
    var convertAll: (() -> Void)?
    var isDisabled = false

    var body: some View {
        let books = model.waitingBooks
        if !books.isEmpty {
            InlineBanner(systemImage: "books.vertical", tint: Theme.accent) {
                HStack(alignment: .center, spacing: Theme.Space.m) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(books.count == 1 ? "1 more book is waiting" : "\(books.count) more books are waiting")
                            .fontWeight(.medium)
                        Text(books.map { $0.deletingPathExtension().lastPathComponent }.joined(separator: ", "))
                            .font(.callout)
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Button(books.count == 1 ? "Forget It" : "Forget Them") { model.forgetWaitingBooks() }
                        .bookCardButton()
                    if let convertAll {
                        Button(model.isConvertingAll ? "Adding…" : "Convert All \(books.count + 1)", action: convertAll)
                            .bookCardButton(prominent: true)
                            .disabled(isDisabled || model.isConvertingAll)
                            .help("Converts this book and the waiting ones, one after the other, with this narrator. "
                                + "Books in another language use that language’s default narrator.")
                    } else {
                        Button("Open Next") { Task { await model.openNextWaitingBook() } }
                            .bookCardButton(prominent: true)
                    }
                }
            }
            .accessibilityElement(children: .contain)
        }
    }
}
