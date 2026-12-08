import Darwin
import Foundation

/// NTP 式时钟对齐：维护 serverMs - localMonoMs 的偏移。
///
/// t0 = 本机发出时刻（单调钟，不受用户改时间/时区影响）
/// t1 = 服务端收到并回包的时刻（服务端 epoch ms）
/// t2 = 本机收到回包的时刻
/// rtt = t2 - t0，offset = t1 - (t0 + t2) / 2
///
/// 取窗口内 RTT 最小的样本作为主样本：RTT 越小，上下行越接近对称，误差越小。
/// 漂移用小步跟随，跳变（切网、唤醒）直接采用最新样本。
final class Clock {
    static let shared = Clock()

    private struct Sample {
        let rtt: Double
        let offset: Double
    }

    private let lock = NSLock()
    private let windowSize = 12
    private var samples: [Sample] = []

    private var _offset: Double = 0
    private var _ready = false
    private var _rtt: Double = 0
    private var _jitter: Double = 0

    private init() {}

    var offset: Double {
        lock.lock()
        defer { lock.unlock() }
        return _offset
    }

    var ready: Bool {
        lock.lock()
        defer { lock.unlock() }
        return _ready
    }

    var rtt: Double {
        lock.lock()
        defer { lock.unlock() }
        return _rtt
    }

    var jitter: Double {
        lock.lock()
        defer { lock.unlock() }
        return _jitter
    }

    /// 单调毫秒（等价于 Android 的 System.nanoTime()/1e6）。
    func localMs() -> Double {
        Double(clock_gettime_nsec_np(CLOCK_UPTIME_RAW)) / 1_000_000.0
    }

    func serverNow() -> Double {
        localMs() + offset
    }

    func serverToLocal(_ serverMs: Double) -> Double {
        serverMs - offset
    }

    func reset() {
        lock.lock()
        samples.removeAll()
        _offset = 0
        _ready = false
        _rtt = 0
        _jitter = 0
        lock.unlock()
    }

    func onPong(t0: Double, t1: Double, t2: Double) {
        let sampleRtt = max(0, t2 - t0)
        let sampleOffset = t1 - (t0 + t2) / 2.0

        lock.lock()
        samples.append(Sample(rtt: sampleRtt, offset: sampleOffset))
        if samples.count > windowSize {
            samples.removeFirst(samples.count - windowSize)
        }

        guard let best = samples.min(by: { $0.rtt < $1.rtt }) else {
            lock.unlock()
            return
        }

        let recent = samples.suffix(8)
        let mean = recent.reduce(0.0) { $0 + $1.rtt } / Double(recent.count)
        let variance = recent.reduce(0.0) { $0 + ($1.rtt - mean) * ($1.rtt - mean) } / Double(recent.count)
        _jitter = variance.squareRoot()
        _rtt = best.rtt

        if !_ready {
            _offset = best.offset
            _ready = true
        } else {
            let delta = best.offset - _offset
            _offset = abs(delta) > 40 ? best.offset : _offset + delta * 0.35
        }
        lock.unlock()
    }

    /// 给界面看的同步质量。
    func quality() -> String {
        if !ready { return "校准中" }
        if rtt > 120 { return "较差" }
        if rtt > 40 || jitter > 25 { return "一般" }
        return "良好"
    }
}
