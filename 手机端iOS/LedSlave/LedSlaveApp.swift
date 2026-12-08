import SwiftUI
import UIKit

/// 全局模型：把线程安全的 StateBus 镜像到 SwiftUI 的发布属性上。
final class AppModel: ObservableObject {
    static let shared = AppModel()

    @Published var state: Snapshot
    let engine: SlaveEngine

    private init() {
        engine = SlaveEngine.shared
        state = StateBus.shared.snapshot
        StateBus.shared.onPublish = { [weak self] snapshot in
            DispatchQueue.main.async {
                self?.state = snapshot
            }
        }
    }
}

@main
struct LedSlaveApp: App {
    @StateObject private var model = AppModel.shared

    var body: some Scene {
        WindowGroup {
            RootView(model: model)
                .preferredColorScheme(.dark)
                .onAppear {
                    UIApplication.shared.isIdleTimerDisabled = Prefs.keepAwake
                }
        }
    }
}
