import Foundation
import UIKit

/// 本机持久化：地址、设备编号、备注名、常亮开关。
/// 和 Android 的 SharedPreferences 一一对应，键名保持一致，方便现场对照。
enum Prefs {
    private static let defaults = UserDefaults.standard

    static var host: String {
        get { defaults.string(forKey: "host") ?? "" }
        set { defaults.set(newValue, forKey: "host") }
    }

    static var portText: String {
        get {
            let v = defaults.string(forKey: "port") ?? ""
            return v.isEmpty ? "8765" : v
        }
        set { defaults.set(newValue, forKey: "port") }
    }

    static var deviceId: String {
        get {
            let v = defaults.string(forKey: "deviceId") ?? ""
            return v.isEmpty ? defaultDeviceId() : v
        }
        set { defaults.set(newValue, forKey: "deviceId") }
    }

    static var deviceName: String {
        get { defaults.string(forKey: "deviceName") ?? "" }
        set { defaults.set(newValue, forKey: "deviceName") }
    }

    static var keepAwake: Bool {
        get { defaults.bool(forKey: "keepAwake") }
        set { defaults.set(newValue, forKey: "keepAwake") }
    }

    /// 和 Android 版同样的规则：取本机唯一号的末 4 位，前面加 P。
    /// iOS 用 identifierForVendor（同一 App 在同一台手机上稳定）。
    static func defaultDeviceId() -> String {
        let raw = UIDevice.current.identifierForVendor?.uuidString.replacingOccurrences(of: "-", with: "") ?? ""
        let tail = String(raw.suffix(4)).uppercased()
        return "P" + (tail.isEmpty ? "0001" : tail)
    }
}

/// 把二维码里的各种写法归一成 (host, port)。
/// 支持 `ledsync://192.168.1.13:8765`、`http://ip:8765/`、`ws://ip:8765/ws`、裸 `ip:port`。
enum AddressParser {
    static func parse(_ raw: String?) -> (host: String, port: Int)? {
        guard var text = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else {
            return nil
        }
        if let newline = text.firstIndex(of: "\n") {
            text = String(text[..<newline]).trimmingCharacters(in: .whitespaces)
        }
        if let scheme = text.range(of: "://") {
            text = String(text[scheme.upperBound...])
        }
        if let cut = text.firstIndex(where: { $0 == "/" || $0 == "?" || $0 == "#" }) {
            text = String(text[..<cut])
        }
        guard !text.isEmpty else { return nil }

        var host = ""
        var portPart: String?

        if text.hasPrefix("[") {
            guard let end = text.firstIndex(of: "]") else { return nil }
            host = String(text[text.index(after: text.startIndex)..<end])
            var rest = String(text[text.index(after: end)...])
            if rest.hasPrefix(":") { rest.removeFirst() }
            portPart = rest.isEmpty ? nil : rest
        } else {
            let colons = text.filter { $0 == ":" }.count
            if colons == 1, let idx = text.lastIndex(of: ":") {
                host = String(text[..<idx])
                portPart = String(text[text.index(after: idx)...])
            } else {
                host = text
            }
        }

        host = host.trimmingCharacters(in: .whitespaces)
        guard !host.isEmpty else { return nil }
        let port = portPart.flatMap { Int($0) } ?? 8765
        guard port > 0, port < 65536 else { return nil }
        return (host, port)
    }
}
