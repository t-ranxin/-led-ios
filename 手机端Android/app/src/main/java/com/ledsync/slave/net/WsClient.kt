package com.ledsync.slave.net

import android.util.Base64
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.security.SecureRandom
import kotlin.concurrent.thread

/**
 * 极简 WebSocket 客户端（RFC6455 子集）。
 *
 * 为什么不用 OkHttp：现场是离线局域网，少一个依赖就少一类问题；这里只需要
 * 文本帧 + ping/pong + close，协议实现足够小，也方便控制 TCP_NODELAY。
 */
class WsClient(
    private val host: String,
    private val port: Int,
    private val path: String = "/ws",
    private val onMessage: (JSONObject) -> Unit,
    private val onClosed: (String) -> Unit
) {
    @Volatile private var socket: Socket? = null
    @Volatile private var input: InputStream? = null
    @Volatile private var output: BufferedOutputStream? = null
    @Volatile var isOpen: Boolean = false
        private set
    private val writeLock = Any()

    /** 返回是否握手成功；失败会抛出异常，由调用方决定重试节奏。 */
    fun connect(timeoutMs: Int = 4000) {
        val s = Socket()
        s.tcpNoDelay = true
        s.keepAlive = true
        s.connect(InetSocketAddress(host, port), timeoutMs)
        s.soTimeout = 0
        val out = BufferedOutputStream(s.getOutputStream())
        val inp = BufferedInputStream(s.getInputStream())

        val key = ByteArray(16).also { SecureRandom().nextBytes(it) }
        val acceptKey = Base64.encodeToString(key, Base64.NO_WRAP)
        val req = buildString {
            append("GET ").append(path).append(" HTTP/1.1\r\n")
            append("Host: ").append(host).append(':').append(port).append("\r\n")
            append("Upgrade: websocket\r\n")
            append("Connection: Upgrade\r\n")
            append("Sec-WebSocket-Key: ").append(acceptKey).append("\r\n")
            append("Sec-WebSocket-Version: 13\r\n")
            append("\r\n")
        }
        out.write(req.toByteArray(Charsets.US_ASCII))
        out.flush()

        val head = readHttpHead(inp)
        if (!head.startsWith("HTTP/1.1 101")) {
            s.close()
            throw IOException("握手失败：" + head.lineSequence().firstOrNull())
        }

        socket = s
        input = inp
        output = out
        isOpen = true

        thread(name = "ws-reader", isDaemon = true) {
            var reason = "连接已关闭"
            try {
                readLoop(inp)
            } catch (e: Exception) {
                reason = e.message ?: e.javaClass.simpleName
            } finally {
                isOpen = false
                try { s.close() } catch (_: Exception) {}
                onClosed(reason)
            }
        }
    }

    private fun readHttpHead(inp: InputStream): String {
        val sb = StringBuilder()
        while (true) {
            val b = inp.read()
            if (b < 0) throw EOFException("连接被关闭")
            sb.append(b.toChar())
            if (sb.endsWith("\r\n\r\n")) return sb.toString()
            if (sb.length > 8192) throw IOException("响应头过长")
        }
    }

    fun send(obj: JSONObject): Boolean {
        if (!isOpen) return false
        return try {
            sendFrame(0x1, obj.toString().toByteArray(Charsets.UTF_8))
            true
        } catch (e: Exception) {
            false
        }
    }

    private fun sendFrame(opcode: Int, payload: ByteArray) {
        val out = output ?: throw IOException("未连接")
        val len = payload.size
        val header: ByteArray = when {
            len < 126 -> byteArrayOf((0x80 or opcode).toByte(), (0x80 or len).toByte())
            len < 65536 -> byteArrayOf(
                (0x80 or opcode).toByte(), (0x80 or 126).toByte(),
                ((len shr 8) and 0xFF).toByte(), (len and 0xFF).toByte()
            )
            else -> {
                val h = ByteArray(10)
                h[0] = (0x80 or opcode).toByte()
                h[1] = (0x80 or 127).toByte()
                for (i in 0 until 8) h[2 + i] = ((len.toLong() shr (8 * (7 - i))) and 0xFF).toByte()
                h
            }
        }
        val mask = ByteArray(4).also { SecureRandom().nextBytes(it) }
        val masked = ByteArray(len) { i -> (payload[i].toInt() xor mask[i and 3].toInt()).toByte() }
        synchronized(writeLock) {
            out.write(header)
            out.write(mask)
            out.write(masked)
            out.flush()
        }
    }

    private fun readLoop(inp: InputStream) {
        var fragOpcode = 0
        var frag = java.io.ByteArrayOutputStream()

        while (true) {
            val h = readExact(inp, 2)
            val b1 = h[0].toInt() and 0xFF
            val b2 = h[1].toInt() and 0xFF
            val fin = (b1 and 0x80) != 0
            val opcode = b1 and 0x0F
            val masked = (b2 and 0x80) != 0
            var len = (b2 and 0x7F).toLong()
            if (len == 126L) {
                val ext = readExact(inp, 2)
                len = (((ext[0].toInt() and 0xFF) shl 8) or (ext[1].toInt() and 0xFF)).toLong()
            } else if (len == 127L) {
                val ext = readExact(inp, 8)
                var v = 0L
                for (b in ext) v = (v shl 8) or (b.toLong() and 0xFF)
                len = v
            }
            val mask = if (masked) readExact(inp, 4) else null
            val payload = readExact(inp, len.toInt())
            if (mask != null) {
                for (i in payload.indices) {
                    payload[i] = (payload[i].toInt() xor mask[i and 3].toInt()).toByte()
                }
            }

            when (opcode) {
                0x8 -> {
                    try { sendFrame(0x8, ByteArray(0)) } catch (_: Exception) {}
                    return
                }
                0x9 -> {
                    try { sendFrame(0xA, payload) } catch (_: Exception) {}
                }
                0xA -> { /* pong 忽略 */ }
                0x1, 0x2 -> {
                    if (fin) {
                        if (opcode == 0x1) dispatch(payload)
                    } else {
                        fragOpcode = opcode
                        frag = java.io.ByteArrayOutputStream()
                        frag.write(payload)
                    }
                }
                0x0 -> {
                    frag.write(payload)
                    if (fin) {
                        if (fragOpcode == 0x1) dispatch(frag.toByteArray())
                        frag = java.io.ByteArrayOutputStream()
                    }
                }
            }
        }
    }

    private fun dispatch(bytes: ByteArray) {
        try {
            val json = JSONObject(String(bytes, Charsets.UTF_8))
            onMessage(json)
        } catch (e: Exception) {
            // 忽略无法解析的消息，连接继续
        }
    }

    private fun readExact(inp: InputStream, n: Int): ByteArray {
        val buf = ByteArray(n)
        var off = 0
        while (off < n) {
            val r = inp.read(buf, off, n - off)
            if (r < 0) throw EOFException("连接被关闭")
            off += r
        }
        return buf
    }

    fun close(code: Int = 1000) {
        isOpen = false
        try { sendFrame(0x8, byteArrayOf((code shr 8).toByte(), code.toByte())) } catch (_: Exception) {}
        try { socket?.close() } catch (_: Exception) {}
        socket = null
    }
}