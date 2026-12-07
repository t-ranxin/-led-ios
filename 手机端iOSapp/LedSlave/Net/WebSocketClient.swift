import Foundation
import Network

enum WsError: LocalizedError {
    case badPort
    case timeout
    case refused(String)
    case badHandshake
    case closed

    var errorDescription: String? {
        switch self {
        case .badPort:
            return "端口不合法"
        case .timeout:
            return "连接超时（检查 IP、端口、是否同一 Wi-Fi）"
        case .refused(let reason):
            return reason
        case .badHandshake:
            return "WebSocket 握手失败（服务端未按 RFC6455 应答）"
        case .closed:
            return "连接已关闭"
        }
    }
}

/// 极简 WebSocket 客户端（RFC6455 子集）。
///
/// 和 Android 版一样不用 RS WebSocket 库：
///   · 现场是离线局域网，少一层依赖就少一类问题；
///   · 自己控 TCP_NODELAY 和帧的读写时机，时钟校准才拿得到真实的 RTT；
///   · 服务端本身就是零依赖的 RFC6455 子集实现，这里正对着它写。
final class WebSocketClient {

    private let host: String
    private let port: UInt16
    private let path: String
    private let queue = DispatchQueue(label: "ledsync.ws.client")
    private let lock = NSLock()

    private var connection: NWConnection?
    private var buffer = Data()
    private var fragment = Data()
    private var fragmentOpcode: UInt8 = 0

    private var _open = false
    private var _closed = false
    private var closedNotified = false

    private var readyError: Error?
    private let readySemaphore = DispatchSemaphore(value: 0)

    var onMessage: (([String: Any]) -> Void)?
    var onClosed: ((String) -> Void)?

    init(host: String, port: UInt16, path: String = "/ws") {
        self.host = host
        self.port = port
        self.path = path
    }

    var isOpen: Bool {
        lock.lock()
        defer { lock.unlock() }
        return _open && !_closed
    }

    /// 建立 TCP、完成 HTTP Upgrade 后返回；失败抛错，由调用方决定重试节奏。
    func connect(timeout: TimeInterval = 4) throws {
        guard let endpointPort = NWEndpoint.Port(rawValue: port) else {
            throw WsError.badPort
        }

        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        tcp.connectionTimeout = max(1, Int(timeout))
        let parameters = NWParameters(tls: nil, tcp: tcp)
        parameters.allowLocalEndpointReuse = true

        let connection = NWConnection(host: NWEndpoint.Host(host), port: endpointPort, using: parameters)
        self.connection = connection

        connection.stateUpdateHandler = { [weak self] state in
            guard let self = self else { return }
            switch state {
            case .ready:
                self.readySemaphore.signal()
            case .failed(let error):
                self.readyError = error
                self.readySemaphore.signal()
                self.notifyClosed("连接失败：\(error.localizedDescription)")
            case .cancelled:
                self.notifyClosed("连接已断开")
            default:
                break
            }
        }
        connection.start(queue: queue)

        if readySemaphore.wait(timeout: .now() + timeout + 0.6) == .timedOut {
            connection.cancel()
            throw WsError.timeout
        }
        if let error = readyError {
            connection.cancel()
            throw WsError.refused(error.localizedDescription)
        }

        try handshake(timeout: timeout)

        lock.lock()
        _open = true
        lock.unlock()

        receiveLoop()
    }

    // MARK: - 握手

    private func handshake(timeout: TimeInterval) throws {
        var keyBytes = [UInt8](repeating: 0, count: 16)
        for i in 0..<16 {
            keyBytes[i] = UInt8.random(in: 0...255)
        }
        let key = Data(keyBytes).base64EncodedString()

        let request = "GET \(path) HTTP/1.1\r\n"
            + "Host: \(host):\(port)\r\n"
            + "Upgrade: websocket\r\n"
            + "Connection: Upgrade\r\n"
            + "Sec-WebSocket-Key: \(key)\r\n"
            + "Sec-WebSocket-Version: 13\r\n\r\n"
        sendRaw(Data(request.utf8))

        let marker = Data("\r\n\r\n".utf8)
        var head = Data()
        let deadline = Date().addingTimeInterval(timeout)

        while head.range(of: marker) == nil {
            let remain = deadline.timeIntervalSinceNow
            if remain <= 0 { throw WsError.timeout }
            guard let chunk = try receiveOnce(timeout: remain) else { throw WsError.closed }
            head.append(chunk)
            if head.count > 32 * 1024 { throw WsError.badHandshake }
        }

        guard let text = String(data: head, encoding: .utf8), text.hasPrefix("HTTP/1.1 101") else {
            let firstLine = String(data: head, encoding: .utf8)?
                .components(separatedBy: "\r\n").first ?? "无响应"
            throw WsError.refused("握手被拒绝：\(firstLine)")
        }

        if let range = head.range(of: marker) {
            let extra = head.subdata(in: range.upperBound..<head.endIndex)
            if !extra.isEmpty { buffer.append(extra) }
        }
    }

    private func receiveOnce(timeout: TimeInterval) throws -> Data? {
        guard let connection = connection else { throw WsError.closed }
        let semaphore = DispatchSemaphore(value: 0)
        var received: Data?
        var failure: Error?
        var completed = false

        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { data, _, isComplete, error in
            received = data
            failure = error
            completed = isComplete
            semaphore.signal()
        }

        if semaphore.wait(timeout: .now() + timeout) == .timedOut {
            throw WsError.timeout
        }
        if let failure = failure { throw failure }
        if let data = received, !data.isEmpty { return data }
        if completed { return nil }
        return nil
    }

    // MARK: - 读

    private func receiveLoop() {
        guard let connection = connection else { return }
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] data, _, isComplete, error in
            guard let self = self else { return }

            if let data = data, !data.isEmpty {
                self.buffer.append(data)
                self.drainFrames()
            }
            if let error = error {
                self.notifyClosed("连接断开：\(error.localizedDescription)")
                self.connection?.cancel()
                return
            }
            if isComplete {
                self.notifyClosed("连接已关闭")
                self.connection?.cancel()
                return
            }
            self.receiveLoop()
        }
    }

    private func drainFrames() {
        while true {
            guard buffer.count >= 2 else { return }
            let first = buffer[buffer.startIndex]
            let second = buffer[buffer.startIndex + 1]
            let fin = (first & 0x80) != 0
            let opcode = first & 0x0F
            let masked = (second & 0x80) != 0
            var length = Int(second & 0x7F)
            var offset = 2

            if length == 126 {
                guard buffer.count >= 4 else { return }
                length = (Int(buffer[buffer.startIndex + 2]) << 8) | Int(buffer[buffer.startIndex + 3])
                offset = 4
            } else if length == 127 {
                guard buffer.count >= 10 else { return }
                var value = 0
                for i in 0..<8 {
                    value = (value << 8) | Int(buffer[buffer.startIndex + 2 + i])
                }
                length = value
                offset = 10
            }

            var mask: [UInt8]?
            if masked {
                guard buffer.count >= offset + 4 else { return }
                mask = (0..<4).map { buffer[buffer.startIndex + offset + $0] }
                offset += 4
            }

            guard buffer.count >= offset + length else { return }
            var payload = buffer.subdata(in: (buffer.startIndex + offset)..<(buffer.startIndex + offset + length))
            if let mask = mask {
                for i in 0..<payload.count {
                    payload[i] ^= mask[i & 3]
                }
            }
            buffer.removeFirst(offset + length)
            handleFrame(fin: fin, opcode: opcode, payload: payload)
        }
    }

    private func handleFrame(fin: Bool, opcode: UInt8, payload: Data) {
        switch opcode {
        case 0x8:
            sendFrame(opcode: 0x8, payload: Data([0x03, 0xE8]))
            notifyClosed("服务端关闭了连接")
            connection?.cancel()
        case 0x9:
            sendFrame(opcode: 0xA, payload: payload)
        case 0xA:
            break
        case 0x1:
            if fin {
                dispatch(payload)
            } else {
                fragment = payload
                fragmentOpcode = 0x1
            }
        case 0x0:
            fragment.append(payload)
            if fin {
                if fragmentOpcode == 0x1 { dispatch(fragment) }
                fragment = Data()
                fragmentOpcode = 0
            }
        default:
            break
        }
    }

    private func dispatch(_ data: Data) {
        guard let object = try? JSONSerialization.jsonObject(with: data, options: []),
              let dictionary = object as? [String: Any] else { return }
        onMessage?(dictionary)
    }

    // MARK: - 写

    @discardableResult
    func send(_ object: [String: Any]) -> Bool {
        guard isOpen else { return false }
        guard let data = try? JSONSerialization.data(withJSONObject: object, options: []) else { return false }
        return sendFrame(opcode: 0x1, payload: data)
    }

    @discardableResult
    private func sendFrame(opcode: UInt8, payload: Data) -> Bool {
        guard let connection = connection else { return false }

        var frame = Data()
        frame.append(0x80 | opcode)
        let count = payload.count
        if count < 126 {
            frame.append(0x80 | UInt8(count))
        } else if count < 65536 {
            frame.append(0x80 | 126)
            frame.append(UInt8((count >> 8) & 0xFF))
            frame.append(UInt8(count & 0xFF))
        } else {
            frame.append(0x80 | 127)
            for shift in stride(from: 56, through: 0, by: -8) {
                frame.append(UInt8((count >> shift) & 0xFF))
            }
        }

        var mask = [UInt8](repeating: 0, count: 4)
        for i in 0..<4 {
            mask[i] = UInt8.random(in: 0...255)
        }
        frame.append(contentsOf: mask)

        let bytes = [UInt8](payload)
        var masked = [UInt8](repeating: 0, count: count)
        for i in 0..<count {
            masked[i] = bytes[i] ^ mask[i & 3]
        }
        frame.append(contentsOf: masked)

        connection.send(content: frame, completion: .contentProcessed { _ in })
        return true
    }

    private func sendRaw(_ data: Data) {
        connection?.send(content: data, completion: .contentProcessed { _ in })
    }

    // MARK: - 关闭

    func close() {
        if isOpen {
            sendFrame(opcode: 0x8, payload: Data([0x03, 0xE8]))
        }
        lock.lock()
        _open = false
        _closed = true
        lock.unlock()
        connection?.cancel()
    }

    private func notifyClosed(_ reason: String) {
        lock.lock()
        if closedNotified {
            lock.unlock()
            return
        }
        closedNotified = true
        let wasOpen = _open
        _open = false
        _closed = true
        lock.unlock()
        if wasOpen {
            onClosed?(reason)
        }
    }
}
