import Foundation
import UIKit

/// 从机引擎：维持 WebSocket、校时、按服务端时间表驱动闪光。
///
/// 它不产生任何节拍/效果决策：服务端说「第几拍、偏移多少毫秒」，这里只负责
/// 把这些时刻忠实落到本机单调钟上。
///
/// iOS 与 Android 最大的不同：**没有可以长期常驻的后台服务**。
/// App 退到后台几秒后就会被系统挂起（定时器停、socket 断），所以现场必须：
/// 保持 App 在前台 + 关闭自动锁屏（或打开 App 里的「保持屏幕常亮」）+ 插电。
final class SlaveEngine {
    static let shared = SlaveEngine()

    let torch: TorchController

    /// 排程线程 + 状态发布。
    let scheduler: FlashScheduler

    private let queue = DispatchQueue(label: "ledsync.engine")
    private var heartbeat: DispatchSourceTimer?
    private var client: WebSocketClient?

    private var active = false
    private var generation = 0

    private var host = ""
    private var port = 8765
    private var deviceId = ""
    private var deviceName = ""

    private var currentSession = ""
    private var performanceRunning = false
    private var previewMode = false
    private var lastRecv = Date()
    private var tick = 0
    private var pingSeq = 0

    private let version = "1.0.0"

    private init() {
        // 两段式初始化：所有存储属性就绪之前不能通过 self 读属性，
        // 这里先用局部变量造好 torch，再赋给属性。
        let torchController = TorchController()
        torch = torchController
        scheduler = FlashScheduler(torch: torchController)

        let capability = torch.probe()
        StateBus.shared.update { snapshot in
            snapshot.torchSupported = capability.supported
            snapshot.brightness = capability.brightness
            snapshot.maxLevel = capability.maxLevel
            snapshot.torchNote = capability.reason
        }
        StateBus.shared.log("闪光灯探测：\(capability.reason)")

        scheduler.onStats = { stats in
            StateBus.shared.update { snapshot in
                snapshot.pending = stats.pending
                snapshot.fired = stats.fired
                snapshot.muted = stats.muted
                snapshot.dropped = stats.dropped
                snapshot.avgErrMs = stats.avgErrorMs
                snapshot.compMs = stats.compensationMs
            }
        }
        scheduler.start()
    }

    var isRunning: Bool { active }
    var isTorchOn: Bool { torch.isOn }

    // MARK: - 启停

    func start(host: String, port: Int, deviceId: String, deviceName: String) {
        let trimmedHost = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedHost.isEmpty else { return }

        queue.async { [weak self] in
            guard let self = self else { return }
            self.stopInternal(log: false)
            self.generation += 1
            let generation = self.generation

            self.host = trimmedHost
            self.port = port
            self.deviceId = String(deviceId.prefix(16))
            self.deviceName = String(deviceName.prefix(24))
            self.active = true
            self.tick = 0
            self.lastRecv = Date()

            StateBus.shared.update { snapshot in
                snapshot.serviceRunning = true
                snapshot.deviceId = self.deviceId
                snapshot.deviceName = self.deviceName
                snapshot.address = "\(self.host):\(self.port)"
            }
            StateBus.shared.log("启动 → \(trimmedHost):\(port)  设备 \(self.deviceId)")

            self.startHeartbeat()
            self.applyIdleTimer()

            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                self?.connectLoop(generation: generation)
            }
        }
    }

    func stop() {
        queue.async { [weak self] in
            self?.stopInternal(log: true)
        }
    }

    private func stopInternal(log: Bool) {
        active = false
        generation += 1
        heartbeat?.cancel()
        heartbeat = nil
        client?.close()
        client = nil
        scheduler.clear()
        Clock.shared.reset()
        performanceRunning = false
        previewMode = false
        currentSession = ""
        StateBus.shared.update { snapshot in
            snapshot.serviceRunning = false
            snapshot.connected = false
            snapshot.running = false
            snapshot.pending = 0
            snapshot.clockReady = false
        }
        if log {
            StateBus.shared.log("已停止")
        }
        applyIdleTimer()
    }

    // MARK: - 连接与重连

    private func connectLoop(generation: Int) {
        var backoff: TimeInterval = 0.4

        while active && generation == self.generation {
            guard let endpointPort = UInt16(exactly: port) else { return }

            let client = WebSocketClient(host: host, port: endpointPort)
            client.onMessage = { [weak self] message in
                self?.handle(message)
            }
            client.onClosed = { [weak self] reason in
                self?.handleClosed(reason)
            }
            self.client = client

            do {
                try client.connect(timeout: 4)
                backoff = 0.4
                sendHello(client)
                // 首连立刻打一组 ping，尽快拿到低 RTT 样本
                for _ in 0..<5 {
                    sendPing(client)
                }
                StateBus.shared.update { $0.connected = true }
                StateBus.shared.log("已连接 \(host):\(port)")

                while active && generation == self.generation && client.isOpen {
                    Thread.sleep(forTimeInterval: 0.1)
                }
            } catch {
                StateBus.shared.update { snapshot in
                    snapshot.connected = false
                    snapshot.running = false
                }
                StateBus.shared.log("连接失败：\(error.localizedDescription)")

                if let wsError = error as? WsError {
                    switch wsError {
                    case .refused, .timeout:
                        StateBus.shared.log("若首次连接就失败，请到 设置 → 隐私与安全性 → 本地网络 里允许「闪灯从机」")
                    default:
                        break
                    }
                }
            }

            client.close()
            self.client = nil
            currentSession = ""
            scheduler.clear()
            Clock.shared.reset()
            performanceRunning = false

            guard active && generation == self.generation else { break }
            Thread.sleep(forTimeInterval: backoff)
            backoff = min(backoff * 2, 4.0)
        }
    }

    private func handleClosed(_ reason: String) {
        StateBus.shared.update { snapshot in
            snapshot.connected = false
        }
        StateBus.shared.log("连接断开：\(reason)")
    }

    // MARK: - 心跳

    private func startHeartbeat() {
        heartbeat?.cancel()
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + 0.5, repeating: 0.5)
        timer.setEventHandler { [weak self] in
            self?.heartbeatTick()
        }
        heartbeat = timer
        timer.resume()
    }

    private func heartbeatTick() {
        guard active, let client = client, client.isOpen else { return }

        tick += 1
        sendPing(client)
        if tick % 2 == 0 {
            sendStatus(client)
        }
        // 5 秒收不到任何回包（含 pong）就认为连接已废，主动断开重连。
        if Date().timeIntervalSince(lastRecv) > 5 {
            StateBus.shared.log("心跳超时，主动重连")
            client.close()
        }
    }

    // MARK: - 上行消息

    private func sendHello(_ client: WebSocketClient) {
        let torchInfo: [String: Any] = [
            "available": torch.device != nil,
            "brightness": torch.brightnessSupported,
            "maxLevel": torch.maxLevel
        ]
        let message: [String: Any] = [
            "type": "hello",
            "role": "slave",
            "deviceId": deviceId,
            "name": deviceName,
            "model": torch.modelName(),
            "version": version,
            "torch": torchInfo
        ]
        client.send(message)
        StateBus.shared.log("已向服务端注册为从机")
    }

    private func sendPing(_ client: WebSocketClient) {
        pingSeq += 1
        client.send([
            "type": "ping",
            "id": "p\(pingSeq)",
            "t0": Clock.shared.localMs()
        ])
    }

    private func sendStatus(_ client: WebSocketClient) {
        let stats = scheduler.stats
        let torchInfo: [String: Any] = [
            "brightness": torch.brightnessSupported,
            "maxLevel": torch.maxLevel
        ]
        let message: [String: Any] = [
            "type": "status",
            "fired": stats.fired,
            "pending": stats.pending,
            "avgErrorMs": stats.avgErrorMs,
            "lastErrorMs": stats.lastErrorMs,
            "dropped": stats.dropped,
            "torchOk": torch.device != nil,
            "running": performanceRunning,
            "rtt": Clock.shared.rtt,
            "clockReady": Clock.shared.ready,
            "version": version,
            "battery": batteryPercent(),
            "torch": torchInfo
        ]
        client.send(message)
    }

    private func batteryPercent() -> Int {
        UIDevice.current.isBatteryMonitoringEnabled = true
        let level = UIDevice.current.batteryLevel
        return level < 0 ? -1 : Int((level * 100).rounded())
    }

    // MARK: - 下行消息

    private func handle(_ message: [String: Any]) {
        lastRecv = Date()
        guard let type = message["type"] as? String else { return }

        switch type {
        case "pong":
            handlePong(message)
        case "welcome":
            if let config = message["config"] as? [String: Any] {
                applyConfig(config, transport: nil)
            }
            if let transport = message["transport"] as? [String: Any] {
                applyTransport(transport)
            }
            let serverVersion = (message["version"] as? String) ?? "?"
            StateBus.shared.log("服务端已确认接入（\(serverVersion)）")
        case "plan":
            handlePlan(message)
        case "stop":
            scheduler.clear()
            performanceRunning = false
            StateBus.shared.update { snapshot in
                snapshot.running = false
                snapshot.pending = 0
            }
            StateBus.shared.log("收到停止指令，全部熄灭")
        case "test":
            let identifier = (message["id"] as? String) ?? "t\(Int(Date().timeIntervalSince1970 * 1000))"
            let at = (message["at"] as? NSNumber)?.doubleValue ?? (Clock.shared.serverNow() + 60)
            let duration = (message["dur"] as? NSNumber)?.intValue ?? 120
            let level = (message["level"] as? NSNumber)?.intValue ?? 100
            scheduler.submitOnce(id: identifier, atServer: at, durMs: duration, level: level)
            StateBus.shared.log("收到定位测试：\(level)% / \(duration)ms")
        case "transport":
            applyTransport(message)
            if let config = message["config"] as? [String: Any] {
                applyConfig(config, transport: nil)
            }
            StateBus.shared.update { $0.running = self.performanceRunning }
        case "state":
            if let state = message["state"] as? [String: Any] {
                if let transport = state["transport"] as? [String: Any] {
                    applyTransport(transport)
                    StateBus.shared.update { $0.running = self.performanceRunning }
                }
                if let config = state["config"] as? [String: Any] {
                    applyConfig(config, transport: nil)
                }
            }
        case "kicked":
            let reason = (message["reason"] as? String) ?? "编号冲突"
            StateBus.shared.log("被服务端踢下线：\(reason)")
            client?.close()
        case "error":
            StateBus.shared.log("服务端报错：\((message["error"] as? String) ?? "")")
        default:
            break
        }
    }

    private func handlePong(_ message: [String: Any]) {
        let t0 = (message["t0"] as? NSNumber)?.doubleValue ?? -1
        let t1 = (message["t1"] as? NSNumber)?.doubleValue ?? 0
        let t2 = Clock.shared.localMs()
        guard t0 > 0, t1 > 0, t2 - t0 < 8000 else { return }

        Clock.shared.onPong(t0: t0, t1: t1, t2: t2)
        StateBus.shared.update { snapshot in
            snapshot.clockReady = Clock.shared.ready
            snapshot.rtt = Clock.shared.rtt
            snapshot.clockQuality = Clock.shared.quality()
        }
    }

    private func handlePlan(_ message: [String: Any]) {
        let session = (message["session"] as? String) ?? ""
        let cutover = (message["cutover"] as? NSNumber)?.doubleValue ?? 0
        let mute = (message["mute"] as? Bool) ?? false

        if !session.isEmpty && session != currentSession {
            let first = currentSession.isEmpty
            currentSession = session
            scheduler.dropAfter(cutoverServer: cutover)
            StateBus.shared.log(first ? "已接收节拍计划" : "切换到新节拍会话 \(session)")
        }
        previewMode = mute
        scheduler.setMute(mute)

        guard let rawEvents = message["events"] as? [Any], !rawEvents.isEmpty else { return }

        var incoming: [FlashScheduler.Incoming] = []
        incoming.reserveCapacity(rawEvents.count)
        for item in rawEvents {
            guard let fields = item as? [Any], fields.count >= 2 else { continue }
            let identifier: String
            if let text = fields[0] as? String {
                identifier = text
            } else if let number = fields[0] as? NSNumber {
                identifier = number.stringValue
            } else {
                continue
            }
            guard let atServer = (fields[1] as? NSNumber)?.doubleValue else { continue }
            let duration = fields.count > 2 ? ((fields[2] as? NSNumber)?.intValue ?? 8) : 8
            let level = fields.count > 3 ? ((fields[3] as? NSNumber)?.intValue ?? 100) : 100
            incoming.append(FlashScheduler.Incoming(id: identifier,
                                                    atServer: atServer,
                                                    durMs: duration,
                                                    level: level))
        }
        if !incoming.isEmpty {
            scheduler.submit(incoming, muted: mute)
        }
    }

    private func applyTransport(_ transport: [String: Any]) {
        if let running = transport["running"] as? Bool {
            performanceRunning = running
        }
    }

    private func applyConfig(_ config: [String: Any], transport: [String: Any]?) {
        if let transport = transport, let running = transport["running"] as? Bool {
            performanceRunning = running
        }

        var bpm = 0.0
        var effectName = ""
        var preview = previewMode

        if let tempo = config["tempo"] as? [String: Any],
           let value = (tempo["bpm"] as? NSNumber)?.doubleValue {
            bpm = value
        }
        if let effect = config["effect"] as? [String: Any] {
            if let name = effect["name"] as? String, !name.isEmpty {
                effectName = name
            } else if let type = effect["type"] as? String {
                effectName = type
            }
        }
        if let flash = config["flash"] as? [String: Any],
           let value = flash["preview"] as? Bool {
            preview = value
        }

        previewMode = preview
        scheduler.setMute(preview)

        StateBus.shared.update { snapshot in
            if bpm > 0 { snapshot.bpm = bpm }
            if !effectName.isEmpty { snapshot.effectName = effectName }
            snapshot.preview = preview
            snapshot.running = self.performanceRunning
        }
    }

    // MARK: - 前后台

    func appDidEnterBackground() {
        StateBus.shared.update { $0.foreground = false }
        torch.turnOff()
        scheduler.clear()
        StateBus.shared.log("进入后台：iOS 会挂起 App，闪光和连接都会停，回到前台自动重连")
    }

    func appDidEnterForeground() {
        StateBus.shared.update { $0.foreground = true }
        // 让心跳立刻判断连接是不是已经僵死，尽快重连。
        lastRecv = Date().addingTimeInterval(-10)
    }

    private func applyIdleTimer() {
        let running = active
        DispatchQueue.main.async {
            UIApplication.shared.isIdleTimerDisabled = running || Prefs.keepAwake
        }
    }

    func refreshIdleTimer() {
        applyIdleTimer()
    }
}
