import Darwin
import Foundation

/// 局域网广播找服务端：和 Android 版一样发 `LEDSYNC?` 到 UDP 8766，
/// 服务端回一条 `{"type":"ledsync","host":"192.168.1.13","port":8765}`。
///
/// iOS 从 14 起有「本地网络」隐私开关：第一次广播/连接会弹权限框，
/// 用户必须允许，否则这里会一直收不到应答（不是代码问题）。
enum Discovery {

    static let discoveryPort: UInt16 = 8766

    /// 阻塞调用，请放在后台线程。找不到返回 nil。
    static func find(timeoutMs: Int = 2000) -> (host: String, port: Int)? {
        let fd = socket(AF_INET, SOCK_DGRAM, 0)
        guard fd >= 0 else { return nil }
        defer { close(fd) }

        var broadcast: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_BROADCAST, &broadcast, socklen_t(MemoryLayout<Int32>.size))

        var receiveTimeout = timeval(tv_sec: 0, tv_usec: 400_000)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &receiveTimeout, socklen_t(MemoryLayout<timeval>.size))

        var target = sockaddr_in()
        target.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        target.sin_family = sa_family_t(AF_INET)
        target.sin_port = discoveryPort.bigEndian
        target.sin_addr.s_addr = inet_addr("255.255.255.255")

        let payload = Array("LEDSYNC?".utf8)
        let sent = payload.withUnsafeBytes { raw -> Int in
            guard let base = raw.baseAddress else { return -1 }
            return withUnsafePointer(to: &target) { pointer in
                pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { address in
                    sendto(fd, base, payload.count, 0, address, socklen_t(MemoryLayout<sockaddr_in>.size))
                }
            }
        }
        guard sent > 0 else { return nil }

        let capacity = 1024
        var buffer = [UInt8](repeating: 0, count: capacity)
        let deadline = Date().addingTimeInterval(Double(timeoutMs) / 1000.0)

        while Date() < deadline {
            var sender = sockaddr_in()
            var senderLength = socklen_t(MemoryLayout<sockaddr_in>.size)
            let received = buffer.withUnsafeMutableBytes { raw -> Int in
                guard let base = raw.baseAddress else { return -1 }
                return withUnsafeMutablePointer(to: &sender) { pointer in
                    pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { address in
                        recvfrom(fd, base, capacity, 0, address, &senderLength)
                    }
                }
            }
            guard received > 0 else { continue }

            let data = Data(buffer[0..<received])
            guard let any = try? JSONSerialization.jsonObject(with: data),
                  let object = any as? [String: Any] else { continue }
            guard (object["type"] as? String) == "ledsync" else { continue }
            guard let host = object["host"] as? String, !host.isEmpty else { continue }
            let port = (object["port"] as? NSNumber)?.intValue ?? 8765
            guard port > 0, port < 65536 else { continue }
            return (host, port)
        }
        return nil
    }
}
