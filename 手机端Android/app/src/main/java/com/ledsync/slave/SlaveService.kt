package com.ledsync.slave

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import com.ledsync.slave.net.Clock
import com.ledsync.slave.net.WsClient
import com.ledsync.slave.sched.FlashScheduler
import com.ledsync.slave.torch.TorchController
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread

/**
 * 常驻前台服务：维持 WebSocket、校时、按服务端时间表驱动闪光。
 *
 * 它不产生任何节拍/效果决策：服务端说「第几拍、偏移多少毫秒」，这里只负责
 * 把这些时刻忠实落到 nanoTime 上。
 */
class SlaveService : Service() {

    companion object {
        const val ACTION_START = "com.ledsync.slave.action.START"
        const val ACTION_STOP = "com.ledsync.slave.action.STOP"
        const val EXTRA_HOST = "host"
        const val EXTRA_PORT = "port"
        const val EXTRA_DEVICE_ID = "deviceId"
        const val EXTRA_DEVICE_NAME = "deviceName"

        private const val TAG = "SlaveService"
        private const val CHANNEL_ID = "ledsync_fg"
        private const val NOTIF_ID = 1001
        private const val VERSION = "1.0.0"

        @Volatile var isRunning: Boolean = false
            private set
    }

    private var torch: TorchController? = null
    private var scheduler: FlashScheduler? = null
    private var ws: WsClient? = null

    private var host: String = ""
    private var port: Int = 8765
    private var deviceId: String = ""
    private var deviceName: String = ""

    @Volatile private var active = false
    @Volatile private var currentSession = ""
    @Volatile private var performanceRunning = false
    @Volatile private var previewMode = false

    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var ticker: ScheduledExecutorService? = null
    private val pingSeq = AtomicInteger(0)
    private var tick = 0

    /** 最后一次收到任何服务端消息的本机时刻，用于发现"半死连接"。 */
    @Volatile private var lastRecv = SystemClock.elapsedRealtime()

    override fun onCreate() {
        super.onCreate()
        torch = TorchController(this)
        val cap = torch!!.probe()

        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(
                CHANNEL_ID, getString(R.string.notif_channel),
                NotificationManager.IMPORTANCE_LOW
            )
            ch.description = getString(R.string.notif_channel_desc)
            ch.setShowBadge(false)
            nm.createNotificationChannel(ch)
        }

        val t = torch!!
        scheduler = FlashScheduler(t) { st ->
            Bus.update { s ->
                s.copy(
                    pending = st.pending,
                    fired = st.fired,
                    muted = st.muted,
                    dropped = st.dropped,
                    avgErrMs = st.avgErrorMs,
                    compMs = st.compensationMs
                )
            }
        }

        Bus.update {
            it.copy(
                torchSupported = cap.supported,
                brightness = cap.brightness,
                maxLevel = cap.maxLevel,
                torchNote = cap.reason
            )
        }
        Bus.log("闪光灯探测：" + cap.reason)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            shutdown()
            stopSelf()
            return START_NOT_STICKY
        }

        val h = intent?.getStringExtra(EXTRA_HOST)
        if (h.isNullOrBlank()) {
            Bus.log("缺少服务端地址，服务未启动")
            stopSelf()
            return START_NOT_STICKY
        }

        host = h
        port = intent.getIntExtra(EXTRA_PORT, 8765)
        deviceId = intent.getStringExtra(EXTRA_DEVICE_ID)?.take(16) ?: "dev"
        deviceName = intent.getStringExtra(EXTRA_DEVICE_NAME)?.take(24) ?: deviceId

        startForeground(NOTIF_ID, buildNotification("正在连接 $host:$port", 0))

        if (active) {
            // 已在运行：先断开旧连接，用新参数重连
            Bus.log("参数变更，重新连接")
            ws?.close()
            active = false
            try {
                Thread.sleep(150)
            } catch (_: InterruptedException) {
            }
        } else {
            acquireWakeLock()
        }
        acquireWifiLock()

        isRunning = true
        active = true
        Bus.update { it.copy(deviceId = deviceId, deviceName = deviceName, address = "$host:$port") }
        Bus.log("启动前台服务 → $host:$port  设备 $deviceId")

        startTicker()
        thread(name = "ws-connector", isDaemon = true) { connectLoop() }

        return START_STICKY
    }

    // ---------------- 连接与重连 ----------------

    private fun connectLoop() {
        var backoff = 400L
        while (active) {
            val closed = CountDownLatch(1)
            try {
                val client = WsClient(
                    host = host,
                    port = port,
                    onMessage = { msg ->
                        lastRecv = SystemClock.elapsedRealtime()
                        runCatching { handle(msg) }.onFailure { Log.w(TAG, "消息处理异常", it) }
                    },
                    onClosed = { reason ->
                        Bus.log("连接断开：$reason")
                        closed.countDown()
                    }
                )
                ws = client
                client.connect()
                backoff = 400L
                sendHello(client)
                // 首连立刻打一组 ping，尽快拿到低 RTT 样本
                repeat(5) { sendPing() }

                Bus.update { it.copy(connected = true) }
                closed.await()

            } catch (e: Exception) {
                ws = null
                Bus.update { it.copy(connected = false, running = false) }
                Bus.log("连接失败：" + (e.message ?: e.javaClass.simpleName))
                Log.w(TAG, "连接失败 $host:$port", e)
            } finally {
                ws = null
                currentSession = ""
                scheduler?.clear()
                Clock.reset()
                performanceRunning = false
            }

            if (!active) break
            try {
                Thread.sleep(backoff)
            } catch (_: InterruptedException) {
            }
            backoff = (backoff * 2).coerceAtMost(4000L)
        }
    }

    private fun sendHello(client: WsClient) {
        val t = torch
        val hello = JSONObject()
            .put("type", "hello")
            .put("role", "slave")
            .put("deviceId", deviceId)
            .put("name", deviceName)
            .put("model", t?.model() ?: Build.MODEL)
            .put("version", VERSION)
            .put("torch", JSONObject()
                .put("available", t?.cameraId != null)
                .put("brightness", t?.brightnessSupported ?: false)
                .put("maxLevel", t?.maxLevel ?: 0))
        client.send(hello)
        Bus.log("已向服务端注册为从机")
    }

    private fun sendPing() {
        val c = ws ?: return
        val id = "p" + pingSeq.incrementAndGet()
        c.send(JSONObject().put("type", "ping").put("id", id).put("t0", Clock.localMs()))
    }

    // ---------------- 心跳 ----------------

    private fun startTicker() {
        stopTicker()
        val ex = Executors.newSingleThreadScheduledExecutor { r ->
            Thread(r, "heartbeat").apply { priority = Thread.MAX_PRIORITY - 2; isDaemon = true }
        }
        ex.scheduleAtFixedRate({
            try {
                tick++
                if (ws?.isOpen == true) {
                    sendPing()
                    if (tick % 2 == 0) sendStatus()
                    if (tick % 4 == 0) refreshNotification()
                    // 5 秒收不到任何回包（含 pong）就认为连接已废，主动断开重连。
                    // 熄屏/休眠时 Wi-Fi 被系统掐断，socket 往往不会立刻报错，只能靠这个兜底。
                    if (SystemClock.elapsedRealtime() - lastRecv > 5000) {
                        Bus.log("心跳超时，主动重连")
                        ws?.close()
                    }
                }
            } catch (e: Exception) {
                Log.w(TAG, "心跳异常", e)
            }
        }, 500, 500, TimeUnit.MILLISECONDS)
        ticker = ex
    }

    private fun stopTicker() {
        ticker?.shutdownNow()
        ticker = null
    }

    private fun sendStatus() {
        val c = ws ?: return
        val st = scheduler?.stats
        val t = torch
        c.send(
            JSONObject()
                .put("type", "status")
                .put("fired", st?.fired ?: 0)
                .put("pending", st?.pending ?: 0)
                .put("avgErrorMs", st?.avgErrorMs ?: 0)
                .put("lastErrorMs", st?.lastErrorMs ?: 0)
                .put("dropped", st?.dropped ?: 0)
                .put("torchOk", t?.cameraId != null)
                .put("running", performanceRunning)
                .put("rtt", Clock.rtt)
                .put("clockReady", Clock.ready)
                .put("version", VERSION)
                .put("battery", batteryPct())
                .put("torch", JSONObject()
                    .put("brightness", t?.brightnessSupported ?: false)
                    .put("maxLevel", t?.maxLevel ?: 0))
        )
    }

    private fun batteryPct(): Int = try {
        val bm = getSystemService(Context.BATTERY_SERVICE) as BatteryManager
        bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
    } catch (e: Exception) {
        -1
    }

    // ---------------- 服务端消息 ----------------

    private fun handle(msg: JSONObject) {
        when (msg.optString("type")) {
            "pong" -> {
                val t0 = msg.optDouble("t0", -1.0)
                val t1 = msg.optLong("t1", 0L)
                val t2 = Clock.localMs()
                if (t0 > 0 && t1 > 0 && t2 - t0 < 8000) {
                    Clock.onPong(t0, t1, t2)
                    Bus.update {
                        it.copy(
                            clockReady = Clock.ready,
                            rtt = Clock.rtt,
                            clockQuality = Clock.quality()
                        )
                    }
                }
            }

            "welcome" -> {
                val cfg = msg.optJSONObject("config")
                val tr = msg.optJSONObject("transport")
                applyConfig(cfg, tr)
                Bus.log("服务端已确认接入（" + msg.optString("version", "?") + "）")
            }

            "plan" -> onPlan(msg)

            "stop" -> {
                scheduler?.clear()
                performanceRunning = false
                Bus.update { it.copy(running = false, pending = 0) }
                Bus.log("收到停止指令，全部熄灭")
            }

            "test" -> {
                val id = msg.optString("id", "t" + System.currentTimeMillis())
                val at = msg.optLong("at", Clock.serverNow().toLong() + 60)
                val dur = msg.optInt("dur", 120)
                val level = msg.optInt("level", 100)
                scheduler?.submitOnce(id, at, dur, level)
                Bus.log("收到定位测试：$level% / ${dur}ms")
            }

            "transport" -> {
                performanceRunning = msg.optBoolean("running", performanceRunning)
                applyConfig(msg.optJSONObject("config"), msg)
                Bus.update { it.copy(running = performanceRunning) }
            }

            "state" -> {
                val st = msg.optJSONObject("state")
                val tr = st?.optJSONObject("transport")
                if (tr != null) {
                    performanceRunning = tr.optBoolean("running", performanceRunning)
                    Bus.update { it.copy(running = performanceRunning) }
                }
                applyConfig(st?.optJSONObject("config"), null)
            }

            "kicked" -> {
                Bus.log("被服务端踢下线：" + msg.optString("reason", "编号冲突"))
                ws?.close()
            }

            "error" -> Bus.log("服务端报错：" + msg.optString("error", ""))
        }
    }

    private fun onPlan(msg: JSONObject) {
        val session = msg.optString("session", "")
        val cutover = msg.optLong("cutover", 0L)
        val mute = msg.optBoolean("mute", false)

        if (session.isNotEmpty() && session != currentSession) {
            val first = currentSession.isEmpty()
            currentSession = session
            scheduler?.dropAfter(cutover)
            if (!first) Bus.log("切换到新节拍会话 $session")
            else Bus.log("已接收节拍计划")
        }
        previewMode = mute
        scheduler?.setMute(mute)

        val arr = msg.optJSONArray("events") ?: return
        if (arr.length() == 0) return
        val list = ArrayList<FlashScheduler.Incoming>(arr.length())
        for (i in 0 until arr.length()) {
            val e = arr.optJSONArray(i) ?: continue
            if (e.length() < 2) continue
            list.add(
                FlashScheduler.Incoming(
                    id = e.optString(0),
                    atServer = e.optLong(1),
                    durMs = if (e.length() > 2) e.optInt(2, 8) else 8,
                    level = if (e.length() > 3) e.optInt(3, 100) else 100
                )
            )
        }
        if (list.isNotEmpty()) scheduler?.submit(list, mute)
    }

    private fun applyConfig(cfg: JSONObject?, transport: JSONObject?) {
        if (transport != null) {
            performanceRunning = transport.optBoolean("running", performanceRunning)
        }
        var bpm = 0.0
        var effectName = ""
        var preview = previewMode
        if (cfg != null) {
            val tempo = cfg.optJSONObject("tempo")
            if (tempo != null) bpm = tempo.optDouble("bpm", 0.0)
            val fx = cfg.optJSONObject("effect")
            if (fx != null) effectName = fx.optString("name", fx.optString("type", ""))
            val flash = cfg.optJSONObject("flash")
            if (flash != null) preview = flash.optBoolean("preview", preview)
        }
        previewMode = preview
        scheduler?.setMute(preview)
        Bus.update {
            it.copy(
                bpm = if (bpm > 0) bpm else it.bpm,
                effectName = if (effectName.isNotEmpty()) effectName else it.effectName,
                preview = preview,
                running = performanceRunning
            )
        }
    }

    // ---------------- 前台通知 / 唤醒锁 ----------------

    private fun buildNotification(text: String, fired: Int): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val b = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        b.setContentTitle(getString(R.string.notif_title, deviceId))
            .setContentText(text)
            .setSmallIcon(R.drawable.ic_launcher)
            .setContentIntent(open)
            .setOngoing(true)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            b.setBadgeIconType(Notification.BADGE_ICON_NONE)
        }
        b.setSubText(if (fired > 0) "已闪 $fired 次" else "")
        return b.build()
    }

    private fun refreshNotification() {
        val st = scheduler?.stats
        val text = when {
            ws?.isOpen != true -> "正在重连 $host:$port"
            previewMode -> "预演模式 · 节拍运行中（不亮灯）"
            performanceRunning -> "同步运行中 · ${Clock.quality()} RTT ${Clock.rtt.toInt()}ms"
            else -> "已连接 $host:$port · 待命"
        }
        try {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            nm.notify(NOTIF_ID, buildNotification(text, st?.fired ?: 0))
        } catch (e: Exception) {
            Log.w(TAG, "刷新通知失败", e)
        }
    }

    private fun acquireWakeLock() {
        if (wakeLock?.isHeld == true) return
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "ledsync:slave").apply {
            setReferenceCounted(false)
            acquire()
        }
        Bus.log("已获取 CPU 唤醒锁")
    }

    /** 持有 Wi-Fi 高性能锁：熄屏后系统默认会降低 Wi-Fi 功耗甚至断流，长连接会假死。 */
    private fun acquireWifiLock() {
        if (wifiLock?.isHeld == true) return
        try {
            val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
            val lock = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                wm.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "ledsync:wifi")
            } else {
                wm.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "ledsync:wifi")
            }
            lock.setReferenceCounted(false)
            lock.acquire()
            wifiLock = lock
            Bus.log("已获取 Wi-Fi 高性能锁")
        } catch (e: Exception) {
            Log.w(TAG, "获取 Wi-Fi 锁失败", e)
        }
    }

    private fun releaseWifiLock() {
        try {
            if (wifiLock?.isHeld == true) wifiLock?.release()
        } catch (_: Exception) {
        }
        wifiLock = null
    }

    private fun releaseWakeLock() {
        try {
            if (wakeLock?.isHeld == true) wakeLock?.release()
        } catch (_: Exception) {
        }
        wakeLock = null
    }

    // ---------------- 生命周期 ----------------

    private fun shutdown() {
        active = false
        stopTicker()
        try {
            ws?.close()
        } catch (_: Exception) {
        }
        ws = null
        scheduler?.clear()
        releaseWakeLock()
        releaseWifiLock()
        Clock.reset()
        performanceRunning = false
        isRunning = false
        Bus.update {
            it.copy(connected = false, running = false, pending = 0, clockReady = false)
        }
        Bus.log("已停止")
        stopForeground(true)
    }

    override fun onDestroy() {
        shutdown()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}