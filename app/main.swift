import AppKit
import WebKit

@MainActor
final class Workbench: NSObject, NSApplicationDelegate, NSWindowDelegate, WKScriptMessageHandler, WKNavigationDelegate {
    let snapshot: Schematic?
    let resources = Bundle.main.resourceURL!
    let cli = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/circuitcraft")
    var index: URL { resources.appendingPathComponent("ui/index.html") }
    var window: NSWindow!
    var web: WKWebView!
    var active: DispatchSemaphore?
    var quitting = false
    var loaded = false
    var panel = false
    var appearance: WorkbenchAppearance
    let examples: Set<String> = [
        "orion-reset.cir", "preamp.cir", "driver.cir", "comparator.cir", "instrumentation.cir",
        "acquisition.cir", "trace.json", "buck.json", "adc-quality.json", "two-tone.json",
        "divider.json", "settling.json", "hot-switch.json", "matched-divider.json", "three-pole.json", "long-trace.json"
    ]
    init(snapshot: Schematic?) {
        self.snapshot = snapshot
        self.appearance = snapshot?.appearance ?? WorkbenchAppearance.current
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        menu()
        let bounds = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1440,height: 960)
        let w = max(1, bounds.width-8), h = max(1,bounds.height-35)
        window = NSWindow(contentRect: NSRect(x: 0,y: 0,width: min(1440,w),height: min(900,h)),
                          styleMask: [.titled,.closable,.miniaturizable,.resizable], backing: .buffered, defer: false)
        window.title = "CircuitCraft"
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.contentMinSize = NSSize(width: min(960,w), height: min(620,h))
        window.center()
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.preferences.javaScriptCanOpenWindowsAutomatically = false
        cfg.userContentController.add(self, name: "circuit")
        appearance.apply(to: cfg.userContentController)
        web = WKWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = self
        window.contentView = web
        #if WORKBENCH_TEST
        window.setContentSize(NSSize(width:1440,height:900))
        window.alphaValue = 0
        window.orderBack(nil)
        DispatchQueue.main.asyncAfter(deadline: .now()+110) { fputs("Test timed out\n", stderr); exit(9) }
        #else
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        #endif
        web.loadFileURL(index, allowingReadAccessTo: index.deletingLastPathComponent())
    }

    func menu() {
        let bar = NSMenu()
        let t = appearance.label
        func group(_ name: String) -> NSMenu {
            let m = NSMenu(title: name)
            bar.addItem(withTitle: name, action: nil, keyEquivalent: "").submenu = m
            return m
        }
        let app = group("CircuitCraft")
        app.addItem(withTitle: t("隐藏 CircuitCraft","Hide CircuitCraft"), action:#selector(NSApplication.hide(_:)), keyEquivalent:"h")
        app.addItem(withTitle: t("退出 CircuitCraft","Quit CircuitCraft"), action:#selector(NSApplication.terminate(_:)), keyEquivalent:"q")
        let file = group(t("文件","File"))
        if snapshot == nil {
            for (name, key, id) in [(t("打开…","Open…"),"o","open"),(t("另存为…","Save As…"),"S","save"),
                                    (t("运行","Run"),"\r","run")] {
                let item = file.addItem(withTitle: name, action:#selector(action(_:)), keyEquivalent: key)
                item.target = self
                item.representedObject = id
            }
        }
        file.addItem(withTitle:t("关闭","Close"), action:#selector(NSWindow.performClose(_:)), keyEquivalent:"w")
        let edit = group(t("编辑","Edit"))
        for (name,key,sel) in [(t("撤销","Undo"),"z","undo:"),(t("重做","Redo"),"Z","redo:"),
                               (t("剪切","Cut"),"x","cut:"),(t("复制","Copy"),"c","copy:"),
                               (t("粘贴","Paste"),"v","paste:"),(t("全选","Select All"),"a","selectAll:")] {
            edit.addItem(withTitle:name, action:NSSelectorFromString(sel), keyEquivalent:key)
        }
        NSApp.mainMenu = bar
    }

    @objc func action(_ sender: NSMenuItem) {
        if loaded, !panel, let key = sender.representedObject as? String {
            send(["event":"action", "key":key])
        }
    }

    func canDiscard() -> Bool {
        guard !panel else { return false }
        guard window?.isDocumentEdited == true else { return true }
        let alert = NSAlert()
        alert.messageText = appearance.label("放弃未保存的更改？","Discard unsaved changes?")
        alert.informativeText = appearance.label("若要保留输入，请取消并选择「另存为」。","To keep the input, cancel and choose Save As.")
        alert.addButton(withTitle: appearance.label("取消","Cancel"))
        alert.addButton(withTitle: appearance.label("放弃更改","Discard"))
        return alert.runModal() == .alertSecondButtonReturn
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        guard canDiscard() else { return false }
        sender.isDocumentEdited = false
        return true
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard canDiscard() else { return .terminateCancel }
        quitting = true
        guard let active else { return .terminateNow }
        active.signal()
        return .terminateLater
    }

    func local(_ url: URL?) -> Bool {
        url?.isFileURL == true && url?.standardizedFileURL.path == index.standardizedFileURL.path
    }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        decisionHandler(!loaded && action.targetFrame?.isMainFrame == true && local(action.request.url) ? .allow : .cancel)
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        failure(error.localizedDescription)
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        active?.signal()
        failure(appearance.label("工作台已停止，请重新打开。","The workbench stopped. Please reopen it."))
    }

    func failure(_ text: String) {
        #if WORKBENCH_TEST
        fputs(text+"\n",stderr)
        exit(3)
        #else
        let alert = NSAlert()
        alert.messageText = text
        alert.runModal()
        #endif
    }
    func send(_ data: [String: Any]) {
        web.callAsyncJavaScript("window.receive(packet)", arguments: ["packet":data], in: nil, in: .page) { result in
            if case .failure(let err) = result { self.failure(err.localizedDescription) }
        }
    }
    func reply(_ id: Int, _ text: String = "", name: String = "", status: String = "ok") {
        send(["event":"reply","id":id,"text":text,"name":name,"status":status])
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, local(message.frameInfo.request.url), !quitting,
              let p = message.body as? [String: Any], let action = p["action"] as? String else { return }
        let text = p["text"] as? String ?? ""
        let id = p["id"] as? Int ?? 0
        let name = p["name"] as? String ?? ""
        do {
            switch action {
            case "ready":
                guard !loaded else { return }
                loaded = true
                if let snapshot { send(["event":"snapshot", "data":snapshot.packet]) }
                else { send(["event":"start"]) }
                #if WORKBENCH_TEST
                if let file = ProcessInfo.processInfo.environment["CRAFT_TEST_DRIVER"] {
                    let driver = try String(contentsOfFile:file, encoding:.utf8)
                    web.callAsyncJavaScript(driver, arguments:[:], in:nil, in:.page) { outcome in
                        if case .failure(let error) = outcome { self.failure(error.localizedDescription) }
                    }
                }
                #endif
            case "preferences":
                if snapshot == nil {
                    if let a = WorkbenchAppearance.save(text) { appearance = a }
                } else if let a = try? JSONDecoder().decode(WorkbenchAppearance.self, from:Data(text.utf8)) {
                    appearance = a
                }
                appearance.apply(to: controller)
                menu()
            case "dirty" where snapshot == nil:
                window.isDocumentEdited = p["value"] as? Bool == true
            case "focus":
                guard let snapshot, !panel, active == nil else { return }
                let line = try snapshot.response(key: text,name:name)
                try FileHandle.standardOutput.write(contentsOf:line)
                NSApp.terminate(nil)
            case "cancel":
                active?.signal()
            case "run":
                guard active == nil, !panel, snapshot == nil || name == "spectrum" else {
                    throw Problem(tr("求解器忙或输入只读", "Busy or read-only input"))
                }
                let job = try AnalysisJob(name,matrix:p["matrix"] as? String ?? "",text:text)
                let stop = DispatchSemaphore(value:0)
                active = stop
                let program = cli
                DispatchQueue.global(qos:.userInitiated).async {
                    let result = Result { () -> (String, String, String) in
                        let digest = try Compatibility.validate(program, job: job, cancel: stop)
                        let text = try job.run(program, cancel: stop)
                        return (text, digest, job.command == "solve" ? Compatibility.resultDigest(text) : "")
                    }
                    DispatchQueue.main.async {
                        self.active = nil
                        if self.quitting { NSApp.reply(toApplicationShouldTerminate:true);return }
                        switch result {
                        case .success(let output):
                            self.send(["event":"reply", "id":id, "text":output.0, "status":"ok",
                                       "digest":output.1, "resultDigest":output.2,
                                       "version":Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? ""])
                        case .failure(let err):self.reply(id,err.localizedDescription,status:"error")
                        }
                    }
                }
            case "example", "open":
                guard active == nil, snapshot == nil, canDiscard() else { reply(id,status:"cancel");return }
                var url: URL
                if action == "example" {
                    guard examples.contains(name) else { throw Problem("Unknown example") }
                    url = resources.appendingPathComponent("examples/"+name)
                } else {
                    panel = true
                    defer { panel = false }
                    let picker = NSOpenPanel()
                    picker.allowsMultipleSelection = false
                    picker.canChooseDirectories = false
                    localizePanel(picker)
                    guard picker.runModal() == .OK, let chosen = picker.url else {
                        reply(id,status:"cancel");return
                    }
                    url = chosen
                }
                guard (try url.resourceValues(forKeys:[.isRegularFileKey])).isRegularFile == true else {
                    throw Problem(tr("请选择普通文件。","Choose a regular file."))
                }
                let h = try FileHandle(forReadingFrom:url)
                defer { try? h.close() }
                let data = try h.read(upToCount: 6*1024*1024+1) ?? Data()
                guard data.count <= 6*1024*1024, let input = String(data:data,encoding:.utf8), !input.contains("\0")
                else { throw Problem(tr("请选择 6 MiB 以内的 UTF-8 文本。","Select UTF-8 text up to 6 MiB.")) }
                reply(id,input,name:url.lastPathComponent)
            case "save", "export":
                guard !panel, active == nil, action == "export" || snapshot == nil else {
                    reply(id,status:"cancel");return
                }
                panel = true
                defer { panel = false }
                let picker = NSSavePanel()
                localizePanel(picker)
                picker.nameFieldStringValue = (name as NSString).lastPathComponent
                guard picker.runModal() == .OK, let url = picker.url else {reply(id,status:"cancel");return}
                try Data(text.utf8).write(to:url,options:.atomic)
                reply(id,name:url.lastPathComponent)
            #if WORKBENCH_TEST
            case "finish":
                fputs(text+"\n",stderr)
                exit(p["ok"] as? Bool == true ? 0 : 4)
            case "capture":
                let safe = String(name.filter { $0.isLetter || $0.isNumber || $0 == "-" })
                guard let base = ProcessInfo.processInfo.environment["CRAFT_TEST_OUTPUT"] else { return }
                web.takeSnapshot(with:nil) { image, error in
                    guard let image, let tiff = image.tiffRepresentation, let bmp = NSBitmapImageRep(data:tiff),
                          let png = bmp.representation(using:.png, properties:[:]) else {exit(5)}
                    do { try png.write(to:URL(fileURLWithPath:base).appendingPathComponent(safe+".png")) }
                    catch { exit(6) }
                    self.reply(id)
                }
            case "resize":
                if let w = p["width"] as? Int, let h = p["height"] as? Int {
                    window.setContentSize(NSSize(width:w,height:h))
                }
                reply(id)
            #endif
            default: return
            }
        } catch { reply(id,error.localizedDescription,status:"error") }
    }
}

var bridge: Schematic?
if CommandLine.arguments.dropFirst().first == "--pcb-bridge" {
    do {
        var input = Data()
        let limit = 24*1024*1024
        while input.count <= limit,
              let bytes = try FileHandle.standardInput.read(upToCount:min(65536,limit+1-input.count)), !bytes.isEmpty {
            input += bytes
        }
        bridge = try Schematic(input)
    } catch { fputs("Invalid CircuitCraft probe snapshot\n",stderr);exit(2) }
}
MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = Workbench(snapshot:bridge)
    app.delegate = delegate
    #if WORKBENCH_TEST
    app.setActivationPolicy(.accessory)
    #else
    app.setActivationPolicy(.regular)
    #endif
    withExtendedLifetime(delegate) { app.run() }
}
