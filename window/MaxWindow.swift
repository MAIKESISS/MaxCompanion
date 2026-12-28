// Max 独立窗口外壳
// 用 WKWebView 在原生窗口里承载 http://127.0.0.1:8765 的控制台 / 聊天页，
// 后端仍由 launchd（com.user.max.server / com.user.max.scheduler）常驻，
// 关掉本窗口不会停掉 Max，她会继续在后台主动找你。
// 最低支持 macOS 12。
import AppKit
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var readyTimer: Timer?
    let port = 8765
    let host = "127.0.0.1"

    let loadingHTML = """
    <html><head><meta charset="utf-8"><style>
      body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
        font-family:-apple-system,BlinkMacSystemFont;background:#f7f3ec;color:#8a7b66;font-size:15px}
      .dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#c9a87c;margin:0 3px;animation:b 1s infinite}
      .dot:nth-child(2){animation-delay:.2s}.dot:nth-child(3){animation-delay:.4s}
      @keyframes b{0%,100%{opacity:.3}50%{opacity:1}}
    </style></head><body>正在打开 Max<span class="dot"></span><span class="dot"></span><span class="dot"></span></body></html>
    """

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        ensureBackend()
        buildWindow()
        waitForBackend()
    }

    // MARK: 确保后端在跑（launchd 常驻，已加载则忽略报错）

    func ensureBackend() {
        let uid = getuid()
        let agents = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents", isDirectory: true)
        for label in ["com.user.max.server", "com.user.max.scheduler"] {
            let plist = agents.appendingPathComponent(label + ".plist")
            guard FileManager.default.fileExists(atPath: plist.path) else { continue }
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
            p.arguments = ["bootstrap", "gui/\(uid)", plist.path]
            p.standardOutput = FileHandle.nullDevice
            p.standardError = FileHandle.nullDevice
            try? p.run()
            p.waitUntilExit()
        }
    }

    func waitForBackend() {
        webView.loadHTMLString(loadingHTML, baseURL: nil)
        var attempts = 0
        let t = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            attempts += 1
            if attempts > 40 {
                self.readyTimer?.invalidate()
                let html = """
                <html><head><meta charset="utf-8"><style>
                  body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
                    font-family:-apple-system,BlinkMacSystemFont;background:#f7f3ec;color:#8a7b66;font-size:15px;line-height:1.8;padding:24px}
                  code{background:#ece6db;padding:2px 6px;border-radius:6px}
                </style></head><body><div style="max-width:520px">
                  <b>Max 后台没有启动。</b><br>
                  请先运行项目里的 <code>scripts/install_launchd.sh</code>（或 <code>scripts/start.sh</code>），
                  确认能访问 <code>http://127.0.0.1:8765/</code> 后再打开本窗口。
                </div></body></html>
                """
                self.webView.loadHTMLString(html, baseURL: nil)
                return
            }
            let url = URL(string: "http://\(self.host):\(self.port)/api/state")!
            URLSession.shared.dataTask(with: url) { _, resp, _ in
                if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                    DispatchQueue.main.async {
                        self.readyTimer?.invalidate()
                        self.webView.load(URLRequest(url: URL(string: "http://\(self.host):\(self.port)/")!))
                    }
                }
            }.resume()
        }
        readyTimer = t
    }

    // MARK: 窗口

    func buildWindow() {
        let config = WKWebViewConfiguration()
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1120, height: 780),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        // 关闭窗口只是隐藏到后台；必须保留窗口对象，否则再点 Dock 重新打开会访问已释放对象而崩溃
        window.isReleasedWhenClosed = false
        window.title = "Max"
        window.center()
        window.minSize = NSSize(width: 900, height: 600)
        window.setFrameAutosaveName("MaxWindow")

        webView = WKWebView(frame: window.contentView!.bounds, configuration: config)
        webView.autoresizingMask = [.width, .height]
        webView.allowsBackForwardNavigationGestures = true
        webView.navigationDelegate = self
        webView.uiDelegate = self
        window.contentView?.addSubview(webView)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    // MARK: 导航规则：只允许本机地址，外部链接交给系统浏览器

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let urlHost = navigationAction.request.url?.host, urlHost == host || urlHost == "localhost" {
            decisionHandler(.allow)
        } else if let url = navigationAction.request.url, url.scheme == "http" || url.scheme == "https" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
        } else {
            decisionHandler(.allow)
        }
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url {
            if let h = url.host, h == host || h == "localhost" {
                webView.load(URLRequest(url: url))
            } else {
                NSWorkspace.shared.open(url)
            }
        }
        return nil
    }

    // MARK: 生命周期：关窗口不退出，⌘Q 退出外壳（后端仍由 launchd 常驻）

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if self.window == nil {
            buildWindow()
            waitForBackend()
        } else {
            if window.isMiniaturized { window.deminiaturize(nil) }
            window.makeKeyAndOrderFront(nil)
        }
        NSApp.activate(ignoringOtherApps: true)
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        readyTimer?.invalidate()
    }

    // MARK: 菜单

    @objc func reloadPage() { webView.reload() }

    func buildMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "关于 Max",
                        action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "退出 Max",
                        action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu

        let editItem = NSMenuItem()
        mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu

        let viewItem = NSMenuItem()
        mainMenu.addItem(viewItem)
        let viewMenu = NSMenu(title: "显示")
        viewMenu.addItem(withTitle: "重新载入", action: #selector(reloadPage), keyEquivalent: "r")
        viewItem.submenu = viewMenu

        let winItem = NSMenuItem()
        mainMenu.addItem(winItem)
        let winMenu = NSMenu(title: "窗口")
        winMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        winMenu.addItem(withTitle: "缩放", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        winItem.submenu = winMenu
        NSApp.windowsMenu = winMenu

        NSApp.mainMenu = mainMenu
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
