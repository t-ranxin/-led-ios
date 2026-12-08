import Foundation

/// 本地闪光排程器（Android 版 FlashScheduler 的直译）。
///
/// 服务端只下发「服务端时间轴上的绝对时刻」，这里做三件事：
///   1. 把服务端时刻换算成本机单调钟，网络抖动不影响执行时刻；
///   2. 先粗睡、最后约 2ms 自旋，把点亮误差压到毫秒级；
///   3. 提前一个「灯光响应补偿」调用手电筒，抵消从下发指令到真正亮起的延迟。
final class FlashScheduler {

    struct Incoming {
        let id: String
        let atServer: Double
        let durMs: Int
        let level: Int
    }

    struct Stats {
        var fired = 0
        var muted = 0
        var dropped = 0
        var pending = 0
        var lastErrorMs = 0
        var avgErrorMs = 0
        var compensationMs = 0
    }

    private struct Event {
        let seq: Int
        let id: String
        let atServer: Double
        let durMs: Int
        let level: Int
        let muted: Bool
        let isOff: Bool
    }

    private let torch: TorchController
    private let condition = NSCondition()
    private var queue: [Event] = []
    private var nextSeq = 1

    private var seen = Set<String>()
    private var seenOrder: [String] = []

    private var compensation = 18.0
    private var running = true
    private var activeOn = 0
    private var lit = false
    private var muteAll = false

    private var firedCount = 0
    private var mutedCount = 0
    private var droppedCount = 0
    private var avgError = 0.0

    private(set) var stats = Stats()
    var onStats: ((Stats) -> Void)?

    private var worker: Thread?

    /// 当前是否点着（供界面/诊断用）。
    var isLit: Bool {
        condition.lock()
        defer { condition.unlock() }
        return lit
    }

    init(torch: TorchController) {
        self.torch = torch
    }

    func start() {
        guard worker == nil else { return }
        let thread = Thread { [weak self] in
            self?.loop()
        }
        thread.name = "flash-scheduler"
        thread.qualityOfService = .userInteractive
        thread.stackSize = 512 * 1024
        worker = thread
        thread.start()
    }

    // MARK: - 对外的入口（任意线程）

    /// 合并一批计划；同 id 只执行一次，重复下发天然幂等。
    func submit(_ events: [Incoming], muted: Bool) {
        condition.lock()
        let now = Clock.shared.serverNow()
        for event in events {
            if seen.contains(event.id) { continue }
            if event.atServer < now - 60 {
                // 到场就已过期：绝不补闪
                droppedCount += 1
                continue
            }
            seen.insert(event.id)
            seenOrder.append(event.id)
            appendLocked(Event(seq: nextSeq,
                               id: event.id,
                               atServer: event.atServer,
                               durMs: min(max(event.durMs, 8), 2000),
                               level: event.level,
                               muted: muted,
                               isOff: false))
            nextSeq += 1
        }
        trimSeenLocked()
        condition.broadcast()
        condition.unlock()
        publish()
    }

    /// 单次测试闪：不看是否在跑，直接排一个。
    func submitOnce(id: String, atServer: Double, durMs: Int, level: Int) {
        condition.lock()
        seen.insert(id)
        seenOrder.append(id)
        appendLocked(Event(seq: nextSeq,
                           id: id,
                           atServer: atServer,
                           durMs: min(max(durMs, 8), 2000),
                           level: level,
                           muted: false,
                           isOff: false))
        nextSeq += 1
        trimSeenLocked()
        condition.broadcast()
        condition.unlock()
        publish()
    }

    /// 新会话生效：清掉 cutover 之后尚未执行的旧计划，之前的照旧跑完。
    func dropAfter(cutoverServer: Double) {
        condition.lock()
        queue.removeAll { $0.atServer >= cutoverServer }
        condition.broadcast()
        condition.unlock()
        publish()
    }

    func clear() {
        condition.lock()
        queue.removeAll()
        condition.broadcast()
        condition.unlock()
        activeOn = 0
        lit = false
        torch.turnOff()
        publish()
    }

    func resetStats() {
        firedCount = 0
        mutedCount = 0
        droppedCount = 0
        avgError = 0
        publish()
    }

    /// 预演开关：在「开火时刻」判断，所以打开预演能立刻熄灯，不用等队列里的旧事件跑完。
    func setMute(_ on: Bool) {
        condition.lock()
        muteAll = on
        condition.unlock()
        if on {
            activeOn = 0
            lit = false
            torch.turnOff()
        }
        publish()
    }

    /// 服务停止时熄灭并退出排程线程。
    func shutdown() {
        running = false
        condition.lock()
        queue.removeAll()
        condition.broadcast()
        condition.unlock()
        torch.turnOff()
        publish()
    }

    // MARK: - 排程线程

    private func loop() {
        while running {
            condition.lock()
            guard let head = queue.min(by: { isEarlier($0, $1) }) else {
                condition.wait(until: Date(timeIntervalSinceNow: 0.02))
                condition.unlock()
                continue
            }
            condition.unlock()

            let target = Clock.shared.serverToLocal(head.atServer) - (head.isOff ? 0 : compensation)
            let delay = target - Clock.shared.localMs()

            if delay > 2.5 {
                Thread.sleep(forTimeInterval: min(delay - 2.0, 40.0) / 1000.0)
                continue
            }
            if delay < -250 {
                _ = take(seq: head.seq)
                droppedCount += 1
                publish()
                continue
            }

            // 最后几毫秒自旋；iOS 上单个 iPhone 每秒最多几次，功耗可以忽略。
            while Clock.shared.localMs() < target {
                // busy spin
            }

            guard let picked = take(seq: head.seq) else { continue }
            fire(picked, target: target)
            publish()
        }
    }

    private func isEarlier(_ lhs: Event, _ rhs: Event) -> Bool {
        if lhs.atServer != rhs.atServer { return lhs.atServer < rhs.atServer }
        if lhs.isOff != rhs.isOff { return !lhs.isOff }
        return lhs.seq < rhs.seq
    }

    private func appendLocked(_ event: Event) {
        queue.append(event)
    }

    private func take(seq: Int) -> Event? {
        condition.lock()
        defer { condition.unlock() }
        guard let index = queue.firstIndex(where: { $0.seq == seq }) else { return nil }
        return queue.remove(at: index)
    }

    private func trimSeenLocked() {
        guard seen.count > 3000 else { return }
        let drop = seen.count - 2000
        for id in seenOrder.prefix(drop) {
            seen.remove(id)
        }
        seenOrder.removeFirst(min(drop, seenOrder.count))
    }

    private func fire(_ event: Event, target: Double) {
        if event.isOff {
            activeOn = max(0, activeOn - 1)
            if activeOn == 0 && lit {
                lit = false
                torch.turnOff()
            }
            return
        }
        if event.muted || muteAll {
            mutedCount += 1
            return
        }

        // 量的是「实际执行时刻」与「预定点亮时刻（已扣掉补偿）」之差，也就是排程抖动。
        let error = Clock.shared.localMs() - target
        avgError = firedCount == 0 ? error : avgError * 0.8 + error * 0.2
        firedCount += 1

        activeOn += 1
        lit = true
        let begin = Clock.shared.localMs()
        torch.turnOn(level: event.level)
        let cost = Clock.shared.localMs() - begin
        if cost >= 0.2 && cost <= 80.0 {
            // 保持一个下限：iOS 的 setTorchModeOn 返回时只是把命令交给了驱动，
            // 真正的 LED 起亮还有几毫秒硬件延迟，compensation 不该收敛到 API 耗时本身。
            compensation = max(10.0, compensation * 0.75 + cost * 0.25)
        }

        condition.lock()
        queue.append(Event(seq: nextSeq,
                           id: event.id + ":off",
                           atServer: event.atServer + Double(event.durMs),
                           durMs: 0,
                           level: 0,
                           muted: false,
                           isOff: true))
        nextSeq += 1
        condition.broadcast()
        condition.unlock()
    }

    private func publish() {
        condition.lock()
        let pending = queue.count
        condition.unlock()

        stats = Stats(fired: firedCount,
                      muted: mutedCount,
                      dropped: droppedCount,
                      pending: pending,
                      lastErrorMs: Int(avgError),
                      avgErrorMs: Int(avgError),
                      compensationMs: Int(compensation))
        onStats?(stats)
    }
}
