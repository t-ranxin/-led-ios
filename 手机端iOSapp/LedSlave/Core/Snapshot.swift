import Foundation

/// 界面与引擎之间唯一的一份状态。
/// 和 Android 版一样：只放连接、时钟、硬件能力、执行统计和日志，
/// 不保存任何效果参数——那些都在服务端。
struct Snapshot {
    var serviceRunning = false
    var connected = false
    var address = ""
    var deviceId = ""
    var deviceName = ""

    var clockReady = false
    var rtt: Double = 0
    var clockQuality = "未校准"

    var torchSupported = true
    var brightness = false
    var maxLevel = 0
    var torchNote = ""

    var running = false
    var effectName = ""
    var bpm: Double = 0
    var preview = false

    var pending = 0
    var fired = 0
    var muted = 0
    var dropped = 0
    var avgErrMs = 0
    var compMs = 0

    var foreground = true
    var keepAwake = false
    var logs: [String] = []
}

/// 线程安全的状态总线：后台线程写，主线程读。
final class StateBus {
    static let shared = StateBus()

    private let lock = NSLock()
    private var _snapshot = Snapshot()
    private let formatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        f.locale = Locale(identifier: "zh_CN")
        return f
    }()

    /// 设置一次即可，回调可能在任意线程，接收方自己切主线程。
    var onPublish: ((Snapshot) -> Void)?

    private init() {}

    var snapshot: Snapshot {
        lock.lock()
        defer { lock.unlock() }
        return _snapshot
    }

    func update(_ block: (inout Snapshot) -> Void) {
        lock.lock()
        block(&_snapshot)
        let next = _snapshot
        lock.unlock()
        onPublish?(next)
    }

    func log(_ message: String) {
        lock.lock()
        let line = formatter.string(from: Date()) + "  " + message
        _snapshot.logs = Array(([line] + _snapshot.logs).prefix(60))
        let next = _snapshot
        lock.unlock()
        onPublish?(next)
    }
}
