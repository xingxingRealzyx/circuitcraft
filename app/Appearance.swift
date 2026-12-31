import AppKit
import WebKit

/// The workbench is a local WKWebView with a non-persistent data store.
/// Keep UI choices in the app's own defaults domain, separate from projects.
struct WorkbenchAppearance: Codable, Equatable {
    enum Theme: String, Codable { case system, light, dark }
    enum Language: String, Codable { case zh, en }
    var theme: Theme = .system
    var language: Language = .zh

    static let key = "circuitcraft.appearance.v1"
    #if WORKBENCH_TEST
    static let defaults = UserDefaults(suiteName: ProcessInfo.processInfo.environment["CRAFT_TEST_DOMAIN"] ?? UUID().uuidString)!
    #else
    static let defaults = UserDefaults.standard
    #endif

    static var current: Self {
        guard let data = defaults.data(forKey: key),
              let value = try? JSONDecoder().decode(Self.self, from: data) else { return Self() }
        return value
    }

    /// Decode only supported values. Never inject the raw bridge payload.
    static func save(_ text: String) -> Self? {
        guard let value = try? JSONDecoder().decode(Self.self, from: Data(text.utf8)),
              let data = try? JSONEncoder().encode(value) else { return nil }
        defaults.set(data, forKey: key)
        return value
    }

    @MainActor
    func apply(to controller: WKUserContentController) {
        switch theme {
        case .system: NSApp.appearance = nil
        case .light: NSApp.appearance = NSAppearance(named: .aqua)
        case .dark: NSApp.appearance = NSAppearance(named: .darkAqua)
        }
        // Refresh the startup script too, so a renderer restart gets the latest choices.
        let source = "window.craftPreferences={theme:'\(theme.rawValue)',language:'\(language.rawValue)'}"
        controller.removeAllUserScripts()
        controller.addUserScript(WKUserScript(source: source, injectionTime: .atDocumentStart,
                                              forMainFrameOnly: true))
    }

    func label(_ chinese: String, _ english: String) -> String {
        language == .en ? english : chinese
    }
}

// Reads from thread-safe defaults, including for errors raised by the solver worker.
func tr(_ chinese: String, _ english: String) -> String {
    WorkbenchAppearance.current.label(chinese, english)
}

@MainActor
func localizePanel(_ panel: NSSavePanel) {
    if panel is NSOpenPanel {
        panel.prompt = tr("打开", "Open")
    } else {
        panel.nameFieldLabel = tr("存储为", "Save As")
        panel.prompt = tr("保存", "Save")
    }
}
