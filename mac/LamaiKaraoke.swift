// Lamai Karaoke.app — เปิดเหมือนโปรแกรมทั่วไป ไม่ต้องใช้ Terminal
//   - เปิดแอป = เริ่มเซิร์ฟเวอร์ (Python ในโฟลเดอร์โปรเจกต์) แล้วแสดงหน้าจอคาราโอเกะในหน้าต่างของแอปเอง
//   - ปิดหน้าต่าง / Cmd+Q = หยุดเซิร์ฟเวอร์ด้วย
//   - ถ้ามีเซิร์ฟเวอร์เปิดอยู่แล้ว (เช่น รันจาก ./start.sh) ใช้ตัวนั้นเลย และไม่ปิดมันตอนออก
// สร้างด้วย mac/build.sh (ไม่ต้องใช้ Xcode)
import Cocoa
import ServiceManagement
import WebKit

let PORT = 8765
let BASE = "http://127.0.0.1:\(PORT)"

#if LAMAI_SEARCH
// start.sh runs one command per process: a query (recording discovery), an
// ASCII numeric id (connected-library lyrics file), or a verified song URL with
// its id (direct public-lyrics retrieval). Exactly one shape per payload.
func shazamCommand(_ object: Any?) -> [String: String]? {
    guard let fields = object as? [String: String] else { return nil }
    let asciiID = { (id: String) in
        let bytes = id.utf8
        return (1...16).contains(bytes.count) && bytes.allSatisfy { $0 >= 0x30 && $0 <= 0x39 }
    }
    if let query = fields["query"] {
        guard fields.count == 1, !query.isEmpty, query.count <= 120 else { return nil }
        return ["query": query]
    }
    if let url = fields["url"], let id = fields["id"] {
        guard fields.count == 2, asciiID(id), url.utf8.count <= 4096,
              url.hasPrefix("https://www.shazam.com/") else { return nil }
        return ["url": url, "id": id]
    }
    if let id = fields["id"] {
        guard fields.count == 1, asciiID(id) else { return nil }
        return ["id": id]
    }
    return nil
}
#endif

// ภาษาของเมนู/ข้อความในแอป ตามที่เลือกในหน้าเว็บ (ปุ่ม TH/DE ส่งมาทาง messageHandler "lamai")
// ยังไม่เคยเลือก: ตามภาษาของระบบ (เยอรมัน = de, นอกนั้นไทย)
var appLang: String {
    if let l = UserDefaults.standard.string(forKey: "lang"), ["th", "de"].contains(l) { return l }
    return Locale.preferredLanguages.first?.hasPrefix("de") == true ? "de" : "th"
}
func L(_ th: String, _ de: String) -> String { appLang == "de" ? de : th }

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    var window: NSWindow!
    var web: WKWebView!
    var loading: NSTextField!
    var server: Process?
    var ownsServer = false
    var readyTimer: Timer?
    var startedAt = Date()
    let projectDir = Bundle.main.object(forInfoDictionaryKey: "LKProjectDir") as? String ?? ""
    lazy var logURL: URL = {
        let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Lamai Karaoke")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("server.log")
    }()

    // MARK: - lifecycle

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()
        buildWindow()
        isServerUp { up in
            if up { self.ownsServer = false } else { self.startServer() }
            self.waitForServer()
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ note: Notification) { stopServer() }

    // MARK: - window

    func buildWindow() {
        let cfg = WKWebViewConfiguration()
        cfg.mediaTypesRequiringUserActionForPlayback = []         // เล่นเสียงได้เลยเมื่อรีโมตสั่ง (ไม่ต้องแตะจอก่อน)
        cfg.preferences.isElementFullscreenEnabled = true         // โหมดจอใหญ่
        cfg.preferences.setValue(true, forKey: "developerExtrasEnabled")  // คลิกขวา > Inspect ไว้ดูปัญหา
        cfg.userContentController.add(self, name: "lamai")        // หน้าเว็บบอกภาษาที่เลือก
        cfg.userContentController.add(self, name: "shazamSearch") // ค้นหาเพลง Shazam แบบสำรอง (native WKWebView)
        web = WKWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.allowsBackForwardNavigationGestures = false
        web.isHidden = true

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1440, height: 900),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Lamai Karaoke"
        window.minSize = NSSize(width: 820, height: 560)
        window.backgroundColor = NSColor(red: 0.043, green: 0.039, blue: 0.063, alpha: 1)
        window.collectionBehavior = [.fullScreenPrimary]
        window.center()
        window.setFrameAutosaveName("LamaiKaraokeMain")  // จำขนาด/ตำแหน่งหน้าต่าง

        let root = NSView()
        web.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(web)
        loading = NSTextField(labelWithString: L("กำลังเปิด Lamai Karaoke…", "Lamai Karaoke wird geöffnet…"))
        loading.font = .systemFont(ofSize: 18, weight: .medium)
        loading.textColor = NSColor(white: 1, alpha: 0.7)
        loading.alignment = .center
        loading.maximumNumberOfLines = 0
        loading.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(loading)
        NSLayoutConstraint.activate([
            web.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            web.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            web.topAnchor.constraint(equalTo: root.topAnchor),
            web.bottomAnchor.constraint(equalTo: root.bottomAnchor),
            loading.centerXAnchor.constraint(equalTo: root.centerXAnchor),
            loading.centerYAnchor.constraint(equalTo: root.centerYAnchor),
            loading.widthAnchor.constraint(lessThanOrEqualToConstant: 560),
        ])
        window.contentView = root
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func showMessage(_ text: String) {
        loading.stringValue = text
        loading.isHidden = false
        web.isHidden = true
    }

    // MARK: - server

    func isServerUp(_ done: @escaping (Bool) -> Void) {
        var req = URLRequest(url: URL(string: "\(BASE)/api/model")!)
        req.timeoutInterval = 1.5
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200
            DispatchQueue.main.async { done(ok) }
        }.resume()
    }

    func startServer() {
        let fm = FileManager.default
        let py = projectDir + "/.venv/bin/python"
        guard fm.isExecutableFile(atPath: py) else {
            showMessage(L("ไม่พบโปรแกรมในโฟลเดอร์\n\(projectDir)\n\nย้ายโฟลเดอร์โปรเจกต์แล้วใช่ไหม? สร้างแอปใหม่ด้วย mac/build.sh", "Programm nicht gefunden im Ordner\n\(projectDir)\n\nWurde der Projektordner verschoben? App mit mac/build.sh neu erstellen"))
            return
        }
        fm.createFile(atPath: logURL.path, contents: nil)
        let log = try? FileHandle(forWritingTo: logURL)

        // แอปที่เปิดจาก Dock/Finder ไม่ได้ PATH แบบ Terminal: เพิ่มที่อยู่ของ Homebrew (ffmpeg, uv)
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"

        ownsServer = true
        let dir = projectDir
        DispatchQueue.global(qos: .userInitiated).async {
            // อัปเดตไลบรารีให้ตรง pyproject ก่อน (เร็วมากถ้าไม่มีอะไรเปลี่ยน) ทำนอกเธรดหน้าจอ หน้าต่างจะได้ไม่ค้าง
            if let uv = ["/opt/homebrew/bin/uv", "/usr/local/bin/uv"].first(where: { fm.isExecutableFile(atPath: $0) }) {
                let sync = Process()
                sync.executableURL = URL(fileURLWithPath: uv)
                sync.arguments = ["sync", "-q"]
                sync.currentDirectoryURL = URL(fileURLWithPath: dir)
                sync.environment = env
                sync.standardOutput = log
                sync.standardError = log
                try? sync.run()
                sync.waitUntilExit()
            }
            DispatchQueue.main.async { self.launchPython(py, env: env, log: log) }
        }
    }

    func launchPython(_ py: String, env: [String: String], log: FileHandle?) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: py)
        p.arguments = ["-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", String(PORT)]
        p.currentDirectoryURL = URL(fileURLWithPath: projectDir)
        p.environment = env
        p.standardOutput = log
        p.standardError = log
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async {
                guard let self, self.ownsServer, self.server === proc else { return }
                self.server = nil
                self.showMessage(L("เซิร์ฟเวอร์หยุดทำงาน (รหัส \(proc.terminationStatus))\nดูรายละเอียดได้ที่เมนู ช่วยเหลือ > เปิดไฟล์บันทึก\nแล้วกด Cmd+R เพื่อเปิดใหม่", "Server wurde beendet (Code \(proc.terminationStatus))\nDetails unter Hilfe > Protokoll öffnen\nMit Cmd+R neu starten"))
            }
        }
        do {
            try p.run()
            server = p
        } catch {
            showMessage(L("เปิดเซิร์ฟเวอร์ไม่สำเร็จ: ", "Server konnte nicht starten: ") + error.localizedDescription)
        }
    }

    func stopServer() {
        guard ownsServer, let p = server, p.isRunning else { return }
        p.terminate()  // SIGTERM: uvicorn ปิดตัวเองเรียบร้อย
        let deadline = Date().addingTimeInterval(4)
        while p.isRunning && Date() < deadline { usleep(50_000) }
        if p.isRunning { kill(p.processIdentifier, SIGKILL) }
    }

    func waitForServer() {
        startedAt = Date()
        readyTimer?.invalidate()
        readyTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] t in
            guard let self else { return }
            self.isServerUp { up in
                if up {
                    t.invalidate()
                    self.web.load(URLRequest(url: URL(string: "\(BASE)/#player")!))
                } else if Date().timeIntervalSince(self.startedAt) > 90 {
                    t.invalidate()
                    self.showMessage(L("เปิดเซิร์ฟเวอร์ไม่ขึ้นภายใน 90 วินาที\nดูไฟล์บันทึกที่เมนู ช่วยเหลือ > เปิดไฟล์บันทึก", "Server ist nach 90 Sekunden nicht erreichbar\nProtokoll unter Hilfe > Protokoll öffnen"))
                } else if Date().timeIntervalSince(self.startedAt) > 6 {
                    // โปรเจกต์อยู่ในโฟลเดอร์ที่ macOS ป้องกัน (เดสก์ท็อป/เอกสาร): ครั้งแรกระบบจะถามสิทธิ์ และรอจนกว่าจะกดอนุญาต
                    self.loading.stringValue = L("กำลังเปิด Lamai Karaoke…\n\nถ้ามีหน้าต่างถามว่า “Lamai Karaoke ต้องการเข้าถึงไฟล์ในโฟลเดอร์เดสก์ท็อป”\nให้กด อนุญาต (ถามแค่ครั้งแรก)", "Lamai Karaoke wird geöffnet…\n\nFragt ein Fenster nach Zugriff auf den Schreibtisch-Ordner,\nbitte „Erlauben“ wählen (nur beim ersten Mal)")
                }
            }
        }
    }

    @objc func reload(_ sender: Any?) {
        if ownsServer && server == nil {  // เซิร์ฟเวอร์ล่มไป: เปิดใหม่
            showMessage(L("กำลังเปิด Lamai Karaoke…", "Lamai Karaoke wird geöffnet…"))
            startServer()
            waitForServer()
        } else {
            web.reload()
        }
    }

    // MARK: - web view

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        loading.isHidden = true
        web.isHidden = false
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        showMessage(L("โหลดหน้าไม่สำเร็จ: ", "Seite konnte nicht geladen werden: ") + error.localizedDescription + L("\nกด Cmd+R เพื่อลองใหม่", "\nMit Cmd+R erneut versuchen"))
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        showMessage(L("เชื่อมต่อเซิร์ฟเวอร์ไม่ได้: ", "Keine Verbindung zum Server: ") + error.localizedDescription + L("\nกด Cmd+R เพื่อลองใหม่", "\nMit Cmd+R erneut versuchen"))
    }

    // ลิงก์ออกนอกแอป (เช่น "ดูบน YouTube") เปิดในเบราว์เซอร์ปกติ
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url, action.targetFrame?.isMainFrame ?? true,
           let host = url.host, !["127.0.0.1", "localhost"].contains(host) {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    // ไกด์อัตโนมัติขอใช้ไมค์จากหน้าเว็บของเราเอง: ให้เลย (macOS ยังถามผู้ใช้ครั้งแรกตามปกติ)
    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        let local = ["127.0.0.1", "localhost"].contains(origin.host)
        decisionHandler(local && type == .microphone ? .grant : .deny)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }

    // MARK: - menu

    func buildMenu() {
        let main = NSMenu()

        let appItem = NSMenuItem()
        let app = NSMenu()
        app.addItem(withTitle: L("เกี่ยวกับ Lamai Karaoke", "Über Lamai Karaoke"), action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(.separator())
        let login = NSMenuItem(title: L("เปิดอัตโนมัติเมื่อเข้าสู่ระบบ", "Beim Anmelden öffnen"), action: #selector(toggleLogin(_:)), keyEquivalent: "")
        login.target = self
        app.addItem(login)
        app.addItem(.separator())
        app.addItem(withTitle: L("ซ่อน Lamai Karaoke", "Lamai Karaoke ausblenden"), action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(.separator())
        app.addItem(withTitle: L("ออกจาก Lamai Karaoke", "Lamai Karaoke beenden"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = app
        main.addItem(appItem)

        // แก้ไข: ให้ Cmd+C/V/A ใช้ได้ในช่องค้นหา
        let editItem = NSMenuItem()
        let edit = NSMenu(title: L("แก้ไข", "Bearbeiten"))
        edit.addItem(withTitle: L("เลิกทำ", "Widerrufen"), action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: L("ทำซ้ำ", "Wiederholen"), action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: L("ตัด", "Ausschneiden"), action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: L("คัดลอก", "Kopieren"), action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: L("วาง", "Einsetzen"), action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: L("เลือกทั้งหมด", "Alles auswählen"), action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        main.addItem(editItem)

        let viewItem = NSMenuItem()
        let view = NSMenu(title: L("มุมมอง", "Darstellung"))
        let r = view.addItem(withTitle: L("โหลดใหม่", "Neu laden"), action: #selector(reload(_:)), keyEquivalent: "r")
        r.target = self
        let qr = view.addItem(withTitle: L("QR สำหรับรีโมตบนมือถือ", "QR-Code für Handy-Fernbedienung"), action: #selector(showQR(_:)), keyEquivalent: "k")
        qr.target = self
        let ext = view.addItem(withTitle: L("เปิดในเบราว์เซอร์", "Im Browser öffnen"), action: #selector(openInBrowser(_:)), keyEquivalent: "b")
        ext.target = self
        view.addItem(.separator())
        let fs = view.addItem(withTitle: L("เต็มจอ", "Vollbild"), action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fs.keyEquivalentModifierMask = [.command, .control]
        viewItem.submenu = view
        main.addItem(viewItem)

        let winItem = NSMenuItem()
        let win = NSMenu(title: L("หน้าต่าง", "Fenster"))
        win.addItem(withTitle: L("ย่อ", "Im Dock ablegen"), action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: L("ปิด", "Schließen"), action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winItem.submenu = win
        main.addItem(winItem)
        NSApp.windowsMenu = win

        let helpItem = NSMenuItem()
        let help = NSMenu(title: L("ช่วยเหลือ", "Hilfe"))
        let lg = help.addItem(withTitle: L("เปิดไฟล์บันทึก", "Protokoll öffnen"), action: #selector(openLog(_:)), keyEquivalent: "")
        lg.target = self
        let pf = help.addItem(withTitle: L("เปิดโฟลเดอร์โปรเจกต์", "Projektordner öffnen"), action: #selector(openProject(_:)), keyEquivalent: "")
        pf.target = self
        helpItem.submenu = help
        main.addItem(helpItem)

        NSApp.mainMenu = main
    }

    func validateMenuItem(_ item: NSMenuItem) -> Bool {
        if item.action == #selector(toggleLogin(_:)) {
            item.state = SMAppService.mainApp.status == .enabled ? .on : .off
        }
        return true
    }

    @objc func toggleLogin(_ sender: Any?) {
        do {
            if SMAppService.mainApp.status == .enabled { try SMAppService.mainApp.unregister() }
            else { try SMAppService.mainApp.register() }
        } catch {
            let a = NSAlert()
            a.messageText = L("ตั้งค่าเปิดอัตโนมัติไม่สำเร็จ", "Autostart konnte nicht eingerichtet werden")
            a.informativeText = error.localizedDescription + L("\nตั้งเองได้ที่ การตั้งค่าระบบ > ทั่วไป > รายการเข้าสู่ระบบ", "\nManuell unter Systemeinstellungen > Allgemein > Anmeldeobjekte")
            a.runModal()
        }
    }

    // หน้าเว็บกดปุ่ม TH/DE: จำไว้ แล้วสร้างเมนูใหม่เป็นภาษานั้น
    func userContentController(_ c: WKUserContentController, didReceive msg: WKScriptMessage) {
        if msg.name == "shazamSearch" { shazamHandle(msg); return }
        guard msg.name == "lamai", let body = msg.body as? [String: Any],
              let l = body["lang"] as? String, ["th", "de"].contains(l), l != appLang ||
                UserDefaults.standard.string(forKey: "lang") == nil else { return }
        UserDefaults.standard.set(l, forKey: "lang")
        buildMenu()
    }

    // MARK: - Shazam last-resort song discovery (native WKWebView)
    //
    // Also searched explicitly from the unified finder. Two commands, each
    // in a SEPARATE nonpersistent WebView (no player bridge, no microphone, no
    // autoplay, no cookies): "search" runs Shazam's public "Search for music"
    // field and returns matching song records (title/artist/id/url — metadata
    // only); "lyrics" fetches the public lyrics page of ONE user-selected
    // verified row and returns plain text (headings ignored, no timings).
    // Commands are accepted only from the trusted local main frame at the exact
    // BASE origin. No private API, token reuse, spoofing, or challenge bypass.

    private func shazamHandle(_ msg: WKScriptMessage) {
        guard let body = msg.body as? [String: Any],
              let reqId = body["reqId"] as? Int else { return }
        // Same player, main frame, exact BASE origin (http://127.0.0.1:<port>):
        // this handler is registered on the player view, which loads only BASE
        // (external navigation is handed to the default browser above), so a
        // message from any other frame or origin is ignored.
        let origin = msg.frameInfo.securityOrigin
        guard msg.webView === web, msg.frameInfo.isMainFrame,
              origin.protocol == "http", origin.host == "127.0.0.1",
              origin.port == PORT else { return }
        switch body["cmd"] as? String {
        case "search":
            if let query = body["query"] as? String { shazamSearch(query: query, reqId: reqId) }
        case "lyrics":
            if let url = body["url"] as? String, let id = body["id"] as? String {
                shazamLyrics(urlString: url, songID: id, reqId: reqId)
            }
        default:
            break
        }
    }

    // A separate delegate keeps external links away from the player's open-in-browser policy.
    private final class ShazamNavigation: NSObject, WKNavigationDelegate {
        let songID: String?
        init(_ id: String?) { songID = id }
        func permits(_ url: URL?) -> Bool {
            guard let url, url.scheme == "https", url.host == "www.shazam.com",
                  url.user == nil, url.password == nil, url.port == nil || url.port == 443 else { return false }
            let parts = url.pathComponents.dropFirst()
            let localized = parts.first?.range(of: #"^[a-z]{2}(-[a-z]{2})?$"#, options: .regularExpression) != nil
            let route = Array(parts.dropFirst(localized ? 1 : 0))
            guard let songID else { return route.isEmpty }
            return route.count == 3 && route[0] == "song" && route[1] == songID &&
                songID.range(of: #"^[0-9]+$"#, options: .regularExpression) != nil && ![".", ".."].contains(route[2])
        }
        func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            decisionHandler(action.targetFrame?.isMainFrame == true && permits(action.request.url) ? .allow : .cancel)
        }
        func webView(_ view: WKWebView, decidePolicyFor response: WKNavigationResponse,
                     decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            let status = (response.response as? HTTPURLResponse)?.statusCode ?? 200
            decisionHandler(permits(response.response.url) && status == 200 ? .allow : .cancel)
        }
    }
    private var shazamNavigation = ShazamNavigation(nil)
    private weak var shazamView: WKWebView?
    private func shazamMakeWeb(songID: String? = nil) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()              // fresh: no cookies/storage retained
        cfg.mediaTypesRequiringUserActionForPlayback = .all   // no autoplay
        shazamView?.stopLoading()
        let view = WKWebView(frame: CGRect(x: 0, y: 0, width: 1200, height: 800), configuration: cfg)
        shazamNavigation = ShazamNavigation(songID)
        view.navigationDelegate = shazamNavigation
        shazamView = view
        return view
    }

    private func shazamReply(_ reqId: Int, _ dict: [String: Any]) {
        #if LAMAI_SEARCH
        // The command-line process has no player WebView or HTTP listener.
        guard let data = try? JSONSerialization.data(withJSONObject: dict) else { exit(1) }
        FileHandle.standardOutput.write(data)
        exit(0)
        #else
        guard web.url?.scheme == "http", web.url?.host == "127.0.0.1", web.url?.port == PORT,
              let data = try? JSONSerialization.data(withJSONObject: dict),
              let json = String(data: data, encoding: .utf8) else { return }
        web.evaluateJavaScript("window.__lamaiShazamReply&&window.__lamaiShazamReply(\(reqId),\(json))", completionHandler: nil)
        #endif
    }

    private func shazamJS(_ view: WKWebView, _ js: String, _ done: @escaping (String?) -> Void) {
        guard view === shazamView else { return }
        view.evaluateJavaScript(js) { value, _ in
            if view === self.shazamView { done(value as? String) }
        }
    }

    fileprivate func shazamSearch(query raw: String, reqId: Int) {
        let query = String(raw.prefix(200)).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { shazamReply(reqId, ["ok": false, "error": "empty"]); return }
        let view = shazamMakeWeb()   // separate WebView per search: independent, no shared state
        view.load(URLRequest(url: URL(string: "https://www.shazam.com/")!))
        shazamAwaitReady(view, query: query, reqId: reqId, tries: 0)
    }

    private func shazamAwaitReady(_ view: WKWebView, query: String, reqId: Int, tries: Int) {
        // Wait for the public search input to exist (page hydrated enough to hold it).
        let js = "(()=>{let i=document.querySelector('input[data-search-input]')||[...document.querySelectorAll('input')].find(x=>(x.placeholder||'')==='Search for music');return i?'ready':'notready'})()"
        shazamJS(view, js) { res in
            if res == "ready" { self.shazamType(view, query: query, reqId: reqId, retyped: false) }
            else if tries >= 16 { self.shazamReply(reqId, ["ok": false, "error": "load"]) }
            else { DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.shazamAwaitReady(view, query: query, reqId: reqId, tries: tries + 1) } }
        }
    }

    // The query travels as JSON-encoded data (a quoted string literal), never as
    // executable interpolation. Built once, reused for the initial type and re-type.
    private func shazamInsertJS(_ query: String) -> String {
        let arg = (try? JSONEncoder().encode(query)).flatMap { String(data: $0, encoding: .utf8) } ?? "\"\""
        return "(()=>{let i=document.querySelector('input[data-search-input]')||[...document.querySelectorAll('input')].find(x=>(x.placeholder||'')==='Search for music');if(!i)return 'noinput';i.focus();i.select();document.execCommand('insertText',false,\(arg));return 'typed'})()"
    }

    private func shazamType(_ view: WKWebView, query: String, reqId: Int, retyped: Bool) {
        shazamJS(view, shazamInsertJS(query)) { res in
            guard res == "typed" else { self.shazamReply(reqId, ["ok": false, "error": "input"]); return }
            self.shazamAwaitSuggestions(view, query: query, reqId: reqId, tries: 0, retyped: retyped)
        }
    }

    private func shazamAwaitSuggestions(_ view: WKWebView, query: String, reqId: Int, tries: Int, retyped: Bool) {
        // Key on actual /song/ suggestion links: the "no results" empty-state text
        // coexists with real rows in the DOM, so innerText alone is not trustworthy.
        // Keep the original encoded href; never derive a slug from a Thai title.
        let js = #"""
        (() => {
          const input = document.querySelector('input[data-search-input],input[placeholder="Search for music"]');
          const scope = input?.parentElement?.parentElement;
          const blocked = performance.getEntriesByType('resource').some(r => r.name.includes('search') &&
            !r.name.includes('/_next/') && [401,403,405,429].includes(r.responseStatus));
          const links = [...(scope?.querySelectorAll('a[href*="/song/"]') || [])].slice(0,8).map(a => {
            const lines = el => (el?.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
            let [title,artist] = lines(a);
            if (!artist) [title,artist] = lines(a.parentElement);
            return {url:a.href, title, artist};
          });
          return JSON.stringify({blocked, links});
        })()
        """#
        shazamJS(view, js) { res in
            guard let res, let data = res.data(using: .utf8),
                  let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
                if tries >= 22 { self.shazamReply(reqId, ["ok": false, "error": "timeout"]) }
                else { DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.shazamAwaitSuggestions(view, query: query, reqId: reqId, tries: tries + 1, retyped: retyped) } }
                return
            }
            if obj["blocked"] as? Bool == true { self.shazamReply(reqId, ["ok": false, "error": "blocked"]); return }
            let links = obj["links"] as? [[String: Any]] ?? []
            if !links.isEmpty { self.shazamReply(reqId, ["ok": true, "results": links]); return }
            if tries >= 22 { self.shazamReply(reqId, ["ok": true, "results": []]); return }
            if tries == 8 && !retyped {
                // No suggestions yet: the first insertText may have landed before the
                // page's handlers attached. Re-type once (shared polling budget), then continue.
                self.shazamJS(view, self.shazamInsertJS(query)) { _ in
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.shazamAwaitSuggestions(view, query: query, reqId: reqId, tries: 9, retyped: true) }
                }
                return
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.shazamAwaitSuggestions(view, query: query, reqId: reqId, tries: tries + 1, retyped: retyped) }
        }
    }

    // Selected verified row -> that row's public lyrics, nothing else: separate
    // nonpersistent WebView per fetch, the row URL used as-is (no guessed slugs).
    fileprivate func shazamLyrics(urlString: String, songID: String, reqId: Int) {
        guard urlString.utf8.count <= 4096, let url = URL(string: urlString), ShazamNavigation(songID).permits(url) else {
            shazamReply(reqId, ["ok": false, "error": "url"]); return
        }
        let view = shazamMakeWeb(songID: songID)
        view.load(URLRequest(url: url))
        shazamAwaitLyrics(view, songID: songID, reqId: reqId, tries: 0)
    }

    // An unchanged address bar can still contain a different recording. Check the
    // page's canonical link as well, and send its identity for comparison with the row.
    private func shazamAwaitLyrics(_ view: WKWebView, songID: String, reqId: Int, tries: Int) {
        let js = #"""
        (() => {
          const canonical = document.querySelector('link[rel="canonical"]')?.href;
          const name = document.title.match(/^(.+) - (.+?): /);
          const block = document.querySelector('[class*="lyricsBlock"]');
          if (!canonical || !name || !block) return null;
          const lines = [...block.querySelectorAll('[class*="lyricSection"] > div')]
            .filter(el => el.getClientRects().length && !el.closest('[hidden],[aria-hidden="true"]'))
            .map(el => el.innerText.trim()).filter(t => t && !/^\[.*\]$/.test(t));
          const text = lines.join('\n');
          return JSON.stringify({canonical, title:name[1], artist:name[2], text:text.length <= 30000 ? text : ''});
        })()
        """#
        shazamJS(view, js) { res in
            guard let res, let data = res.data(using: .utf8),
                  let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
                if tries >= 20 { self.shazamReply(reqId, ["ok": false, "error": "timeout"]); return }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.shazamAwaitLyrics(view, songID: songID, reqId: reqId, tries: tries + 1) }
                return
            }
            guard self.shazamNavigation.permits(view.url), let canonical = obj["canonical"] as? String,
                  self.shazamNavigation.permits(URL(string: canonical)),
                  let title = obj["title"] as? String, let artist = obj["artist"] as? String,
                  let text = obj["text"] as? String, !text.isEmpty else {
                self.shazamReply(reqId, ["ok": false, "error": "unverified"]); return
            }
            self.shazamReply(reqId, ["ok": true, "id": songID, "title": title, "artist": artist, "text": text])
        }
    }

    @objc func showQR(_ sender: Any?) {
        web.evaluateJavaScript("document.getElementById('qrBtn')?.click()")
    }

    @objc func openInBrowser(_ sender: Any?) {
        NSWorkspace.shared.open(URL(string: "http://localhost:\(PORT)/")!)
    }

    @objc func openLog(_ sender: Any?) { NSWorkspace.shared.open(logURL) }

    @objc func openProject(_ sender: Any?) { NSWorkspace.shared.open(URL(fileURLWithPath: projectDir)) }
}

let app = NSApplication.shared
let delegate = AppDelegate()
#if LAMAI_SEARCH
// start.sh: one search or connected-library lyrics read on stdin, one JSON
// response, no app window. Discovery first; an id reads library/lyrics.
app.setActivationPolicy(.prohibited)
let input = FileHandle.standardInput.readDataToEndOfFile()
guard input.count <= 4096, let object = try? JSONSerialization.jsonObject(with: input),
      let fields = shazamCommand(object) else { exit(2) }
if let url = fields["url"], let id = fields["id"] {
    // Direct authorized retrieval: the verified row's public lyrics page.
    // The same shazamLyrics path the desktop app uses (canonical + identity
    // re-validated inside), replying as plain text on stdout.
    DispatchQueue.main.async { delegate.shazamLyrics(urlString: url, songID: id, reqId: 1) }
    DispatchQueue.main.asyncAfter(deadline: .now() + 21) { exit(3) }
    app.run()
    exit(0)
}
if let id = fields["id"] {
    if let text = LamaiProvider.local("shazam-\(id)") {
        FileHandle.standardOutput.write(try! JSONSerialization.data(withJSONObject: ["local": text]))
    } else { print("{}") }
    exit(0)
}
let query = fields["query"] ?? ""
DispatchQueue.main.async { delegate.shazamSearch(query: query, reqId: 1) }
DispatchQueue.main.asyncAfter(deadline: .now() + 21) { exit(3) }
#else
app.delegate = delegate
app.setActivationPolicy(.regular)
#endif
app.run()
