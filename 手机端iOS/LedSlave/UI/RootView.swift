import SwiftUI
import UIKit

/// 从机界面：填地址 → 连接 → 看状态。
/// 和 Android 版一样故意做得很薄，没有任何效果/节拍设置项——那都属于主控。
struct RootView: View {
    @ObservedObject var model: AppModel
    @Environment(\.scenePhase) private var scenePhase

    @State private var host: String = Prefs.host
    @State private var portText: String = Prefs.portText
    @State private var deviceId: String = Prefs.deviceId
    @State private var deviceName: String = Prefs.deviceName
    @State private var keepAwake: Bool = Prefs.keepAwake

    @State private var showScanner = false
    @State private var discovering = false
    @State private var alertText: String?

    private var state: Snapshot { model.state }
    private var engine: SlaveEngine { model.engine }

    var body: some View {
        ZStack {
            Theme.bg.ignoresSafeArea()
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    header
                    if !state.foreground {
                        backgroundWarning
                    }
                    connectCard
                    statusCard
                    adaptCard
                    logCard
                }
                .padding(.horizontal, 16)
                .padding(.top, 20)
                .padding(.bottom, 28)
            }
            .modifier(KeyboardDismissModifier())
        }
        .onChange(of: scenePhase) { phase in
            switch phase {
            case .active:
                engine.appDidEnterForeground()
            case .background:
                engine.appDidEnterBackground()
            default:
                break
            }
        }
        .onChange(of: keepAwake) { value in
            Prefs.keepAwake = value
            UIApplication.shared.isIdleTimerDisabled = value || engine.isRunning
        }
        .sheet(isPresented: $showScanner) {
            QRScannerView { code in
                showScanner = false
                handleScanned(code)
            }
            .ignoresSafeArea()
        }
        .alert(isPresented: alertBinding) {
            Alert(title: Text("提示"),
                  message: Text(alertText ?? ""),
                  dismissButton: .default(Text("好")))
        }
    }

    // MARK: - 分块

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("闪灯从机")
                .font(.system(size: 24, weight: .bold))
                .foregroundColor(Theme.accent)
            Text("只执行服务端下发的时序 · 不含任何效果算法")
                .font(.system(size: 12))
                .foregroundColor(Theme.sub)
        }
        .padding(.bottom, 4)
    }

    private var backgroundWarning: some View {
        Text("App 现在在后台：iOS 已挂起定时器，闪光不会执行。回到前台会自动重连。")
            .font(.system(size: 12, weight: .medium))
            .foregroundColor(Color(hex: 0x062018))
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 12).fill(Theme.warn))
    }

    private var connectCard: some View {
        Card(title: "连接主控") {
            HStack(spacing: 8) {
                field("服务端 IP（如 192.168.1.13）", text: $host)
                    .layoutPriority(2)
                field("端口", text: $portText, keyboard: .numberPad)
                    .frame(width: 86)
            }
            HStack(spacing: 8) {
                field("设备编号（如 A01）", text: $deviceId)
                field("备注名（可空）", text: $deviceName)
            }
            HStack(spacing: 8) {
                primaryButton("连接并运行", action: { connect() })
                secondaryButton("断开", action: { engine.stop() })
                    .disabled(!state.serviceRunning)
                    .opacity(state.serviceRunning ? 1 : 0.45)
            }
            HStack(spacing: 8) {
                secondaryButton("扫码填入", action: { startScan() })
                secondaryButton(discovering ? "正在找…" : "自动发现", action: { discover() })
                    .disabled(discovering)
                    .opacity(discovering ? 0.6 : 1)
            }
            Text("提示：编号必须与主控矩阵里的编号一致；同一编号重复接入会把旧连接踢掉。")
                .font(.system(size: 11))
                .foregroundColor(Theme.sub)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var statusCard: some View {
        Card(title: "运行状态") {
            StatusRow(label: "主控连接", value: connectionText, color: state.connected ? Theme.accent : Theme.warn)
            StatusRow(label: "时钟校准", value: clockText)
            StatusRow(label: "闪光灯", value: torchText, color: state.torchSupported ? Theme.text : Theme.warn)
            StatusRow(label: "当前节目", value: showText)
            StatusRow(label: "已闪 / 预演跳过", value: "\(state.fired) / \(state.muted)")
            StatusRow(label: "待执行 / 丢弃", value: "\(state.pending) / \(state.dropped)")
            StatusRow(label: "平均误差 / 补偿", value: "\(state.avgErrMs)ms / \(state.compMs)ms")
        }
    }

    private var adaptCard: some View {
        Card(title: "iOS 现场适配") {
            Text("iOS 没有可常驻的后台服务：退到后台几秒，系统就会挂起定时器和网络。现场请让本页面一直停在前台，并插上电源。")
                .font(.system(size: 12))
                .foregroundColor(Theme.sub)
                .fixedSize(horizontal: false, vertical: true)

            Toggle(isOn: $keepAwake) {
                Text("保持屏幕常亮")
                    .font(.system(size: 13))
                    .foregroundColor(Theme.text)
            }
            .toggleStyle(SwitchToggleStyle(tint: Theme.accent))

            HStack(spacing: 8) {
                secondaryButton("系统设置", action: { openSettings() })
                secondaryButton("引导式访问", action: { showGuidedAccessHelp() })
            }

            Text("建议：关闭低电量模式；把屏幕亮度调到最低（手电筒是独立 LED，不受屏幕亮度影响）；用「引导式访问」锁住 App，避免彩排时误触。")
                .font(.system(size: 11))
                .foregroundColor(Theme.sub)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var logCard: some View {
        Card(title: "日志") {
            VStack(alignment: .leading, spacing: 4) {
                if state.logs.isEmpty {
                    Text("等待启动…")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundColor(Theme.logText)
                } else {
                    ForEach(Array(0..<min(state.logs.count, 14)), id: \.self) { index in
                        Text(state.logs[index])
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(Theme.logText)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    // MARK: - 文案

    private var connectionText: String {
        if state.connected { return "已连接 · \(state.address)" }
        if state.serviceRunning { return "重连中 · \(state.address)" }
        return "未连接"
    }

    private var clockText: String {
        if state.clockReady {
            return "\(state.clockQuality) · RTT \(Int(state.rtt))ms"
        }
        return "校准中…"
    }

    private var torchText: String {
        if !state.torchSupported { return "不可用" }
        if state.brightness { return "支持亮度 · \(state.maxLevel) 档" }
        return "仅开关（已降级）"
    }

    private var showText: String {
        if state.preview { return "预演模式（不亮灯）" }
        if state.effectName.isEmpty { return "待命" }
        if state.bpm > 0 { return "\(state.effectName) · \(Int(state.bpm)) BPM" }
        return state.effectName
    }

    // MARK: - 动作

    private func connect() {
        let hostValue = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !hostValue.isEmpty else {
            alertText = "请填写服务端 IP"
            return
        }
        let portValue = Int(portText.trimmingCharacters(in: .whitespacesAndNewlines)) ?? 8765
        var idValue = deviceId.trimmingCharacters(in: .whitespacesAndNewlines)
        if idValue.isEmpty {
            idValue = Prefs.defaultDeviceId()
            deviceId = idValue
        }
        var nameValue = deviceName.trimmingCharacters(in: .whitespacesAndNewlines)
        if nameValue.isEmpty {
            nameValue = idValue
            deviceName = nameValue
        }

        Prefs.host = hostValue
        Prefs.portText = "\(portValue)"
        Prefs.deviceId = idValue
        Prefs.deviceName = nameValue

        engine.start(host: hostValue, port: portValue, deviceId: idValue, deviceName: nameValue)
    }

    private func startScan() {
        if state.running {
            alertText = "正在跑节拍，手电筒占着相机，扫码会打不开。先点「断开」，扫完再连。"
            return
        }
        showScanner = true
    }

    private func discover() {
        guard !discovering else { return }
        discovering = true
        DispatchQueue.global(qos: .userInitiated).async {
            let found = Discovery.find(timeoutMs: 2000)
            DispatchQueue.main.async {
                discovering = false
                guard let found = found else {
                    alertText = "没找到。确认电脑上服务端已启动、iPhone 和电脑在同一 Wi-Fi，并且已在 设置 → 隐私与安全性 → 本地网络 里允许本 App。"
                    return
                }
                host = found.host
                portText = "\(found.port)"
                Prefs.host = found.host
                Prefs.portText = "\(found.port)"
                alertText = "自动发现：\(found.host):\(found.port)，点「连接并运行」"
            }
        }
    }

    private func handleScanned(_ code: String) {
        guard let parsed = AddressParser.parse(code) else {
            alertText = "这个二维码里没有可用的地址：\(code)"
            return
        }
        host = parsed.host
        portText = "\(parsed.port)"
        Prefs.host = parsed.host
        Prefs.portText = "\(parsed.port)"
        alertText = "扫码填入 \(parsed.host):\(parsed.port)，点「连接并运行」"
    }

    private func openSettings() {
        if let url = URL(string: UIApplication.openSettingsURLString) {
            UIApplication.shared.open(url)
        }
    }

    private func showGuidedAccessHelp() {
        alertText = "设置 → 辅助功能 → 引导式访问：打开开关并设密码。演出时打开本 App 后连按三下侧边键即可进入，连按三下再输入密码退出。"
    }

    private var alertBinding: Binding<Bool> {
        Binding(get: { alertText != nil }, set: { if !$0 { alertText = nil } })
    }

    // MARK: - 小控件

    private func field(_ placeholder: String,
                       text: Binding<String>,
                       keyboard: UIKeyboardType = .default) -> some View {
        TextField("", text: text, prompt: Text(placeholder).foregroundColor(Color(hex: 0x5A6B78)))
            .keyboardType(keyboard)
            .autocorrectionDisabled(true)
            .textInputAutocapitalization(.never)
            .font(.system(size: 15))
            .foregroundColor(Theme.text)
            .padding(.horizontal, 10)
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 10).fill(Theme.field))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Theme.stroke, lineWidth: 1))
    }

    private func primaryButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 15, weight: .semibold))
                .foregroundColor(Color(hex: 0x062018))
                .frame(maxWidth: .infinity, minHeight: 46)
                .background(RoundedRectangle(cornerRadius: 12).fill(Theme.accent))
        }
        .buttonStyle(PlainButtonStyle())
    }

    private func secondaryButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 15, weight: .medium))
                .foregroundColor(Theme.text)
                .frame(maxWidth: .infinity, minHeight: 46)
                .background(RoundedRectangle(cornerRadius: 12).fill(Theme.secondaryFill))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Theme.stroke, lineWidth: 1))
        }
        .buttonStyle(PlainButtonStyle())
    }
}

struct Card<Content: View>: View {
    let title: String
    let content: Content

    init(title: String, @ViewBuilder content: () -> Content) {
        self.title = title
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title)
                .font(.system(size: 15, weight: .bold))
                .foregroundColor(Theme.text)
            content
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 16).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: 16).stroke(Theme.stroke, lineWidth: 1))
    }
}

struct StatusRow: View {
    let label: String
    let value: String
    var color: Color = Theme.text

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(label)
                .font(.system(size: 13))
                .foregroundColor(Theme.sub)
            Spacer(minLength: 8)
            Text(value)
                .font(.system(size: 13))
                .foregroundColor(color)
                .multilineTextAlignment(.trailing)
        }
    }
}

/// `scrollDismissesKeyboard` 是 iOS 16 才有的 API；
/// 这个工程要兼容 iOS 15（15.8.8 的 iPhone 6s/7），旧系统上直接不加这个修饰符。
struct KeyboardDismissModifier: ViewModifier {
    @ViewBuilder
    func body(content: Content) -> some View {
        if #available(iOS 16.0, *) {
            content.scrollDismissesKeyboard(.interactively)
        } else {
            content
        }
    }
}
