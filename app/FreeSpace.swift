// Free Space — a window for the icloud-offload.py engine: scan → choose → free up.
//
// Built by install.sh with the Command Line Tools only (no Xcode). Two consequences:
//   * no @State: in recent SDKs it is a macro whose plugin ships only with Xcode, so view
//     state lives in AppModel and views take bindings;
//   * texts go through t(), which reads en.lproj / ru.lproj next to the binary.
//
// Command line:
//   FreeSpace --agent               run the engine's daily pass (used by the LaunchAgent)
//   FreeSpace --selftest            scan and print the categories, no window
//   FreeSpace --apply-test ID...    the same path as the "Free up" button, events to stdout
//   FreeSpace --snapshot DIR        draw the main screens into PNG files (add --demo for sample data)
//   FreeSpace --scan                open the window and start scanning right away
import SwiftUI

// MARK: - Localisation

/// "ru" or "en": follows the system language and the per-app language setting.
let appLang: String = (Bundle.main.preferredLocalizations.first ?? "en").hasPrefix("ru") ? "ru" : "en"

/// English text is the key; ru.lproj/Localizable.strings holds the translation.
func t(_ key: String, _ args: CVarArg...) -> String {
    let format = Bundle.main.localizedString(forKey: key, value: key, table: nil)
    return args.isEmpty ? format : String(format: format, arguments: args)
}

/// Sizes the way Finder shows them: 1 GB = 1 000 000 000 bytes.
func fmt(_ bytes: Int64?) -> String {
    guard let b = bytes else { return "—" }
    func number(_ value: Double, _ digits: Int) -> String {
        let s = String(format: "%.\(digits)f", value)
        return appLang == "ru" ? s.replacingOccurrences(of: ".", with: ",") : s
    }
    if b >= 950_000_000 { return number(Double(b) / 1e9, 1) + " " + t("GB") }
    if b >= 1_000_000 { return number(Double(b) / 1e6, 0) + " " + t("MB") }
    return b > 0 ? t("less than 1 MB") : "0 " + t("MB")
}

// MARK: - Engine JSON

struct Item: Decodable, Hashable {
    let name: String
    let bytes: Int64?
}

struct Skipped: Decodable, Hashable {
    let name: String
    let reason: String
    let bytes: Int64?
}

struct Category: Decodable, Identifiable {
    let id: String
    let title: String
    let detail: String
    let immediate: Bool
    let bytes: Int64?   // nil: size unknown (Trash without Full Disk Access)
    let count: Int
    let checked: Bool
    let items: [Item]
    let skipped: [Skipped]
}

struct ScanResult: Decodable {
    let free: Int64
    let total: Int64
    let pendingUpload: Int64
    let warnings: [String]?
    let folders: [String]?
    let categories: [Category]
}

struct EngineConfig: Decodable {
    let folders: [String]
    let icloud: Bool
}

struct EngineEvent: Decodable {
    let event: String
    let id: String?
    let title: String?
    let freed: Int64?
    let note: String?
    let message: String?
    let freeBefore: Int64?
    let freeAfter: Int64?
    let pendingUpload: Int64?
}

struct EngineFailure: Error {
    let text: String
}

// MARK: - Engine process

enum Engine {
    static let python = "/usr/bin/python3"
    /// The engine ships inside the app bundle.
    static let script: String = Bundle.main.path(forResource: "icloud-offload", ofType: "py")
        ?? NSHomeDirectory() + "/Library/Scripts/icloud-offload.py"

    static func decoder() -> JSONDecoder {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }

    static func environment() -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin:\(NSHomeDirectory())/.local/bin"
        env["PYTHONIOENCODING"] = "utf-8"
        return env
    }

    /// The engine runs as a child process, so it works under this app's macOS privacy grants.
    static func process(_ args: [String]) -> (Process, Pipe, URL) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = [script, "--lang", appLang] + args
        p.environment = environment()
        let out = Pipe()
        let errURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("freespace-\(UUID().uuidString).err")
        FileManager.default.createFile(atPath: errURL.path, contents: nil)
        p.standardOutput = out
        p.standardError = FileHandle(forWritingAtPath: errURL.path)
        return (p, out, errURL)
    }

    static func errorText(_ url: URL) -> String {
        defer { try? FileManager.default.removeItem(at: url) }
        let text = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
        return String(text.trimmingCharacters(in: .whitespacesAndNewlines).suffix(600))
    }

    /// Blocking: run the engine and return (stdout, stderr text, exit status).
    static func run(_ args: [String]) -> (Data, String, Int32) {
        let (p, out, errURL) = process(args)
        do {
            try p.run()
        } catch {
            _ = errorText(errURL)
            return (Data(), t("Could not start the engine: %@", error.localizedDescription), -1)
        }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return (data, errorText(errURL), p.terminationStatus)
    }

    /// Blocking. Call off the main thread.
    static func scan(demo: Bool = false) -> Result<ScanResult, EngineFailure> {
        let (data, err, _) = run(["--scan-json"] + (demo ? ["--demo"] : []))
        do {
            return .success(try decoder().decode(ScanResult.self, from: data))
        } catch {
            return .failure(EngineFailure(text: err.isEmpty ? t("The engine returned an unreadable answer.") : err))
        }
    }

    static func config() -> EngineConfig? {
        try? decoder().decode(EngineConfig.self, from: run(["--show-config"]).0)
    }

    /// Returns the engine's complaint, or nil when the folder list changed.
    static func changeFolder(_ flag: String, _ path: String) -> String? {
        let (_, err, status) = run([flag, path])
        return status == 0 ? nil : (err.isEmpty ? t("The engine exited with an error.") : err)
    }

    /// Blocking. Calls onEvent for every JSON line the engine prints; returns an error text or nil.
    static func apply(_ ids: [String], onEvent: (EngineEvent) -> Void) -> String? {
        let (p, out, errURL) = process(["--apply-json"] + ids)
        do {
            try p.run()
        } catch {
            _ = errorText(errURL)
            return t("Could not start the engine: %@", error.localizedDescription)
        }
        let handle = out.fileHandleForReading
        let dec = decoder()
        var buffer = Data()
        while true {
            let chunk = handle.availableData
            if chunk.isEmpty { break }
            buffer.append(chunk)
            while let nl = buffer.firstIndex(of: 0x0A) {
                let line = buffer.subdata(in: buffer.startIndex..<nl)
                buffer.removeSubrange(buffer.startIndex...nl)
                if let ev = try? dec.decode(EngineEvent.self, from: line) { onEvent(ev) }
            }
        }
        p.waitUntilExit()
        let err = errorText(errURL)
        if p.terminationStatus == 0 { return nil }
        return err.isEmpty ? t("The engine exited with an error.") : err
    }

    /// The daily pass for the LaunchAgent: offload, evict, finalize. Output goes to the agent's log.
    static func runAgent() -> Int32 {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = [script]
        p.environment = environment()
        do {
            try p.run()
        } catch {
            FileHandle.standardError.write("free-space: cannot start python3: \(error)\n".data(using: .utf8)!)
            return 1
        }
        p.waitUntilExit()
        return p.terminationStatus
    }
}

// MARK: - Model

final class AppModel: ObservableObject {
    enum Phase { case idle, scanning, results, applying, done, failed }

    struct Line: Identifiable {
        enum State { case running, done, failed }
        let id: String
        let title: String
        var state: State
        var text: String
    }

    @Published var phase: Phase = .idle
    @Published var free: Int64 = 0
    @Published var total: Int64 = 0
    @Published var pendingUpload: Int64 = 0
    @Published var categories: [Category] = []
    @Published var warnings: [String] = []
    @Published var selected: Set<String> = []
    @Published var expanded: Set<String> = []
    @Published var lines: [Line] = []
    @Published var freeBefore: Int64 = 0
    @Published var freeAfter: Int64 = 0
    @Published var errorText = ""
    @Published var folders: [String] = []
    @Published var showFolders = false
    @Published var folderError = ""
    var foldersChanged = false

    init() { refreshDisk() }

    func refreshDisk() {
        let url = URL(fileURLWithPath: "/System/Volumes/Data")
        if let v = try? url.resourceValues(forKeys: [.volumeAvailableCapacityKey, .volumeTotalCapacityKey]) {
            free = Int64(v.volumeAvailableCapacity ?? 0)
            total = Int64(v.volumeTotalCapacity ?? 0)
        }
    }

    private func selectedBytes(immediate: Bool) -> Int64 {
        categories.filter { selected.contains($0.id) && $0.immediate == immediate }
            .reduce(0) { $0 + ($1.bytes ?? 0) }
    }
    var immediateBytes: Int64 { selectedBytes(immediate: true) }
    var laterBytes: Int64 { selectedBytes(immediate: false) }

    func load(_ r: ScanResult) {
        free = r.free
        total = r.total
        pendingUpload = r.pendingUpload
        categories = r.categories
        warnings = r.warnings ?? []
        folders = r.folders ?? folders
        selected = Set(r.categories.filter { $0.checked }.map { $0.id })
        expanded = []
        phase = .results
    }

    func startScan() {
        phase = .scanning
        DispatchQueue.global(qos: .userInitiated).async {
            let result = Engine.scan()
            DispatchQueue.main.async {
                switch result {
                case .success(let r):
                    self.load(r)
                case .failure(let e):
                    self.errorText = e.text
                    self.phase = .failed
                }
            }
        }
    }

    func startApply() {
        let ids = categories.map { $0.id }.filter { selected.contains($0) }
        guard !ids.isEmpty else { return }
        lines = []
        freeBefore = free
        phase = .applying
        DispatchQueue.global(qos: .userInitiated).async {
            let failure = Engine.apply(ids) { ev in
                DispatchQueue.main.async { self.handle(ev) }
            }
            DispatchQueue.main.async {
                guard self.phase == .applying else { return }  // "finished" already arrived
                if let failure {
                    self.errorText = failure
                    self.phase = .failed
                } else if let bad = self.lines.first(where: { $0.state == .failed }) {
                    self.errorText = bad.text
                    self.phase = .failed
                } else {
                    self.refreshDisk()
                    self.freeAfter = self.free
                    self.phase = .done
                }
            }
        }
    }

    func handle(_ ev: EngineEvent) {
        switch ev.event {
        case "start":
            lines.append(Line(id: ev.id ?? UUID().uuidString, title: ev.title ?? "", state: .running, text: ""))
        case "progress":
            update(ev.id) { $0.text = ev.message ?? "" }
        case "done":
            update(ev.id) { line in
                var parts: [String] = []
                if let f = ev.freed, f > 0 { parts.append(t("freed %@", fmt(f))) }
                if let n = ev.note, !n.isEmpty { parts.append(n) }
                line.state = .done
                line.text = parts.isEmpty ? t("done") : parts.joined(separator: " · ")
            }
        case "error":
            if let id = ev.id, lines.contains(where: { $0.id == id }) {
                update(id) { line in
                    line.state = .failed
                    line.text = ev.message ?? t("error")
                }
            } else {
                lines.append(Line(id: UUID().uuidString, title: t("Error"), state: .failed, text: ev.message ?? ""))
            }
        case "finished":
            freeBefore = ev.freeBefore ?? freeBefore
            freeAfter = ev.freeAfter ?? free
            free = freeAfter
            pendingUpload = ev.pendingUpload ?? pendingUpload
            phase = .done
        default:
            break
        }
    }

    private func update(_ id: String?, _ change: (inout Line) -> Void) {
        guard let id, let i = lines.firstIndex(where: { $0.id == id }) else { return }
        change(&lines[i])
    }

    // Watched folders

    func openFolders() {
        folderError = ""
        foldersChanged = false
        if let c = Engine.config() { folders = c.folders }
        showFolders = true
    }

    func closeFolders() {
        showFolders = false
        if foldersChanged, phase == .results { startScan() }
    }

    func addFolders() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = true
        panel.prompt = t("Choose")
        guard panel.runModal() == .OK else { return }
        folderError = ""
        for url in panel.urls {
            if let complaint = Engine.changeFolder("--add-folder", url.path) { folderError = complaint }
        }
        reloadFolders()
    }

    func removeFolder(_ path: String) {
        folderError = Engine.changeFolder("--remove-folder", path) ?? ""
        reloadFolders()
    }

    private func reloadFolders() {
        foldersChanged = true
        if let c = Engine.config() { folders = c.folders }
    }
}

// MARK: - Views

struct CategoryRow: View {
    let cat: Category
    @Binding var isOn: Bool
    @Binding var expanded: Bool   // lives in the model, see the note about @State at the top

    private var isEmpty: Bool { cat.bytes == 0 }
    private var sizeText: String {
        if cat.bytes == nil { return t("size unknown") }
        return isEmpty ? t("nothing to free") : fmt(cat.bytes)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .firstTextBaseline) {
                Toggle(isOn: $isOn) {
                    Text(cat.title).font(.headline)
                }
                .toggleStyle(.checkbox)
                .disabled(isEmpty)
                Spacer()
                Text(sizeText)
                    .font(isEmpty || cat.bytes == nil ? .callout : .headline)
                    .monospacedDigit()
                    .foregroundStyle(isEmpty || cat.bytes == nil ? .secondary : .primary)
            }
            Text(cat.detail)
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if !cat.items.isEmpty || !cat.skipped.isEmpty {
                DisclosureGroup(t("What's inside"), isExpanded: $expanded) {
                    VStack(alignment: .leading, spacing: 3) {
                        ForEach(cat.items, id: \.self) { item in
                            HStack {
                                Text(item.name).lineLimit(1).truncationMode(.middle)
                                Spacer()
                                Text(fmt(item.bytes)).monospacedDigit()
                            }
                        }
                        ForEach(cat.skipped, id: \.self) { s in
                            HStack {
                                Text(t("Skipped: %@ — %@", s.name, s.reason)).lineLimit(1)
                                Spacer()
                                Text(fmt(s.bytes)).monospacedDigit()
                            }
                            .foregroundStyle(.orange)
                        }
                    }
                    .font(.callout)
                    .padding(.top, 4)
                }
                .font(.callout)
            }
        }
        .padding(.vertical, 8)
    }
}

struct FoldersView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(t("Folders to watch")).font(.title3.weight(.semibold))
            Text(t("Large files that sit idle in these folders move to iCloud Drive. A link stays in place, so nothing breaks."))
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 6) {
                if model.folders.isEmpty {
                    Text(t("No folders yet")).foregroundStyle(.secondary)
                }
                ForEach(model.folders, id: \.self) { folder in
                    HStack {
                        Image(systemName: "folder")
                        Text(folder).lineLimit(1).truncationMode(.middle)
                        Spacer()
                        Button(t("Remove")) { model.removeFolder(folder) }
                    }
                }
            }
            .frame(maxWidth: .infinity, minHeight: 90, alignment: .topLeading)
            if !model.folderError.isEmpty {
                Label(model.folderError, systemImage: "exclamationmark.triangle.fill")
                    .font(.callout)
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Button(t("Add folder…")) { model.addFolders() }
                Spacer()
                Button(t("Close")) { model.closeFolders() }
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 480)
    }
}

struct ContentView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            header
            Divider()
            Group {
                switch model.phase {
                case .idle: idle
                case .scanning: scanning
                case .results: results
                case .applying: progress(final: false)
                case .done: progress(final: true)
                case .failed: failed
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
        .padding(24)
        .frame(width: 600, height: 720)
        .sheet(isPresented: $model.showFolders) { FoldersView(model: model) }
        .onAppear {
            if CommandLine.arguments.contains("--scan"), model.phase == .idle { model.startScan() }
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(t("Free: %@ of %@", fmt(model.free), fmt(model.total)))
                .font(.title2.weight(.semibold))
            ProgressView(value: Double(max(model.total - model.free, 0)), total: Double(max(model.total, 1)))
            if model.pendingUpload > 0 {
                Label(t("%@ is still uploading to iCloud. That space is freed after the upload.", fmt(model.pendingUpload)),
                      systemImage: "icloud.and.arrow.up")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private var idle: some View {
        VStack(spacing: 14) {
            Spacer()
            Image(systemName: "internaldrive")
                .font(.system(size: 52))
                .foregroundStyle(.secondary)
            Button(t("Find what can be freed")) { model.startScan() }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .keyboardShortcut(.defaultAction)
            Text(t("You get a list first. Nothing is deleted until you press “Free up”."))
                .font(.callout)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
            Button(t("Folders…")) { model.openFolders() }
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }

    private var scanning: some View {
        VStack(spacing: 12) {
            Spacer()
            ProgressView().controlSize(.large)
            Text(t("Looking for what can be freed…")).foregroundStyle(.secondary)
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }

    private var results: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(model.warnings, id: \.self) { text in
                Label(text, systemImage: "exclamationmark.triangle.fill")
                    .font(.callout)
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(model.categories) { cat in
                        CategoryRow(cat: cat,
                                    isOn: membership(\.selected, cat.id),
                                    expanded: membership(\.expanded, cat.id))
                        Divider()
                    }
                }
                .padding(.trailing, 12)
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(t("Freed right away: %@", fmt(model.immediateBytes))).font(.headline)
                if model.laterBytes > 0 {
                    Text(t("After the upload to iCloud: %@ more", fmt(model.laterBytes)))
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
            }
            HStack {
                Button(t("Scan again")) { model.startScan() }
                Button(t("Folders…")) { model.openFolders() }
                Spacer()
                Button(t("Free up")) { model.startApply() }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(model.selected.isEmpty)
            }
        }
    }

    /// Checkbox-style binding: "is this id in that set of the model".
    private func membership(_ set: ReferenceWritableKeyPath<AppModel, Set<String>>, _ id: String) -> Binding<Bool> {
        Binding(
            get: { model[keyPath: set].contains(id) },
            set: { on in
                if on { model[keyPath: set].insert(id) } else { model[keyPath: set].remove(id) }
            })
    }

    private func progress(final: Bool) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            if final {
                let freed = max(model.freeAfter - model.freeBefore, 0)
                Text(freed > 0 ? t("Freed %@", fmt(freed)) : t("Done"))
                    .font(.title.weight(.semibold))
                Text(t("Free: %@ → %@", fmt(model.freeBefore), fmt(model.freeAfter)))
                    .foregroundStyle(.secondary)
            } else {
                Text(t("Freeing up space…")).font(.title3.weight(.semibold))
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(model.lines) { line in
                        HStack(alignment: .top, spacing: 10) {
                            stateIcon(line.state).frame(width: 18)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(line.title).font(.headline)
                                if !line.text.isEmpty {
                                    Text(line.text)
                                        .font(.callout)
                                        .foregroundStyle(.secondary)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                            }
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            if final {
                HStack {
                    Spacer()
                    Button(t("Done")) {
                        model.refreshDisk()
                        model.phase = .idle
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .keyboardShortcut(.defaultAction)
                }
            }
        }
    }

    @ViewBuilder
    private func stateIcon(_ state: AppModel.Line.State) -> some View {
        switch state {
        case .running: ProgressView().controlSize(.small)
        case .done: Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
        case .failed: Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
        }
    }

    private var failed: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label(t("It didn't work"), systemImage: "exclamationmark.triangle.fill")
                .font(.title3.weight(.semibold))
                .foregroundStyle(.orange)
            ScrollView {
                Text(model.errorText)
                    .font(.callout)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            HStack {
                Spacer()
                Button(t("Back")) {
                    model.refreshDisk()
                    model.phase = .idle
                }
            }
        }
    }
}

// MARK: - App

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

struct FreeSpaceApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var model = AppModel()

    var body: some Scene {
        Window(t("Free Space"), id: "main") {
            ContentView(model: model)
        }
        .windowResizability(.contentSize)
    }
}

/// Draws the main screens into PNG files. Needs no Screen Recording permission, because the app
/// renders its own views. With `demo` the numbers are made up, so the pictures can be published.
func renderSnapshots(to dir: String, demo: Bool) {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let model = AppModel()
    let suffix = "-" + appLang

    func shoot<V: View>(_ name: String, _ view: V, _ size: NSSize) {
        // The window background is not part of the view, so paint it here or text is invisible.
        // An off-screen window is never "key", so ask for the active look of buttons explicitly.
        let host = NSHostingView(rootView: view
            .background(Color(nsColor: .windowBackgroundColor))
            .environment(\.controlActiveState, .key))
        host.frame = NSRect(origin: .zero, size: size)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.8))
        guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return }
        host.cacheDisplay(in: host.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?
            .write(to: URL(fileURLWithPath: dir).appendingPathComponent(name + suffix + ".png"))
    }
    let main = NSSize(width: 600, height: 720)

    shoot("1-start", ContentView(model: model), main)
    guard case .success(let r) = Engine.scan(demo: demo) else { return }
    if demo {   // the header of the start screen should match the sample numbers
        model.free = r.free
        model.total = r.total
        shoot("1-start", ContentView(model: model), main)
    }
    model.load(r)
    shoot("2-list", ContentView(model: model), main)
    model.expanded = ["app-caches"]
    shoot("3-list-open", ContentView(model: model), main)
    // Replay the events of a (demo or real-but-empty) run through the same handler the button uses.
    var events: [EngineEvent] = []
    if demo {
        _ = Engine.apply(["evict", "app-caches", "dev-caches", "offload", "--demo"]) { events.append($0) }
    }
    model.lines = []
    model.phase = .applying
    for ev in events.dropLast(2) { model.handle(ev) }   // stop before the last "done" and "finished"
    shoot("4-working", ContentView(model: model), main)
    for ev in events.suffix(2) { model.handle(ev) }
    if !demo { model.phase = .done }
    shoot("5-done", ContentView(model: model), main)
    model.folders = r.folders ?? []
    shoot("6-folders", FoldersView(model: model), NSSize(width: 480, height: 250))
}

@main
enum Main {
    static func main() {
        let args = CommandLine.arguments
        if args.contains("--agent") {
            exit(Engine.runAgent())
        }
        if let i = args.firstIndex(of: "--snapshot"), i + 1 < args.count {
            renderSnapshots(to: args[i + 1], demo: args.contains("--demo"))
            exit(0)
        }
        if let i = args.firstIndex(of: "--apply-test") {
            let failure = Engine.apply(Array(args[(i + 1)...])) { ev in
                print("\(ev.event)\t\(ev.id ?? "")\tfreed=\(ev.freed.map { String($0) } ?? "-")\t\(ev.note ?? ev.message ?? "")")
            }
            print(failure.map { "FAIL: \($0)" } ?? "ok")
            exit(failure == nil ? 0 : 1)
        }
        if args.contains("--selftest") {
            switch Engine.scan(demo: args.contains("--demo")) {
            case .success(let r):
                print("lang \(appLang) free \(r.free) total \(r.total) pending \(r.pendingUpload)")
                for c in r.categories {
                    print("\(c.id)\t\(c.bytes.map { String($0) } ?? "unknown")\t\(c.checked)\t\(c.title)")
                }
                exit(0)
            case .failure(let e):
                print("FAIL: \(e.text)")
                exit(1)
            }
        }
        FreeSpaceApp.main()
    }
}
