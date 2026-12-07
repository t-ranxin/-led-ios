"""极简 HTTP + WebSocket 服务端（RFC6455 子集，零第三方依赖）。

为什么自己写：
    现场是离线局域网，部署机器上不一定有 pip 源。整个服务端只依赖标准库，
    拷过去 `python main.py` 就能跑，不用装任何包。

支持的 WebSocket 子集：
    · RFC6455 握手（版本 13）
    · 文本 / 二进制 / 分片消息、ping / pong、close
    · 客户端掩码校验、64KB 消息上限
    · 写操作串行化（同一连接不会交错出帧）
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import struct
from typing import Any

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 64 * 1024

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".webmanifest": "application/manifest+json",
    ".txt": "text/plain; charset=utf-8",
}


class WsClosed(Exception):
    pass


class Connection:
    """一条已升级的 WebSocket 连接。"""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, path: str) -> None:
        self.reader = reader
        self.writer = writer
        self.path = path
        self.closed = False
        self.peer = writer.get_extra_info("peername")
        self._wlock = asyncio.Lock()
        self.role: str | None = None
        self.device_id: str | None = None
        self.meta: dict[str, Any] = {}

    # ---------------- 发送 ----------------
    async def send_json(self, obj: Any) -> None:
        await self.send_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))

    async def send_text(self, text: str) -> None:
        await self._send_frame(0x1, text.encode("utf-8"))

    async def ping(self) -> None:
        await self._send_frame(0x9, b"")

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self.closed:
            raise WsClosed()
        n = len(payload)
        if n < 126:
            header = struct.pack("!BB", 0x80 | opcode, n)
        elif n < 65536:
            header = struct.pack("!BBH", 0x80 | opcode, 126, n)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, 127, n)
        async with self._wlock:
            try:
                self.writer.write(header + payload)
                await self.writer.drain()
            except (ConnectionError, asyncio.CancelledError):
                self.closed = True
                raise WsClosed()

    async def close(self, code: int = 1000) -> None:
        if self.closed:
            return
        try:
            await self._send_frame(0x8, struct.pack("!H", code))
        except Exception:
            pass
        self.closed = True
        try:
            self.writer.close()
        except Exception:
            pass

    # ---------------- 接收 ----------------
    async def messages(self):
        """异步迭代收到的文本消息；二进制消息忽略。"""
        frag_opcode = 0
        frag_buf = b""
        try:
            while True:
                b1, b2 = await self.reader.readexactly(2)
                fin = bool(b1 & 0x80)
                opcode = b1 & 0x0F
                masked = bool(b2 & 0x80)
                length = b2 & 0x7F
                if length == 126:
                    length = struct.unpack("!H", await self.reader.readexactly(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
                if length > MAX_MESSAGE:
                    raise WsClosed("message too big")
                mask = await self.reader.readexactly(4) if masked else b""
                payload = await self.reader.readexactly(length) if length else b""
                if masked:
                    payload = bytes(v ^ mask[i & 3] for i, v in enumerate(payload))

                if opcode == 0x8:                     # close
                    try:
                        await self._send_frame(0x8, b"")
                    except Exception:
                        pass
                    break
                if opcode == 0x9:                     # ping
                    await self._send_frame(0xA, payload)
                    continue
                if opcode == 0xA:                     # pong
                    continue
                if opcode in (0x1, 0x2):
                    if fin:
                        if opcode == 0x1:
                            yield payload.decode("utf-8", "replace")
                        continue
                    frag_opcode, frag_buf = opcode, payload
                    continue
                if opcode == 0x0:                     # continuation
                    frag_buf += payload
                    if len(frag_buf) > MAX_MESSAGE:
                        raise WsClosed("message too big")
                    if fin:
                        if frag_opcode == 0x1:
                            yield frag_buf.decode("utf-8", "replace")
                        frag_opcode, frag_buf = 0, b""
                    continue
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self.closed = True


# --------------------------------------------------------------------------
# HTTP 部分
# --------------------------------------------------------------------------

async def _read_http_head(reader: asyncio.StreamReader) -> tuple[str, list[str]] | None:
    try:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
        return None
    text = raw.decode("latin-1")
    lines = text.split("\r\n")
    if not lines or not lines[0]:
        return None
    return lines[0], lines[1:]


async def upgrade(reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                  request_line: str, headers: list[str]) -> Connection | None:
    hdrs: dict[str, str] = {}
    for line in headers:
        if ":" in line:
            k, v = line.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    key = hdrs.get("sec-websocket-key")
    if not key:
        return None
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    resp = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    )
    writer.write(resp.encode())
    await writer.drain()
    path = request_line.split(" ")[1] if len(request_line.split(" ")) > 1 else "/ws"
    return Connection(reader, writer, path)


async def serve_static(writer: asyncio.StreamWriter, method: str, path: str, root: str) -> None:
    if "?" in path:
        path = path.split("?", 1)[0]
    if path in ("", "/"):
        path = "/index.html"
    rel = os.path.normpath(path.lstrip("/")).replace("\\", "/")
    if rel.startswith("..") or os.path.isabs(rel):
        rel = "index.html"
    full = os.path.join(root, rel)
    if not os.path.abspath(full).startswith(os.path.abspath(root)):
        full = os.path.join(root, "index.html")
    if not os.path.isfile(full):
        body = b"404 Not Found"
        writer.write(
            b"HTTP/1.1 404 Not Found\r\nContent-Type: text/plain; charset=utf-8\r\n"
            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
        )
        await writer.drain()
        return
    with open(full, "rb") as f:
        data = f.read()
    ext = os.path.splitext(full)[1].lower()
    ctype = CONTENT_TYPES.get(ext, "application/octet-stream")
    head = (
        "HTTP/1.1 200 OK\r\n"
        f"Content-Type: {ctype}\r\n"
        f"Content-Length: {len(data)}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n\r\n"
    )
    writer.write(head.encode())
    if method != "HEAD":
        writer.write(data)
    await writer.drain()