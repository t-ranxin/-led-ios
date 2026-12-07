package com.ledsync.slave

import android.os.Handler
import android.os.Looper
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.CopyOnWriteArrayList

/**
 * 服务与界面之间的状态总线。
 * 只有这几项：连接、时钟、硬件能力、执行统计、日志。
 * 业务逻辑一律在服务端，这里不保存任何效果参数。
 */
object Bus {

    data class Snapshot(
        val connected: Boolean = false,
        val address: String = "",
        val deviceId: String = "",
        val deviceName: String = "",
        val clockReady: Boolean = false,
        val rtt: Double = 0.0,
        val clockQuality: String = "未校准",
        val torchSupported: Boolean = true,
        val brightness: Boolean = false,
        val maxLevel: Int = 0,
        val torchNote: String = "",
        val running: Boolean = false,
        val effectName: String = "",
        val bpm: Double = 0.0,
        val preview: Boolean = false,
        val pending: Int = 0,
        val fired: Int = 0,
        val muted: Int = 0,
        val dropped: Int = 0,
        val avgErrMs: Int = 0,
        val compMs: Int = 0,
        val lastMsg: String = "",
        val logs: List<String> = emptyList()
    )

    interface Listener {
        fun onState(s: Snapshot)
    }

    @Volatile var snapshot = Snapshot()
        private set

    private val listeners = CopyOnWriteArrayList<Listener>()
    private val main = Handler(Looper.getMainLooper())
    private val fmt = SimpleDateFormat("HH:mm:ss", Locale.getDefault())

    fun addListener(l: Listener) {
        listeners.addIfAbsent(l)
        l.onState(snapshot)
    }

    fun removeListener(l: Listener) {
        listeners.remove(l)
    }

    /** 在后台线程调用也可以，内部切到主线程派发。 */
    fun update(block: (Snapshot) -> Snapshot) {
        val next = block(snapshot)
        snapshot = next
        main.post { listeners.forEach { it.onState(next) } }
    }

    fun log(msg: String) {
        val line = fmt.format(Date()) + "  " + msg
        update { s -> s.copy(logs = (listOf(line) + s.logs).take(60)) }
    }
}