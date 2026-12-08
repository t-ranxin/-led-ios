import AVFoundation
import SwiftUI
import UIKit

/// 扫码填入：扫主控面板上的 `ledsync://ip:port` 二维码。
/// 和 Android 版一样只在配网时用，演出中相机被手电筒占着，先断开再扫。
struct QRScannerView: UIViewControllerRepresentable {
    let onCode: (String) -> Void

    func makeUIViewController(context: Context) -> ScannerViewController {
        ScannerViewController(onCode: onCode)
    }

    func updateUIViewController(_ uiViewController: ScannerViewController, context: Context) {}
}

final class ScannerViewController: UIViewController, AVCaptureMetadataOutputObjectsDelegate {

    private let session = AVCaptureSession()
    private let sessionQueue = DispatchQueue(label: "ledsync.scanner")
    private let onCode: (String) -> Void

    private var previewLayer: AVCaptureVideoPreviewLayer?
    private var configured = false
    private var handled = false

    private let titleLabel = UILabel()
    private let hintLabel = UILabel()
    private let frameView = UIView()
    private let closeButton = UIButton(type: .system)

    init(onCode: @escaping (String) -> Void) {
        self.onCode = onCode
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black

        titleLabel.text = "对准主控面板上的配网二维码"
        titleLabel.textColor = .white
        titleLabel.font = .systemFont(ofSize: 16, weight: .semibold)
        titleLabel.textAlignment = .center
        view.addSubview(titleLabel)

        hintLabel.text = "识别中…"
        hintLabel.textColor = UIColor(white: 0.85, alpha: 1)
        hintLabel.font = .systemFont(ofSize: 13)
        hintLabel.textAlignment = .center
        hintLabel.numberOfLines = 0
        view.addSubview(hintLabel)

        frameView.layer.borderColor = UIColor(red: 0.22, green: 0.96, blue: 0.69, alpha: 1).cgColor
        frameView.layer.borderWidth = 3
        frameView.layer.cornerRadius = 18
        frameView.backgroundColor = .clear
        view.addSubview(frameView)

        closeButton.setTitle("关闭", for: .normal)
        closeButton.setTitleColor(.white, for: .normal)
        closeButton.titleLabel?.font = .systemFont(ofSize: 15, weight: .medium)
        closeButton.addTarget(self, action: #selector(closeTapped), for: .touchUpInside)
        view.addSubview(closeButton)
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        configureIfNeeded()
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds

        let width = view.bounds.width
        let side = min(width, view.bounds.height) * 0.64
        frameView.frame = CGRect(x: (width - side) / 2,
                                 y: (view.bounds.height - side) / 2 - 30,
                                 width: side,
                                 height: side)
        titleLabel.frame = CGRect(x: 20, y: view.safeAreaInsets.top + 18, width: width - 40, height: 22)
        hintLabel.frame = CGRect(x: 20, y: frameView.frame.maxY + 18, width: width - 40, height: 44)
        closeButton.frame = CGRect(x: 16, y: view.bounds.height - view.safeAreaInsets.bottom - 52, width: 72, height: 40)
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        sessionQueue.async { [weak self] in
            guard let self = self else { return }
            if self.session.isRunning {
                self.session.stopRunning()
            }
        }
    }

    @objc private func closeTapped() {
        dismiss(animated: true, completion: nil)
    }

    private func configureIfNeeded() {
        guard !configured else { return }

        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            setupSession()
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .video) { [weak self] granted in
                DispatchQueue.main.async {
                    if granted {
                        self?.setupSession()
                    } else {
                        self?.showMessage("相机权限未开启\n设置 → 隐私与安全性 → 相机 → 允许「闪灯从机」")
                    }
                }
            }
        default:
            showMessage("相机权限未开启\n设置 → 隐私与安全性 → 相机 → 允许「闪灯从机」")
        }
    }

    private func setupSession() {
        guard !configured else { return }
        guard let device = AVCaptureDevice.default(for: .video),
              let input = try? AVCaptureDeviceInput(device: device) else {
            showMessage("没有可用相机")
            return
        }

        session.beginConfiguration()
        session.sessionPreset = .high
        if session.canAddInput(input) {
            session.addInput(input)
        }
        let output = AVCaptureMetadataOutput()
        if session.canAddOutput(output) {
            session.addOutput(output)
            output.setMetadataObjectsDelegate(self, queue: .main)
            output.metadataObjectTypes = [.qr]
        }
        session.commitConfiguration()

        let layer = AVCaptureVideoPreviewLayer(session: session)
        layer.videoGravity = .resizeAspectFill
        layer.frame = view.bounds
        view.layer.insertSublayer(layer, at: 0)
        previewLayer = layer

        configured = true
        hintLabel.text = "识别中…"

        sessionQueue.async { [weak self] in
            guard let self = self else { return }
            if !self.session.isRunning {
                self.session.startRunning()
            }
        }
    }

    private func showMessage(_ text: String) {
        hintLabel.text = text
    }

    func metadataOutput(_ output: AVCaptureMetadataOutput,
                        didOutput metadataObjects: [AVMetadataObject],
                        from connection: AVCaptureConnection) {
        guard !handled else { return }
        guard let object = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
              let value = object.stringValue,
              !value.isEmpty else { return }

        handled = true
        hintLabel.text = "识别成功"
        UIImpactFeedbackGenerator(style: .medium).impactOccurred()
        onCode(value)
    }
}
