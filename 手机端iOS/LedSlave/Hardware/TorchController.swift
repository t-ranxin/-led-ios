import AVFoundation
import Foundation
import UIKit

/// 手电筒控制。
///
/// iOS 与 Android 的差别：
///   · iOS 没有「亮度档位」协议，`setTorchModeOn(level:)` 接受 0~1 的连续值，
///     具体支不支持由硬件决定（`maxAvailableTorchLevel` 能探测）；
///   · 老机型/部分机型只认「开/关」，这里先按支持亮度上报，真调用失败会自动降级，
///     下一次 status 就把 brightness=false 报给服务端，主控面板会显示「仅开关」；
///   · iOS 没有 CameraManager 那种单选，直接拿 AVCaptureDevice 操作即可。
final class TorchController {

    struct Capability {
        let supported: Bool
        let brightness: Bool
        let maxLevel: Int
        let reason: String
    }

    private let lock = NSLock()
    private(set) var device: AVCaptureDevice?
    private(set) var brightnessSupported = false
    private(set) var maxLevel = 0
    private(set) var lastError: String?
    private(set) var isOn = false

    /// 上报给服务端的档位数：0~100% 折成 10 档，和 Android 报 maxLevel 的含义一致。
    private let reportedLevels = 10

    func probe() -> Capability {
        let found = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back)
            ?? AVCaptureDevice.default(for: .video)
        guard let found = found else {
            device = nil
            return Capability(supported: false, brightness: false, maxLevel: 0,
                              reason: "本机没有可用摄像头/闪光灯")
        }
        device = found

        guard found.hasTorch else {
            return Capability(supported: false, brightness: false, maxLevel: 0,
                              reason: "本机没有闪光灯")
        }

        // 注意：maxAvailableTorchLevel 是 AVCaptureDevice 的类属性（不是实例属性），
        // 写成 found.maxAvailableTorchLevel 会编译报错：
        // "static member 'maxAvailableTorchLevel' cannot be used on instance of type 'AVCaptureDevice'"
        let available = AVCaptureDevice.maxAvailableTorchLevel
        brightnessSupported = available > 0
        maxLevel = brightnessSupported ? reportedLevels : 0
        return Capability(supported: true,
                          brightness: brightnessSupported,
                          maxLevel: maxLevel,
                          reason: brightnessSupported ? "支持亮度调节（最多 \(reportedLevels) 档）" : "仅支持开关")
    }

    /// level: 0-100 的百分比；0 视为关灯。
    func turnOn(level: Int) {
        lock.lock()
        defer { lock.unlock() }

        guard let device = device else { return }
        let percent = max(1, min(100, level))

        do {
            try device.lockForConfiguration()
        } catch {
            lastError = error.localizedDescription
            isOn = false
            return
        }

        if brightnessSupported {
            let value = Float(percent) / 100.0
            do {
                try device.setTorchModeOn(level: max(0.01, min(1.0, value)))
            } catch {
                // 这台机器不认连续亮度：退回纯开关，并让服务端下次收到 brightness=false
                device.torchMode = .on
                brightnessSupported = false
                maxLevel = 0
                lastError = error.localizedDescription
            }
        } else {
            device.torchMode = .on
        }

        device.unlockForConfiguration()
        isOn = true
    }

    func turnOff() {
        lock.lock()
        defer { lock.unlock() }

        guard let device = device else {
            isOn = false
            return
        }
        do {
            try device.lockForConfiguration()
            device.torchMode = .off
            device.unlockForConfiguration()
            isOn = false
        } catch {
            lastError = error.localizedDescription
        }
    }

    /// 上报给服务端的机型串，例如 "iPhone iPhone15,2"。
    func modelName() -> String {
        var info = utsname()
        uname(&info)
        let mirror = Mirror(reflecting: info.machine)
        var bytes: [UInt8] = []
        for case let (_, value) in mirror.children {
            if let byte = value as? Int8, byte != 0 {
                bytes.append(UInt8(bitPattern: byte))
            }
        }
        let machine = String(bytes: bytes, encoding: .utf8) ?? ""
        let model = UIDevice.current.model
        return machine.isEmpty ? model : "\(model) \(machine)"
    }
}
