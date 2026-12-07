package com.ledsync.slave

import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.SocketTimeoutException

/**
 * 配网相关的两件小事：解析二维码 / 广播发现服务端。
 *
 * 二维码内容约定为 `ledsync://192.168.1.13:8765`，同时也兼容
 * `http://ip:port/`、`ws://ip:port/ws` 和裸的 `ip:port`——现场扫到什么都能用。
 */
object Setup {

    private const val DISCOVERY_PORT = 8766

    /** 解析出 (host, port)；解析不了返回 null。 */
    fun parseAddress(raw: String?): Pair<String, Int>? {
        if (raw.isNullOrBlank()) return null
        var s = raw.trim()
        s = s.substringBefore('\n').trim()

        // 去掉协议前缀
        val schemeIdx = s.indexOf("://")
        if (schemeIdx >= 0) {
            s = s.substring(schemeIdx + 3)
        }
        // 去掉路径与查询串
        s = s.substringBefore('/').substringBefore('?').substringBefore('#')
        if (s.isBlank()) return null

        val hostPart: String
        val portPart: String?
        if (s.startsWith("[")) {                       // IPv6 形式 [::1]:8765
            val end = s.indexOf(']')
            if (end < 0) return null
            hostPart = s.substring(1, end)
            portPart = s.substring(end + 1).removePrefix(":")
        } else {
            val colon = s.lastIndexOf(':')
            if (colon > 0 && s.indexOf(':') == colon) {
                hostPart = s.substring(0, colon)
                portPart = s.substring(colon + 1)
            } else {
                hostPart = s
                portPart = null
            }
        }
        if (hostPart.isBlank()) return null
        val port = portPart?.toIntOrNull() ?: 8765
        if (port !in 1..65535) return null
        return hostPart to port
    }

    /** 局域网广播找服务端：返回 (host, port)，找不到返回 null。必须放在后台线程。 */
    fun discover(timeoutMs: Int = 1800): Pair<String, Int>? {
        var socket: DatagramSocket? = null
        try {
            socket = DatagramSocket().apply {
                broadcast = true
                soTimeout = 400
                reuseAddress = true
            }
            val payload = "LEDSYNC?".toByteArray(Charsets.US_ASCII)
            val addr = InetAddress.getByName("255.255.255.255")
            socket.send(DatagramPacket(payload, payload.size, addr, DISCOVERY_PORT))

            val deadline = System.currentTimeMillis() + timeoutMs
            val buf = ByteArray(512)
            while (System.currentTimeMillis() < deadline) {
                val packet = DatagramPacket(buf, buf.size)
                try {
                    socket.receive(packet)
                } catch (e: SocketTimeoutException) {
                    continue
                }
                val text = String(packet.data, 0, packet.length, Charsets.UTF_8)
                val obj = runCatching { JSONObject(text) }.getOrNull() ?: continue
                if (obj.optString("type") != "ledsync") continue
                val host = obj.optString("host")
                val port = obj.optInt("port", 0)
                if (host.isNotBlank() && port in 1..65535) return host to port
            }
        } catch (e: Exception) {
            return null
        } finally {
            try {
                socket?.close()
            } catch (_: Exception) {
            }
        }
        return null
    }

    /** 直连探测：能建立 TCP 就算这台服务端可用，用于广播被网络策略挡住时的兜底。 */
    fun probe(host: String, port: Int, timeoutMs: Int = 800): Boolean {
        return try {
            java.net.Socket().use { s ->
                s.connect(InetSocketAddress(host, port), timeoutMs)
                true
            }
        } catch (e: Exception) {
            false
        }
    }
}