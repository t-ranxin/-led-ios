package com.ledsync.slave.net

import kotlin.math.abs

/**
 * NTP 式时钟对齐：维护 serverMs - localMonoMs 的偏移。
 *
 * t0 = 本机发出时刻（nanoTime 单调钟）
 * t1 = 服务端收到并回包的时刻（服务端 epoch ms）
 * t2 = 本机收到回包的时刻
 * rtt = t2 - t0，offset = t1 - (t0 + t2) / 2
 *
 * 取窗口内 RTT 最小的样本作为主样本：RTT 越小，路径越接近对称，误差越小。
 * 漂移用小步跟随，跳变（切网/休眠唤醒）直接采用最新样本。
 */
object Clock {
    private const val WINDOW = 12

    private data class Sample(val rtt: Double, val offset: Double)

    private val samples = ArrayList<Sample>()
    private val lock = Any()

    @Volatile var offset: Double = 0.0
        private set

    @Volatile var ready: Boolean = false
        private set

    @Volatile var rtt: Double = 0.0
        private set

    @Volatile var jitter: Double = 0.0
        private set

    fun localMs(): Double = System.nanoTime() / 1_000_000.0

    fun serverToLocal(serverMs: Long): Double = serverMs - offset

    fun serverNow(): Double = localMs() + offset

    fun reset() {
        synchronized(lock) {
            samples.clear()
            offset = 0.0
            ready = false
            rtt = 0.0
            jitter = 0.0
        }
    }

    fun onPong(t0: Double, t1: Long, t2: Double) {
        val sampleRtt = (t2 - t0).coerceAtLeast(0.0)
        val sampleOffset = t1 - (t0 + t2) / 2.0
        synchronized(lock) {
            samples.add(Sample(sampleRtt, sampleOffset))
            while (samples.size > WINDOW) samples.removeAt(0)

            val best = samples.minByOrNull { it.rtt } ?: return
            val recent = samples.takeLast(8)
            val mean = recent.sumOf { it.rtt } / recent.size
            jitter = kotlin.math.sqrt(recent.sumOf { (it.rtt - mean) * (it.rtt - mean) } / recent.size)
            rtt = best.rtt

            if (!ready) {
                offset = best.offset
                ready = true
            } else {
                val delta = best.offset - offset
                offset = if (abs(delta) > 40) best.offset else offset + delta * 0.35
            }
        }
    }

    /** 给 UI 显示用的同步质量。 */
    fun quality(): String {
        if (!ready) return "校准中"
        return when {
            rtt > 120 -> "较差"
            rtt > 40 || jitter > 25 -> "一般"
            else -> "良好"
        }
    }
}