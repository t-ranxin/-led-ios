"""服务端主程序：连接管理 + 指令处理 + 节拍排程。

所有效果时序都在这里算，手机端只收到「什么时候亮、亮多久、多亮」的事件表。
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

from . import effects as fx
from .frames import FramePlayer, total_of
from .model import MODES, BadRequest, Config, Store
from .ws import Connection, WsClosed, serve_static, upgrade

VERSION = "1.0.0"

HORIZON_MS = 6000          # 每次向手机下发多远的计划
TICK_MS = 120              # 排程循环周期
START_LEAD_MS = 800        # 开始后多久发出第一拍
CHANGE_LEAD_MS = 250       # 参数改动后多久生效（再对齐到下一个拍点）
DEVICE_TIMEOUT_MS = 8000   # 手机静默多久判定掉线
MAX_BEATS_PER_FILL = 96


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class Session:
    """一次节拍会话：beat 0 落在 t0。"""
    id: str
    t0: int
    bpm: float
    beats_per_bar: int
    offset_ms: int

    @property
    def period(self) -> float:
        return 60000.0 / self.bpm

    def beat_time(self, k: int) -> int:
        return int(round(self.t0 + k * self.period))

    def beat_at(self, t: int) -> float:
        return (t - self.t0) / self.period

    def bar_time(self, t: int) -> int:
        """给定时刻之后（含）最近的小节线。"""
        import math
        bar = self.period * max(1, self.beats_per_bar)
        k = math.ceil((t - self.t0) / bar)
        return int(round(self.t0 + k * bar))

    def next_beat(self, t: int) -> int:
        """给定时刻之后（含）最近的拍点。"""
        import math
        k = math.ceil((t - self.t0) / self.period)
        return int(round(self.t0 + k * self.period))


@dataclass
class Slave:
    conn: Connection
    device_id: str
    name: str = ""
    model: str = ""
    brightness: bool = False
    max_level: int = 0
    connected_at: int = 0
    last_seen: int = 0
    status: dict[str, Any] = field(default_factory=dict)
    online: bool = True
    plan_cursor: int = 0
    plan_session: str | None = None


class Planner:
    """节拍时钟 + 计划窗口滚动下发。"""

    def __init__(self, app: "LedServer") -> None:
        self.app = app
        self.session: Session | None = None
        self.running = False
        self.seq = 0
        self.seg: dict[str, Any] | None = None
        self.mode = "beat"                      # "beat" 节拍效果 / "frame" 帧序列
        self.player: FramePlayer | None = None
        self._dirty = False
        self._last_change = 0.0
        self._cache: dict[Any, dict] = {}

    # ---------------- 生命周期 ----------------
    def start(self) -> None:
        cfg = self.app.cfg
        self.seq += 1
        cut = now_ms() + START_LEAD_MS
        self.mode = "beat"
        self.player = None
        self.session = Session(
            id=str(self.seq),
            t0=cut,
            bpm=cfg.tempo.bpm,
            beats_per_bar=cfg.tempo.beats_per_bar,
            offset_ms=cfg.tempo.offset_ms,
        )
        self.seg = self._snapshot_segment()
        self._cache.clear()
        self.running = True
        for s in self.app.slaves.values():
            s.plan_cursor = 0
            s.plan_session = None
        self.app.log(f"开始节拍 · 会话 {self.seq} · {cfg.tempo.bpm:.1f} BPM · {cfg.effect.type}")
        unbound = sorted(d for d in self.app.slaves if cfg.matrix.cell_of(d) is None)
        if unbound:
            head = "、".join(unbound[:6]) + ("…" if len(unbound) > 6 else "")
            self.app.log(f"{len(unbound)} 台在线设备没绑进矩阵，不会跟着闪：{head}")

    def stop(self) -> None:
        if not self.running:
            return
        was = self.mode
        self.running = False
        self.session = None
        self.seg = None
        self.player = None
        self.app.log("停止帧序列" if was == "frame" else "停止节拍")

    def reconfigure(self) -> None:
        """演出中改了参数：等下一个安全时刻重锚，避免把拍子打断。"""
        if not self.running:
            return
        self._dirty = True
        self._last_change = time.monotonic()

    # ---------------- 帧序列 ----------------
    def play_frames(self, seq: dict, frames: dict, cut: int | None = None) -> None:
        """播放/重播一条剧本：绝对时间轴从 cut 起算，手机按原有 cutover 收口。"""
        cfg = self.app.cfg
        geo = cfg.geo()
        cut = cut if cut is not None else (now_ms() + START_LEAD_MS)
        self.seq += 1
        p = FramePlayer()
        p.session_id = str(self.seq)
        p.load(seq.get("steps") or [], frames, cfg.matrix.rows, cfg.matrix.cols,
               geo.pos, cut, name=seq.get("name") or "")
        self.player = p
        self.mode = "frame"
        self.session = None
        self.seg = None
        self._cache.clear()
        self.running = True
        for s in self.app.slaves.values():
            s.plan_cursor = 0
            s.plan_session = None
        self.app.log(f"帧序列 · 会话 {self.seq} · {len(seq.get('steps') or [])} 段 / "
                     f"{p.total}ms · 绑定 {len(geo.pos)} 台")

    def pause_frames(self) -> None:
        if self.mode == "frame" and self.player and self.running and not self.player.paused:
            # 手机只有「换了会话」才会执行 dropAfter，所以暂停也换一个会话号，
            # 否则已经压进手机队列的未来事件会在暂停期间照旧点亮。
            self.seq += 1
            self.player.session_id = str(self.seq)
            self.player.pause(now_ms())
            for s in self.app.slaves.values():
                s.plan_session = None

    def resume_frames(self) -> None:
        if self.mode == "frame" and self.player and self.running and self.player.paused:
            self.seq += 1
            self.player.session_id = str(self.seq)
            self.player.resume(now_ms())
            for s in self.app.slaves.values():
                s.plan_session = None

    def reconfigure(self) -> None:
        """演出中改了参数：等下一个安全时刻重锚，避免把拍子打断。"""
        if not self.running:
            return
        self._dirty = True
        self._last_change = time.monotonic()

    # ---------------- 快照 ----------------
    def _snapshot_segment(self) -> dict[str, Any]:
        cfg = self.app.cfg
        online = list(self.app.slaves.keys())
        return {
            "geo": cfg.geo(online),
            "effect": cfg.effect.type,
            "params": dict(cfg.effect.params),
            "flash": cfg.flash,
            "beats_per_bar": cfg.tempo.beats_per_bar,
            "offset_ms": cfg.tempo.offset_ms,
            "seed": cfg.seed,
            "mute": cfg.flash.preview,
            "online": set(online),
        }

    # ---------------- 排程 ----------------
    def _apply_dirty(self) -> None:
        if not self._dirty or not self.running:
            return
        if (time.monotonic() - self._last_change) * 1000 < 280:
            return
        self._dirty = False
        if self.mode == "frame":
            if self.player:                 # 帧序列没有拍子，几何变了直接重新绑一次
                cfg = self.app.cfg
                self.player.rebind(cfg.matrix.rows, cfg.matrix.cols, cfg.geo().pos, now_ms())
            return
        if not self.session:
            return
        self._reschedule()

    def _reschedule(self) -> None:
        assert self.session
        cfg = self.app.cfg
        old = self.session
        lead = now_ms() + CHANGE_LEAD_MS
        # 改动要尽快生效，又不能把拍子打断：对齐到旧网格的下一个拍点，
        # 并确保留给手机至少 350ms 收新计划（否则这几拍会被当成过期丢掉）。
        cut = old.next_beat(lead)
        horizon_guard = now_ms() + 350
        while cut < horizon_guard:
            cut = old.next_beat(cut + old.period)
        self.seq += 1
        self.session = Session(
            id=str(self.seq),
            t0=cut,
            bpm=cfg.tempo.bpm,
            beats_per_bar=cfg.tempo.beats_per_bar,
            offset_ms=cfg.tempo.offset_ms,
        )
        self.seg = self._snapshot_segment()
        self._cache.clear()
        for s in self.app.slaves.values():
            s.plan_cursor = 0
            s.plan_session = None
        self.app.log(f"参数变更 · 会话 {self.seq} · 从 {cut} 起生效")

    async def loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(TICK_MS / 1000)
                self._apply_dirty()
                if self.running:
                    await self.fill_all()
                    self._prune_cache()
            except asyncio.CancelledError:
                raise
            except Exception as e:      # 排程循环不能挂
                self.app.log(f"[planner] {type(e).__name__}: {e}")

    def _prune_cache(self) -> None:
        if not self.session:
            return
        cur = int(self.session.beat_at(now_ms())) - 2
        for key in [k for k in self._cache if k[1] < cur]:
            self._cache.pop(key, None)

    async def fill_all(self) -> None:
        for slave in list(self.app.slaves.values()):
            try:
                await self.fill(slave)
            except WsClosed:
                pass
            except Exception as e:
                self.app.log(f"[plan] {slave.device_id}: {type(e).__name__}: {e}")

    def _raw(self, k: int) -> dict:
        """某一拍上所有设备的原始效果结果（只算一次）。"""
        cached = self._cache.get(("raw", k))
        if cached is not None:
            return cached
        sess, seg = self.session, self.seg
        out = {}
        if sess and seg:
            out = fx.compute(seg["effect"], seg["params"], seg["geo"], k, sess.period,
                             seg["beats_per_bar"])
            self._cache[("raw", k)] = out
        return out

    def _beat_map(self, k: int) -> dict[str, list]:
        """某一拍上所有设备的最终事件：[id, 绝对时间, 时长, 亮度]。"""
        cached = self._cache.get(("ev", k))
        if cached is not None:
            return cached
        sess, seg = self.session, self.seg
        out: dict[str, list] = {}
        if sess and seg:
            bt = sess.beat_time(k)
            for dev, ev in self._raw(k).items():
                t = bt + seg["offset_ms"] + ev.offset
                dur, level = seg["flash"].for_beat(k, seg["beats_per_bar"])
                if ev.dur is not None:
                    dur = ev.dur
                if ev.level is not None:
                    level = ev.level
                out[dev] = [f"{sess.id}.{k}", int(round(t)), float(dur), int(level)]
            # 同一台设备两次闪光不重叠：用下一次实际点亮的时刻收口
            for dev, item in out.items():
                t = item[1]
                nxt = None
                for gap in range(1, 9):
                    later = self._raw(k + gap).get(dev)
                    if later is not None:
                        nxt = sess.beat_time(k + gap) + seg["offset_ms"] + later.offset
                        break
                limit = (nxt - t - 6) if nxt is not None else sess.period * 0.96
                dur = max(8.0, min(2000.0, item[2], max(8.0, limit)))
                item[2] = int(round(dur))
            self._cache[("ev", k)] = out
        return out

    async def fill(self, slave: Slave) -> None:
        if self.mode == "frame":
            await self._fill_frame(slave)
            return
        sess = self.session
        seg = self.seg
        if not sess or not seg:
            return
        t = now_ms()
        if slave.plan_session != sess.id:
            slave.plan_session = sess.id
            slave.plan_cursor = 0
            # 新会话：通知手机清掉 cutover 之后的旧计划
            await slave.conn.send_json({
                "type": "plan", "session": sess.id, "cutover": sess.t0,
                "mute": seg["mute"], "events": [], "beat": 0,
            })
        if t < sess.t0 - HORIZON_MS:
            return
        events: list[list] = []
        k = slave.plan_cursor
        guard = 0
        while guard < MAX_BEATS_PER_FILL:
            guard += 1
            bt = sess.beat_time(k)
            if bt > t + HORIZON_MS:
                break
            if bt < t - 500:
                k += 1
                continue
            item = self._beat_map(k).get(slave.device_id)
            if item and item[1] >= t - 30:
                events.append(list(item))
            k += 1
        slave.plan_cursor = k
        if events:
            await slave.conn.send_json({
                "type": "plan", "session": sess.id, "cutover": sess.t0,
                "mute": seg["mute"], "events": events, "beat": slave.plan_cursor,
            })

    # ---------------- 帧序列下发 ----------------
    async def _fill_frame(self, slave: Slave) -> None:
        p = self.player
        if p is None:
            return
        t = now_ms()
        if p.finished(t):
            self.running = False
            self.player = None
            self.app.log(f"帧序列结束 · 会话 {p.session_id} · {p.seq_name or '未命名'}")
            await self.app._send_all_slaves({"type": "stop", "at": t})
            return

        # 换会话或暂停/恢复：先发空 plan 带 cutover，让手机把未来事件清掉
        tag = p.session_id + (".pause" if p.paused else "")
        if slave.plan_session != tag:
            slave.plan_session = tag
            slave.plan_cursor = 0
            await slave.conn.send_json({
                "type": "plan", "session": p.session_id, "cutover": p.cut_at(t),
                "mute": self.app.cfg.flash.preview, "events": [], "beat": 0,
            })
        if t < p.t0 - HORIZON_MS:
            return
        events = p.events_for(slave.device_id, t - 150, t + HORIZON_MS)
        if events:
            await slave.conn.send_json({
                "type": "plan", "session": p.session_id, "cutover": p.cut_at(t),
                "mute": self.app.cfg.flash.preview, "events": events,
                "beat": (t - p.t0) // 1000,
            })

    # ---------------- 对外信息 ----------------
    def transport(self) -> dict:
        if not self.running:
            return {"running": False, "session": None, "beat": 0, "phase": 0.0,
                    "cutover": 0, "mode": self.mode,
                    "totalMs": (self.player.total if self.player else 0), "paused": False}
        t = now_ms()
        if self.mode == "frame":
            p = self.player
            if not p:
                return {"running": False, "session": None, "beat": 0, "phase": 0.0,
                        "cutover": 0, "mode": "frame", "totalMs": 0, "paused": False}
            el = p.elapsed(t)
            return {
                "running": True,
                "mode": "frame",
                "session": p.session_id,
                "beat": el // 1000,                 # 复用 beat 字段：帧序列里表示秒
                "phase": round(p.progress(t), 4),
                "cutover": p.t0,
                "beatPeriodMs": 1000,
                "elapsedMs": el,
                "totalMs": p.total,
                "paused": p.paused,
                "name": p.seq_name,
            }
        if not self.session:
            return {"running": False, "session": None, "beat": 0, "phase": 0.0,
                    "cutover": 0, "mode": "beat", "totalMs": 0, "paused": False}
        b = self.session.beat_at(t)
        return {
            "running": True,
            "mode": "beat",
            "session": self.session.id,
            "beat": int(b // 1),
            "phase": round(b - (b // 1), 4),
            "cutover": self.session.t0,
            "beatPeriodMs": round(self.session.period, 3),
        }


class LedServer:
    def __init__(self, cfg: Config, store: Store, static_dir: str) -> None:
        self.cfg = cfg
        self.store = store
        self.static_dir = static_dir
        self.masters: set[Connection] = set()
        self.slaves: dict[str, Slave] = {}
        self.planner = Planner(self)
        self._tasks: list[asyncio.Task] = []
        self._state_dirty = True
        self._need_save = False
        self._taps: list[float] = []
        self._started = time.time()
        self.port = 8765

    # ---------------- 日志 ----------------
    def log(self, msg: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}")

    # ---------------- 连接入口 ----------------
    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                import socket as _s
                sock.setsockopt(_s.IPPROTO_TCP, _s.TCP_NODELAY, 1)
            except Exception:
                pass
        head = None
        try:
            from .ws import _read_http_head
            head = await _read_http_head(reader)
            if head is None:
                writer.close()
                return
            request_line, headers = head
            parts = request_line.split(" ")
            method = parts[0].upper() if parts else "GET"
            path = parts[1] if len(parts) > 1 else "/"
            if path.split("?")[0] in ("/ws", "/"):
                if path.split("?")[0] == "/ws":
                    conn = await upgrade(reader, writer, request_line, headers)
                    if conn is None:
                        writer.close()
                        return
                    await self._session(conn)
                    return
            await serve_static(writer, method, path, self.static_dir)
            writer.close()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception as e:
            self.log(f"[http] {type(e).__name__}: {e}")
            try:
                writer.close()
            except Exception:
                pass

    async def _session(self, conn: Connection) -> None:
        peer = conn.peer[0] if conn.peer else "?"
        try:
            first = True
            async for raw in conn.messages():
                if first:
                    first = False
                try:
                    msg = json.loads(raw)
                    if not isinstance(msg, dict):
                        continue
                    await self._dispatch(conn, msg)
                except json.JSONDecodeError:
                    await conn.send_json({"type": "error", "error": "JSON 解析失败"})
                except WsClosed:
                    break
                except Exception as e:
                    self.log(f"[msg] {peer}: {type(e).__name__}: {e}")
                    try:
                        await conn.send_json({"type": "error", "error": str(e)})
                    except Exception:
                        break
        finally:
            await self._drop(conn)

    async def _drop(self, conn: Connection) -> None:
        self.masters.discard(conn)
        if conn.device_id and conn.device_id in self.slaves:
            s = self.slaves[conn.device_id]
            if s.conn is conn:
                del self.slaves[conn.device_id]
                self.log(f"设备离线 · {s.device_id}（{s.name}）")
                if self.planner.running:
                    self.planner.reconfigure()
        conn.closed = True
        try:
            conn.writer.close()
        except Exception:
            pass
        self.mark_dirty()

    # ---------------- 消息分发 ----------------
    async def _dispatch(self, conn: Connection, msg: dict) -> None:
        t = msg.get("type")
        if t == "hello":
            await self._hello(conn, msg)
        elif t == "ping":
            await conn.send_json({"type": "pong", "id": msg.get("id"), "t0": msg.get("t0"),
                                  "t1": now_ms()})
        elif t == "status":
            await self._status(conn, msg)
        elif t == "cmd":
            await self._command(conn, msg)
        elif t == "tap":
            await self._tap(conn)
        else:
            await conn.send_json({"type": "error", "error": f"未知消息类型 {t}"})

    async def _hello(self, conn: Connection, msg: dict) -> None:
        role = msg.get("role")
        if role == "master":
            conn.role = "master"
            self.masters.add(conn)
            name = msg.get("name") or (conn.peer[0] if conn.peer else "master")
            self.log(f"主控接入 · {name}")
            await conn.send_json({"type": "welcome", "role": "master", "version": VERSION,
                                  "serverTime": now_ms(), "serverId": f"{self._lan_ip()}:{self.port}"})
            await self.push_state(conn)
            return
        if role == "slave":
            dev = str(msg.get("deviceId") or "").strip()[:16]
            if not dev:
                await conn.send_json({"type": "error", "error": "缺少 deviceId"})
                await conn.close(4001)
                return
            old = self.slaves.get(dev)
            if old and old.conn is not conn:
                try:
                    await old.conn.send_json({"type": "kicked", "reason": "同编号设备已重新接入"})
                    await old.conn.close(4002)
                except Exception:
                    pass
                self.log(f"设备编号冲突，踢掉旧连接 · {dev}")
            torch = msg.get("torch") or {}
            sl = Slave(
                conn=conn,
                device_id=dev,
                name=str(msg.get("name") or dev)[:24],
                model=str(msg.get("model") or "")[:40],
                brightness=bool(torch.get("brightness")),
                max_level=int(torch.get("maxLevel") or 0),
                connected_at=now_ms(),
                last_seen=now_ms(),
            )
            conn.role = "slave"
            conn.device_id = dev
            self.slaves[dev] = sl
            self.cfg.touch_device(dev, name=sl.name, model=sl.model,
                                  brightness=sl.brightness, maxLevel=sl.max_level)
            self.log(f"设备上线 · {dev}（{sl.name}）亮度分级={sl.brightness} max={sl.max_level}")
            await conn.send_json({
                "type": "welcome", "role": "slave", "version": VERSION,
                "serverTime": now_ms(), "heartbeatMs": 1000,
                "config": self._slave_config(),
                "transport": self.planner.transport(),
            })
            self.mark_dirty()
            self.save_soon()
            self.planner.reconfigure()      # 新设备可能没进矩阵，重新取一次几何
            return
        await conn.send_json({"type": "error", "error": "role 必须是 master 或 slave"})

    def _slave_config(self) -> dict:
        cfg = self.cfg
        return {
            "tempo": cfg.tempo.to_dict(),
            "flash": cfg.flash.to_dict(),
            "effect": {"type": cfg.effect.type,
                       "name": fx.EFFECT_MAP.get(cfg.effect.type, {}).get("name", cfg.effect.type)},
            "matrix": {"rows": cfg.matrix.rows, "cols": cfg.matrix.cols},
        }

    async def _status(self, conn: Connection, msg: dict) -> None:
        if not conn.device_id:
            return
        sl = self.slaves.get(conn.device_id)
        if not sl or sl.conn is not conn:
            return
        was_offline = not sl.online
        sl.last_seen = now_ms()
        sl.online = True
        sl.status = {k: msg.get(k) for k in ("fired", "pending", "avgErrorMs", "lastErrorMs",
                                             "torchOk", "running", "rtt", "clockReady",
                                             "dropped", "late", "version", "battery")}
        torch = msg.get("torch")
        if isinstance(torch, dict):
            sl.brightness = bool(torch.get("brightness", sl.brightness))
            sl.max_level = int(torch.get("maxLevel", sl.max_level) or 0)
        if was_offline:
            self.log(f"设备恢复 · {sl.device_id}")
        self._state_dirty = True

    async def _tap(self, conn: Connection) -> None:
        t = time.monotonic()
        if self._taps and (t - self._taps[-1]) > 2.5:
            self._taps = []
        self._taps.append(t)
        self._taps = self._taps[-9:]
        if len(self._taps) < 2:
            await conn.send_json({"type": "tapResult", "bpm": self.cfg.tempo.bpm,
                                  "taps": len(self._taps)})
            return
        gaps = [self._taps[i + 1] - self._taps[i] for i in range(len(self._taps) - 1)]
        gaps = sorted(gaps[len(gaps) // 3:])          # 丢掉最前面几个不稳的
        med = gaps[len(gaps) // 2]
        bpm = 60.0 / med if med > 0 else self.cfg.tempo.bpm
        while bpm < 70:
            bpm *= 2
        while bpm > 200:
            bpm /= 2
        bpm = max(40.0, min(240.0, bpm))
        self.cfg.tempo.bpm = round(bpm, 1)
        self.planner.reconfigure()
        self.mark_dirty()
        self.save_soon()
        await conn.send_json({"type": "tapResult", "bpm": self.cfg.tempo.bpm,
                              "taps": len(self._taps)})
        await self.broadcast_state()

    # ---------------- 指令 ----------------
    async def _command(self, conn: Connection, msg: dict) -> None:
        if conn.role != "master":
            await conn.send_json({"type": "cmdResult", "reqId": msg.get("reqId"), "ok": False,
                                  "error": "仅主控可下发指令，请先发送 hello(master)"})
            return
        action = msg.get("action")
        payload = msg.get("payload") or {}
        req = msg.get("reqId")
        try:
            data = await self._run_command(action, payload)
            await conn.send_json({"type": "cmdResult", "reqId": req, "ok": True, "data": data})
            await self.broadcast_state()
        except BadRequest as e:
            await conn.send_json({"type": "cmdResult", "reqId": req, "ok": False, "error": str(e)})
        except Exception as e:
            self.log(f"[cmd] {action}: {type(e).__name__}: {e}")
            await conn.send_json({"type": "cmdResult", "reqId": req, "ok": False,
                                  "error": f"{type(e).__name__}: {e}"})

    async def _run_command(self, action: str, p: dict) -> Any:
        cfg = self.cfg
        if action == "matrix.set":
            cfg.matrix.apply(p)
        elif action == "matrix.resize":
            cfg.matrix.resize(int(p.get("rows", cfg.matrix.rows)), int(p.get("cols", cfg.matrix.cols)))
        elif action == "matrix.bind":
            r, c = int(p["row"]), int(p["col"])
            dev = str(p["deviceId"])
            occupant = cfg.matrix.occupant(r, c)
            if occupant and occupant != dev:
                cfg.matrix.unbind(occupant)       # 顶掉占位者，避免一处两台
            cfg.matrix.bind(dev, r, c)
        elif action == "matrix.unbind":
            cfg.matrix.unbind(str(p["deviceId"]))
        elif action == "matrix.clear":
            cfg.matrix.clear()
        elif action == "matrix.swap":
            a, b = str(p["a"]), str(p["b"])
            ca, cb = cfg.matrix.cell_of(a), cfg.matrix.cell_of(b)
            if not ca or not cb:
                raise BadRequest("两台设备都必须已在矩阵中")
            cfg.matrix.layout[f"{ca[0]}-{ca[1]}"] = b
            cfg.matrix.layout[f"{cb[0]}-{cb[1]}"] = a
        elif action == "matrix.autofill":
            self._autofill()
        elif action == "tempo.set":
            cfg.tempo.apply(p)
            self.planner.reconfigure()
            await self._push_config()
        elif action == "flash.set":
            cfg.flash.apply(p)
            self.planner.reconfigure()
            await self._push_config()
        elif action == "effect.set":
            cfg.effect.apply(p)
            self.planner.reconfigure()
            await self._push_config()
        elif action == "seed.set":
            cfg.seed = int(p.get("seed", cfg.seed)) & 0x7FFFFFFF
            cfg.effect.params["seed"] = cfg.seed
            self.planner.reconfigure()
        elif action == "transport.start":
            if cfg.mode == "frame":
                raise BadRequest("现在是帧序列模式，请在帧序列卡片里点「播放」")
            if not self.planner.running:
                self.planner.start()
                await self._send_all_slaves({"type": "transport", "running": True,
                                             "config": self._slave_config()})
        elif action == "transport.stop":
            self.planner.stop()
            await self._send_all_slaves({"type": "stop", "at": now_ms()})
        elif action == "panic":
            self.planner.stop()
            await self._send_all_slaves({"type": "stop", "at": now_ms()})
            self.log("急停：全部闪光关闭")
        # ---------------- 模式与帧序列 ----------------
        elif action == "mode.set":
            mode = str(p.get("mode") or "")
            if mode not in MODES:
                raise BadRequest("模式只能是 beat 或 frame")
            if cfg.mode != mode:
                # 用户主动切换：直接收口，另一套的待执行事件全部作废
                self.planner.stop()
                await self._send_all_slaves({"type": "stop", "at": now_ms()})
            cfg.mode = mode
            self.planner.mode = mode
            self.planner.player = None
            self.log(f"运行模式 · {'帧序列' if mode == 'frame' else '节拍效果'}")
        elif action == "pack.new":
            pid = cfg.new_pack(str(p.get("name") or ""))
            self.store.save(cfg)
            return {"id": pid}
        elif action == "pack.rename":
            cfg.rename_pack(str(p.get("name") or ""), str(p.get("id") or "") or None)
            self.store.save(cfg)
        elif action == "pack.load":
            cfg.use_pack(str(p.get("id") or ""))
            self.store.save(cfg)
        elif action == "pack.delete":
            cfg.delete_pack(str(p.get("id") or ""))
            self.store.save(cfg)
        elif action == "frame.draw":
            fid = cfg.put_frame(str(p.get("id") or ""), str(p.get("name") or ""),
                                p.get("cells") or [])
            self.store.save(cfg)
            return {"id": fid}
        elif action == "frame.delete":
            cfg.delete_frame(str(p.get("id") or ""))
            self.store.save(cfg)
        elif action == "seq.save":
            sid = cfg.save_sequence(str(p.get("id") or ""), str(p.get("name") or ""),
                                    p.get("steps") or [])
            self.store.save(cfg)
            return {"id": sid}
        elif action == "seq.load":
            seq = cfg.sequence(str(p.get("id") or ""))
            if not seq:
                raise BadRequest("剧本不存在")
            return {"id": str(p.get("id")), "name": seq.get("name"), "pack": seq.get("pack"),
                    "steps": [dict(s) for s in seq.get("steps") or []]}
        elif action == "seq.delete":
            cfg.delete_sequence(str(p.get("id") or ""))
            self.store.save(cfg)
        elif action in ("frame.play", "frame.replay"):
            sid = str(p.get("id") or "")
            seq = cfg.sequence(sid)
            if not seq:
                raise BadRequest("剧本不存在，先在序列里保存一条")
            if not seq.get("steps"):
                raise BadRequest("剧本是空的")
            cfg.mode = "frame"
            self.planner.play_frames(seq, cfg.frames_of(seq.get("pack")))
            await self._push_config()
        elif action == "frame.pause":
            self.planner.pause_frames()
        elif action == "frame.resume":
            self.planner.resume_frames()
        elif action == "frame.stop":
            self.planner.stop()
            await self._send_all_slaves({"type": "stop", "at": now_ms()})
        elif action == "device.test":
            dev = str(p.get("deviceId"))
            sl = self.slaves.get(dev)
            if not sl:
                raise BadRequest("设备不在线")
            dur = int(p.get("durationMs") or cfg.flash.duration_ms)
            level = int(p.get("level") if p.get("level") is not None else cfg.flash.level)
            at = now_ms() + 350
            await sl.conn.send_json({"type": "test", "id": f"t{at}", "at": at,
                                     "dur": dur, "level": level})
        elif action == "preset.save":
            cfg.save_preset(str(p.get("name", "")))
            self.store.save(cfg)
        elif action == "preset.load":
            cfg.load_preset(str(p.get("name", "")))
            self.planner.reconfigure()
            self.save_soon()
        elif action == "preset.delete":
            cfg.delete_preset(str(p.get("name", "")))
            self.store.save(cfg)
        else:
            raise BadRequest(f"未知指令 {action}")

        self.mark_dirty()
        if action in ("tempo.set", "flash.set", "effect.set", "seed.set"):
            self.save_soon()
        elif action.startswith("matrix") or action.startswith("preset"):
            self.save_soon()
            if self.planner.mode == "frame":     # 播放中改矩阵：让新绑的机器接上
                self.planner.reconfigure()
        return None

    def _autofill(self) -> None:
        """把未绑定的在线设备按编号顺序填进空格子。"""
        m = self.cfg.matrix
        used = set(m.layout.values())
        cells = [(r, c) for r in range(m.rows) for c in range(m.cols) if f"{r}-{c}" not in m.layout]
        candidates = [d for d in self.slaves.keys() if d not in used]
        candidates.sort()
        for dev, (r, c) in zip(candidates, cells):
            m.layout[f"{r}-{c}"] = dev

    async def _send_all_slaves(self, obj: dict) -> None:
        for s in list(self.slaves.values()):
            try:
                await s.conn.send_json(obj)
            except Exception:
                pass

    async def _push_config(self) -> None:
        """参数变化后立刻把最新配置推给所有从机。

        节拍表是提前 6 秒下发的，光靠新 plan 生效会有几秒延迟；
        预演开关、亮度这类"立刻可见"的参数必须单独推一次。
        """
        await self._send_all_slaves({"type": "transport", "running": self.planner.running,
                                     "config": self._slave_config()})

    # ---------------- 状态广播 ----------------
    def mark_dirty(self) -> None:
        self._state_dirty = True

    def save_soon(self) -> None:
        self._need_save = True

    def snapshot(self) -> dict:
        cfg = self.cfg
        devices = []
        for dev in sorted(set(list(cfg.devices.keys()) + list(self.slaves.keys()))):
            sl = self.slaves.get(dev)
            rec = cfg.devices.get(dev, {})
            cell = cfg.matrix.cell_of(dev)
            st = sl.status if sl else {}
            devices.append({
                "id": dev,
                "name": (sl.name if sl else rec.get("name")) or dev,
                "online": bool(sl and sl.online),
                "model": (sl.model if sl else rec.get("model")) or "",
                "brightness": bool(sl.brightness if sl else rec.get("brightness")),
                "maxLevel": int(sl.max_level if sl else rec.get("maxLevel") or 0),
                "position": [cell[0], cell[1]] if cell else None,
                "lastSeen": sl.last_seen if sl else int(rec.get("lastSeen") or 0),
                "fired": int(st.get("fired") or 0) if sl else 0,
                "avgErrorMs": st.get("avgErrorMs") if sl else None,
                "pending": int(st.get("pending") or 0) if sl else 0,
                "clockReady": bool(st.get("clockReady")) if sl else False,
                "rtt": st.get("rtt") if sl else None,
                "torchOk": st.get("torchOk") if sl else None,
                "clock": now_ms() - sl.last_seen if sl else None,
            })
        state = cfg.to_dict()
        state["devices"] = devices
        state["transport"] = self.planner.transport()
        state["serverTime"] = now_ms()
        state["version"] = VERSION
        state["clients"] = {"master": len(self.masters), "slave": len(self.slaves)}
        state["lanIp"] = self._lan_ip()
        state["port"] = getattr(self, "port", 8765)
        state["serverUptime"] = int(time.time() - self._started)
        return state

    async def push_state(self, conn: Connection) -> None:
        try:
            await conn.send_json({"type": "state", "state": self.snapshot()})
        except Exception:
            pass

    async def broadcast_state(self) -> None:
        if not self.masters:
            return
        payload = {"type": "state", "state": self.snapshot()}
        for conn in list(self.masters):
            try:
                await conn.send_json(payload)
            except Exception:
                self.masters.discard(conn)
        self._state_dirty = False

    # ---------------- 后台循环 ----------------
    async def housekeeping(self) -> None:
        last_save = 0.0
        while True:
            try:
                await asyncio.sleep(0.5)
                t = now_ms()
                for dev, sl in list(self.slaves.items()):
                    if sl.online and t - sl.last_seen > DEVICE_TIMEOUT_MS:
                        sl.online = False
                        self._state_dirty = True
                        self.log(f"设备超时 · {dev}（{t - sl.last_seen}ms 无心跳）")
                # 节拍相位要持续刷新，主控才能画脉冲
                if self.masters:
                    await self.broadcast_state()
                if self._need_save and time.monotonic() - last_save > 2:
                    last_save = time.monotonic()
                    self._need_save = False
                    self.store.save(self.cfg)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.log(f"[house] {type(e).__name__}: {e}")

    def _lan_ip(self) -> str:
        import socket as _s
        ip = "127.0.0.1"
        try:
            s = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            s.close()
        except Exception:
            try:
                ip = _s.gethostbyname(_s.gethostname())
            except Exception:
                pass
        return ip