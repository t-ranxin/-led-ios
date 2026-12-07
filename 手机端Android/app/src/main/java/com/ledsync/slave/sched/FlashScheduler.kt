package com.ledsync.slave.sched

import com.ledsync.slave.net.Clock
import com.ledsync.slave.torch.TorchController
import java.util.PriorityQueue
import kotlin.concurrent.thread
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

/**
 * 本地闪光排程器。
 *
 * 服务端只下发「服务端时间轴上的绝对时刻」，这里做三件事：
 *   1. 把服务端时刻换算成本机单调钟（nanoTime），网络抖动不影响执行时刻；
 *   2. 用「先粗睡、最后 2ms 自旋」命中目标时刻，误差压到 1ms 级；
 *   3. 提前一个「灯光响应补偿」调用手电筒，抵消从下发指令到真正亮起的延迟。
 *
 * 手机端不含任何效果算法——它只是把时间表按时执行。
 */
class FlashScheduler(
    private val torch: TorchController,
    private val onStats: (Stats) -> Unit
) {

    data class Event(
        val id: String,
        val atServer: Long,
        val durMs: Int,
        val level: Int,
        val muted: Boolean,
        val isOff: Boolean = false
    )

    data class Stats(
        val fired: Int = 0,
        val muted: Int = 0,
        val dropped: Int = 0,
        val pending: Int = 0,
        val lastErrorMs: Int = 0,
        val avgErrorMs: Int = 0,
        val compensationMs: Int = 0
    )

    private val queue = PriorityQueue<Event>(
        compareBy<Event> { it.atServer }.thenBy { if (it.isOff) 1 else 0 }
    )
    private val lock = Object()
    private val seen = LinkedHashSet<String>()

    @Volatile private var compensation = 12.0
    @Volatile private var running = true
    @Volatile private var activeOn = 0
    @Volatile private var lit = false
    /** 预演开关：在"开火时刻"判断，这样打开预演能立刻熄灯，不用等队列里的旧事件跑完。 */
    @Volatile private var muteAll = false

    @Volatile var stats = Stats()
        private set

    private var firedCount = 0
    private var mutedCount = 0
    private var droppedCount = 0
    private var avgError = 0.0

    init {
        thread(name = "flash-sched", isDaemon = true) {
            // 排程线程优先级提到最高，避免被后台任务抢占
            try {
                android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_URGENT_AUDIO)
            } catch (_: Exception) {
            }
            loop()
        }
    }

    /** 服务端下发的一条计划：id、服务端绝对时刻、时长、亮度。 */
    data class Incoming(val id: String, val atServer: Long, val durMs: Int, val level: Int)

    /** 合并一批事件；同 id 只执行一次，重复下发天然幂等。 */
    fun submit(events: List<Incoming>, muted: Boolean) {
        synchronized(lock) {
            val now = Clock.serverNow()
            for (e in events) {
                if (e.id in seen) continue
                if (e.atServer < now - 60) {          // 到场已过期：绝不补闪
                    droppedCount++
                    continue
                }
                seen.add(e.id)
                queue.add(Event(e.id, e.atServer, e.durMs.coerceIn(8, 2000), e.level, muted))
            }
            trimSeen()
            lock.notifyAll()
        }
        publish()
    }

    /** 单次测试闪：不看是否在跑，直接排一个。 */
    fun submitOnce(id: String, atServer: Long, durMs: Int, level: Int) {
        synchronized(lock) {
            seen.add(id)
            queue.add(Event(id, atServer, durMs.coerceIn(8, 2000), level, false))
            trimSeen()
            lock.notifyAll()
        }
    }

    /** 新会话生效时，清掉 cutover 之后尚未执行的旧计划，之前的照旧跑完。 */
    fun dropAfter(cutoverServer: Long) {
        synchronized(lock) {
            val keep = queue.filter { it.atServer < cutoverServer }
            queue.clear()
            queue.addAll(keep)
        }
        publish()
    }

    fun clear() {
        synchronized(lock) {
            queue.clear()
            lock.notifyAll()
        }
        activeOn = 0
        lit = false
        torch.turnOff()
        publish()
    }

    fun resetStats() {
        firedCount = 0
        mutedCount = 0
        droppedCount = 0
        avgError = 0.0
        publish()
    }

    private fun trimSeen() {
        if (seen.size <= 3000) return
        val it = seen.iterator()
        var drop = seen.size - 2000
        while (it.hasNext() && drop > 0) {
            it.next()
            it.remove()
            drop--
        }
    }

    private fun loop() {
        while (true) {
            val head: Event? = synchronized(lock) { queue.peek() }
            if (head == null) {
                synchronized(lock) { lock.wait(20) }
                continue
            }
            val target = Clock.serverToLocal(head.atServer) - if (head.isOff) 0.0 else compensation
            val now = Clock.localMs()
            val delay = target - now

            if (delay > 2.5) {
                try {
                    Thread.sleep(min(delay - 2.0, 40.0).toLong().coerceAtLeast(0L))
                } catch (_: InterruptedException) {
                }
                continue
            }
            if (delay < -250) {
                // 已经晚了太多（休眠/切后台），丢弃而不是补闪一串
                synchronized(lock) { queue.poll() }
                droppedCount++
                publish()
                continue
            }
            // 最后几毫秒自旋，命中率 ~1ms
            while (Clock.localMs() < target) {
                // busy spin
            }
            val picked = synchronized(lock) { queue.poll() } ?: continue
            if (picked !== head) {
                // 自旋期间被插入了更早的事件：把它放回去，下一轮处理
                synchronized(lock) { queue.add(picked); lock.notifyAll() }
                continue
            }
            fire(picked, target)
            publish()
        }
    }

    private fun fire(e: Event, target: Double) {
        if (e.isOff) {
            activeOn = max(0, activeOn - 1)
            if (activeOn == 0 && lit) {
                lit = false
                torch.turnOff()
            }
            return
        }
        if (e.muted || muteAll) {
            mutedCount++
            return
        }
        // 这里量的是「实际执行时刻」与「预定点亮时刻（已扣掉响应补偿）」之差，
        // 也就是排程抖动；灯光本身的响应延迟由 compensation 单独体现。
        val err = Clock.localMs() - target
        avgError = if (firedCount == 0) err else avgError * 0.8 + err * 0.2
        firedCount++

        activeOn++
        lit = true
        val t0 = System.nanoTime()
        torch.turnOn(e.level)
        val cost = (System.nanoTime() - t0) / 1_000_000.0
        if (cost in 0.2..80.0) {
            compensation = compensation * 0.75 + cost * 0.25   // 跟随本机实际响应
        }

        synchronized(lock) {
            queue.add(
                Event(
                    id = e.id + ":off",
                    atServer = e.atServer + e.durMs,
                    durMs = 0,
                    level = 0,
                    muted = false,
                    isOff = true
                )
            )
            lock.notifyAll()
        }
    }

    private fun publish() {
        val pending = synchronized(lock) { queue.size }
        stats = Stats(
            fired = firedCount,
            muted = mutedCount,
            dropped = droppedCount,
            pending = pending,
            lastErrorMs = avgError.toInt(),
            avgErrorMs = avgError.toInt(),
            compensationMs = compensation.toInt()
        )
        onStats(stats)
    }

    fun setCompensation(ms: Int) {
        compensation = ms.toDouble().coerceIn(-20.0, 120.0)
        publish()
    }

    /** 预演开关由服务端配置决定；关掉预演后队列里的旧事件照常执行。 */
    fun setMute(on: Boolean) {
        muteAll = on
        if (on && lit) {
            activeOn = 0
            lit = false
            torch.turnOff()
        }
        publish()
    }

    /** 页面切走/服务停止时把灯关掉。 */
    fun shutdown() {
        running = false
        clear()
    }
}