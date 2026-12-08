# 闪灯从机 · iOS 版

`手机LED同步控制` 的 iPhone 移植版：**协议与 Android 版完全一致，服务端一行都不用改**。
手机仍然只做四件事：连 WebSocket、校时、按服务端下发的绝对时刻点亮手电筒、上报状态。

> 这是源码工程，不是现成的 IPA。IPA 必须用 macOS + Xcode 编译签名，见下面「构建」。

---

## 先说清楚：iOS 和 Android 的三个硬差别

| 项 | Android 版 | iOS 版 |
| --- | --- | --- |
| 后台运行 | 前台服务 + 唤醒锁 + Wi-Fi 锁，熄屏 75 秒实测不掉拍 | **没有可常驻的后台服务**。退到后台几秒系统就挂起定时器和网络，灯一定不亮 |
| 现场要求 | 加省电白名单、允许自启动、锁后台 | **App 必须一直停在前台**，屏幕不能自动锁。开「保持屏幕常亮」+ 插电 + 关闭低电量模式，必要时用「引导式访问」锁住 App |
| 亮度分级 | Android 13 起部分机型支持 `turnOnTorchWithStrengthLevel` | iOS 没有档位 API，只有 0~1 的 `setTorchModeOn(level:)`；设备不认时自动降级为纯开关，并上报 `brightness:false` |

也就是说：**iPhone 当从机可以用，但演出时每台 iPhone 都必须亮着屏停在 App 页面上。**
如果做不到这一点，iPhone 只适合彩排/小规模，正式演出还是用 Android 版。

其余行为与 Android 一致：

- 时钟校准：NTP 式 ping/pong，取窗口内 RTT 最小的样本，`良好 / 一般 / 较差` 阈值相同（40ms / 120ms）；
- 排程：提前 6 秒收 `plan`，换算到本机单调钟，最后约 2ms 自旋命中，误差毫秒级；
- 预演（`mute:true`）照走时间表但不点亮；
- 扫码填入 / UDP 8766 自动发现；
- 同一编号重复接入会被服务端踢掉（`kicked`）；
- 闪光灯响应补偿按实测 `setTorchModeOn` 耗时自适应。

---

## 构建

### 方式 A：Mac + Xcode（推荐，最快看到真机效果）

要求：macOS 13+、Xcode 15 或 16、iPhone（iOS 16+）。

1. 打开 `LedSlave.xcodeproj`；
2. 选中 `LedSlave` target → **Signing & Capabilities**：
   - Team 选你自己的 Apple ID（免费账号即可，Xcode 会提示登录）；
   - Bundle Identifier 改成**全球唯一**的值，例如 `com.你的名字拼音.ledsync`（默认的 `com.ledsync.slave.ios` 可能已被占用）；
3. 手机用数据线连 Mac，Xcode 顶部选中这台手机，点 ▶ Run；
4. 首次运行后，手机上：设置 → 通用 → VPN 与设备管理 → 信任你的开发者证书；
5. 打开 App，它会依次申请 **相机**（扫码用）和 **本地网络**（连电脑服务端）权限，都要允许。

免费 Apple ID 的限制：**证书 7 天有效、最多 3 台设备**。到期后重新连 Mac Run 一次即可，配置不会丢。

### 方式 B：GitHub Actions 出未签名 IPA（没有 Mac 也能做）

仓库里已经带了 `.github/workflows/build-ipa.yml`：

1. 把 `手机端iOSapp` 这个目录推到 GitHub（公开/私有都行）；
2. 进 Actions → `Build unsigned IPA` → Run workflow；
3. 跑完在 Artifacts 里下载 `LedSlave-unsigned.ipa`。

这个 IPA 是**未签名**的，不能直接装。Windows 上用 [Sideloadly](https://sideloadly.io/) 或 AltStore，
登录你的 Apple ID 让它现场签名安装——效果和 Xcode 直接装一样，同样 7 天有效期。

### 方式 C：已经买了付费开发者账号

Xcode → Product → Archive → Distribute App → Development / Ad Hoc，
可以导出带签名的 IPA，有效期一年，也方便用 Apple Configurator 批量装。

`scripts/build-ipa.sh` 是给 CI 用的同一套命令，Mac 上也能直接跑。

---

## 装好之后怎么用

和 Android 版完全一样：

1. 电脑上启动服务端（`启动服务端.bat`），记下它打印的 IP；
2. iPhone 上点「扫码填入」扫面板右上的配网二维码，或点「自动发现」；
3. 填**设备编号**（如 `A01`），必须和主控矩阵里绑定的编号一模一样，否则不会被排进矩阵、也永远不会闪；
4. 点「连接并运行」，状态卡应依次出现：已连接 → 时钟校准「良好」→ 闪光灯「仅开关 / 支持亮度 · N 档」；
5. 打开「保持屏幕常亮」，插上电源，把手机固定在支架上；
6. 电脑面板上设矩阵、BPM、效果，先「预演」对音乐，再「开始」。

### 现场检查清单（每台 iPhone）

- [ ] App 停在「闪灯从机」页面，**不要锁屏、不要切到别的 App**；
- [ ] 「保持屏幕常亮」已打开；
- [ ] 低电量模式已关闭（设置 → 电池）；
- [ ] 已允许「本地网络」（设置 → 隐私与安全性 → 本地网络）；
- [ ] 已插电（手电筒 + 常亮屏很费电）；
- [ ] 建议开「引导式访问」：设置 → 辅助功能 → 引导式访问，连按三下侧边键进/出，避免误触；
- [ ] 屏幕亮度调到最低（手电筒是独立 LED，和屏幕亮度无关，省电）。

---

## 目录

```
手机端iOSapp/
  LedSlave.xcodeproj/          Xcode 工程（可直接打开）
  LedSlave/
    LedSlaveApp.swift          App 入口 + 全局模型
    Info.plist                 相机 / 本地网络权限说明
    Assets.xcassets/           App 图标
    Core/
      Snapshot.swift           界面状态 + 线程安全总线
      Config.swift             持久化配置、二维码地址解析
      Clock.swift              NTP 式时钟校准
    Net/
      WebSocketClient.swift    RFC6455 子集（NWConnection，零第三方依赖）
      Discovery.swift          UDP 8766 广播发现
    Sched/
      FlashScheduler.swift     本地排程 + 自旋命中 + 响应补偿
    Hardware/
      TorchController.swift    手电筒与亮度探测/降级
    Engine/
      SlaveEngine.swift        连接、心跳、重连、消息分发
    UI/
      RootView.swift           界面
      Theme.swift              配色
      QRScannerView.swift      扫码
  project.yml                  XcodeGen 备选工程描述
  scripts/build-ipa.sh         命令行出未签名 IPA
  .github/workflows/           CI 出包
  tools/                       图标生成 / 工程生成 / 静态校验脚本
  README.md
```

---

## 和 Android 版的协议对照（要改服务端时才需要看）

| 方向 | 消息 | 说明 |
| --- | --- | --- |
| ↑ | `hello` | `role:"slave"`、`deviceId`、`name`、`model`、`version`、`torch:{available,brightness,maxLevel}` |
| ↑ | `ping` | 每 500ms 一次，`t0` 是本机单调毫秒 |
| ↑ | `status` | 每 1s 一次：`fired/pending/avgErrorMs/dropped/rtt/clockReady/running/torch/battery` |
| ↓ | `pong` | 回 `t0`、`t1`（服务端 epoch 毫秒） |
| ↓ | `welcome` | 带 `config`（tempo/flash/effect）与 `transport` |
| ↓ | `plan` | `session`、`cutover`、`mute`、`events:[[id, 服务端绝对毫秒, 时长, 亮度]]` |
| ↓ | `stop` / `test` / `transport` / `state` / `kicked` / `error` | 与 Android 版处理方式一致 |

时间同步细节：`offset = t1 - (t0 + t2) / 2`，`rtt = t2 - t0`；
服务端时刻 `at` 换算成本机 `at - offset`，再用 `CLOCK_UPTIME_RAW` 单调钟等到点。

---

## 常见问题

**连不上 / 一直重连**
1. 首次连接要允许「本地网络」，拒绝后必须去 设置 → 隐私与安全性 → 本地网络 手动打开；
2. 确认 iPhone 和电脑在同一个 Wi-Fi（很多场地 Wi-Fi 开了 AP 隔离，设备之间不能互访）；
3. 服务端地址和端口（默认 8765）对不对；
4. 本地网络被拒时 App 里没有明显报错，只会一直「连接失败：超时」——先去开权限。

**灯不亮但状态在跑**
- 是不是开了预演（面板上「预演」）；
- 相机被占用：iOS 上手电筒和相机互斥，正在扫码时不能闪；
- 手机是不是切到了后台（看 App 里有没有黄色「App 现在在后台」提示）。

**亮度滑块不起作用**
- 该机型不认连续亮度，App 会自动降级为开关，并在下一次 `status` 里报 `brightness:false`，主控面板会显示「仅开关」。这是硬件/系统限制，不是 bug。

**7 天后打不开**
- 免费 Apple ID 的证书过期了，重新用 Xcode Run 一次（或 AltStore 刷新），配置不会丢。

**能装到几台**
- 免费账号最多 3 台设备；付费账号按设备列表来。

---

## 说明与边界

- 本工程在 Windows 上编写，已用脚本校验：Xcode 工程文件可被 OpenStep 解析器解析、所有源码引用完整、Info.plist 合法、全部 Swift 文件通过 tree-sitter 语法解析（0 个错误节点）。
- **但本机没有 macOS/Xcode，未做过真正的编译与真机运行**。第一次在 Mac 上打开时如果报错，优先看 Xcode 的 Issue Navigator；CI 的 `Build unsigned IPA` 也会给出真实编译结果。
- 服务端不需要任何改动：iOS 版走的是同一套 `plan/stop/test/welcome/pong` 协议。
- 工程不依赖任何第三方库（无 CocoaPods / SPM 依赖），扫码、WebSocket、广播发现都是系统框架实现。
