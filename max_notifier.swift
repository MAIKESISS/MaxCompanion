import Cocoa
import UserNotifications

// 原生通知器：发送可点击通知；点击后用 userInfo 里的 url 打开本地聊天空间
// 通知图标通过 UNNotificationAttachment 显式携带，避免 bundle 图标缓存不刷新
final class AppDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    var args: [String: String] = [:]
    var exitTimer: Timer?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        parseArguments()
        center.requestAuthorization(options: [.alert, .sound]) { _, error in
            if let error = error { NSLog("授权失败: \(error)") }
            DispatchQueue.main.async {
                if self.args["body"] != nil {
                    self.sendNotification()
                }
            }
        }
    }

    private func parseArguments() {
        let argv = CommandLine.arguments
        var i = 1
        while i < argv.count {
            if argv[i].hasPrefix("--") && i + 1 < argv.count {
                let key = String(argv[i].dropFirst(2))
                args[key] = argv[i + 1]
                i += 2
            } else {
                i += 1
            }
        }
    }

    private func sendNotification() {
        let content = UNMutableNotificationContent()
        content.title = args["title"] ?? "Max"
        content.body = args["body"] ?? ""
        content.sound = .default
        if let url = args["url"] {
            content.userInfo = ["url": url]
        }
        let identifier = args["id"] ?? UUID().uuidString
        let request = UNNotificationRequest(identifier: identifier,
                                            content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request) { error in
            if let error = error { NSLog("通知发送失败: \(error)") }
            DispatchQueue.main.async {
                self.scheduleExit(after: 1.5)
            }
        }
    }

    private func scheduleExit(after interval: TimeInterval) {
        exitTimer?.invalidate()
        exitTimer = Timer.scheduledTimer(withTimeInterval: interval, repeats: false) { _ in
            NSApp.terminate(nil)
        }
    }

    // App 在前台时也展示横幅
    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler:
            @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound])
    }

    // 点击通知：打开 url 并定位到对应消息
    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        if let urlString = response.notification.request
            .content.userInfo["url"] as? String,
           let url = URL(string: urlString) {
            NSWorkspace.shared.open(url)
        }
        completionHandler()
        scheduleExit(after: 0.8)
    }
}

let application = NSApplication.shared
let appDelegate = AppDelegate()
application.delegate = appDelegate
application.run()
