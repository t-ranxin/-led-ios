"""服务端配置模型：矩阵、节拍、闪光、效果、设备档案、预设。"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

from . import effects as fx
from . import frames as frx

MATRIX_PRESETS = [(4, 4), (4, 6), (5, 6), (3, 4), (2, 4), (6, 8)]
BPM_MIN, BPM_MAX = 40.0, 240.0
MODES = ("beat", "frame")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


class BadRequest(Exception):
    pass


@dataclass
class Tempo:
    bpm: float = 120.0
    beats_per_bar: int = 4
    offset_ms: int = 0          # 全局时间偏移，用来对齐背景音乐

    @property
    def beat_period(self) -> float:
        return 60000.0 / max(BPM_MIN, min(BPM_MAX, self.bpm))

    def to_dict(self) -> dict:
        return {"bpm": round(self.bpm, 2), "beatsPerBar": self.beats_per_bar,
                "offsetMs": self.offset_ms, "beatPeriodMs": round(self.beat_period, 3)}

    def apply(self, p: dict) -> None:
        if "bpm" in p:
            self.bpm = _clamp(float(p["bpm"]), BPM_MIN, BPM_MAX)
        if "beatsPerBar" in p:
            self.beats_per_bar = int(_clamp(int(p["beatsPerBar"]), 1, 16))
        if "offsetMs" in p:
            self.offset_ms = int(_clamp(float(p["offsetMs"]), -500, 500))


@dataclass
class Flash:
    duration_ms: int = 90
    level: int = 100            # 0-100 %
    downbeat_enabled: bool = False
    downbeat_level: int = 100
    downbeat_duration_ms: int = 140
    preview: bool = False       # 预演：节拍照跑，灯不亮

    def to_dict(self) -> dict:
        return {
            "durationMs": self.duration_ms,
            "level": self.level,
            "downbeat": {
                "enabled": self.downbeat_enabled,
                "level": self.downbeat_level,
                "durationMs": self.downbeat_duration_ms,
            },
            "preview": self.preview,
        }

    def apply(self, p: dict) -> None:
        if "durationMs" in p:
            self.duration_ms = int(_clamp(float(p["durationMs"]), 10, 1000))
        if "level" in p:
            self.level = int(_clamp(float(p["level"]), 0, 100))
        if "preview" in p:
            self.preview = bool(p["preview"])
        db = p.get("downbeat")
        if isinstance(db, dict):
            if "enabled" in db:
                self.downbeat_enabled = bool(db["enabled"])
            if "level" in db:
                self.downbeat_level = int(_clamp(float(db["level"]), 0, 100))
            if "durationMs" in db:
                self.downbeat_duration_ms = int(_clamp(float(db["durationMs"]), 10, 1000))

    def for_beat(self, beat: int, beats_per_bar: int) -> tuple[int, int]:
        """返回该拍的 (时长, 亮度)。"""
        if self.downbeat_enabled and beats_per_bar > 0 and beat % beats_per_bar == 0:
            return self.downbeat_duration_ms, self.downbeat_level
        return self.duration_ms, self.level


@dataclass
class Matrix:
    rows: int = 4
    cols: int = 6
    layout: dict[str, str] = field(default_factory=dict)   # "r-c" -> deviceId

    def to_dict(self) -> dict:
        return {"rows": self.rows, "cols": self.cols, "layout": dict(self.layout)}

    def apply(self, p: dict) -> None:
        rows = int(_clamp(int(p.get("rows", self.rows)), 1, 12))
        cols = int(_clamp(int(p.get("cols", self.cols)), 1, 12))
        raw = p.get("layout")
        self.rows, self.cols = rows, cols
        if isinstance(raw, dict):
            layout: dict[str, str] = {}
            seen: set[str] = set()
            for key, dev in raw.items():
                if not isinstance(dev, str) or not dev or dev in seen:
                    continue
                try:
                    r_s, c_s = str(key).split("-")
                    r, c = int(r_s), int(c_s)
                except Exception:
                    continue
                if 0 <= r < rows and 0 <= c < cols:
                    layout[f"{r}-{c}"] = dev
                    seen.add(dev)
            self.layout = layout
        else:
            # 只改尺寸：保留仍在范围内的绑定
            self.layout = {k: v for k, v in self.layout.items()
                           if int(k.split("-")[0]) < rows and int(k.split("-")[1]) < cols}

    def resize(self, rows: int, cols: int) -> None:
        rows = int(_clamp(rows, 1, 12))
        cols = int(_clamp(cols, 1, 12))
        self.layout = {k: v for k, v in self.layout.items()
                       if int(k.split("-")[0]) < rows and int(k.split("-")[1]) < cols}
        self.rows, self.cols = rows, cols

    def cell_of(self, device_id: str) -> tuple[int, int] | None:
        for key, dev in self.layout.items():
            if dev == device_id:
                r, c = key.split("-")
                return int(r), int(c)
        return None

    def occupant(self, r: int, c: int) -> str | None:
        return self.layout.get(f"{r}-{c}")

    def bind(self, device_id: str, r: int, c: int) -> None:
        if not (0 <= r < self.rows and 0 <= c < self.cols):
            raise BadRequest("超出矩阵范围")
        if not device_id:
            raise BadRequest("设备编号为空")
        for key, dev in list(self.layout.items()):
            if dev == device_id:
                del self.layout[key]
        self.layout[f"{r}-{c}"] = device_id

    def unbind(self, device_id: str) -> None:
        for key, dev in list(self.layout.items()):
            if dev == device_id:
                del self.layout[key]

    def clear(self) -> None:
        self.layout.clear()


@dataclass
class Effect:
    type: str = "sync"
    params: dict[str, Any] = field(default_factory=lambda: fx.default_params("sync"))

    def to_dict(self) -> dict:
        return {"type": self.type, "params": dict(self.params)}

    def apply(self, p: dict) -> None:
        t = p.get("type", self.type)
        if t not in fx.EFFECT_MAP:
            raise BadRequest(f"未知效果：{t}")
        if t != self.type:
            self.type = t
            self.params = fx.default_params(t)
        merged = dict(self.params)
        merged.update(p.get("params") or {})
        self.params = fx.normalize_params(self.type, merged)


class Config:
    """整套演出配置（矩阵 + 节拍 + 闪光 + 效果 + 随机种子）。"""

    def __init__(self) -> None:
        self.matrix = Matrix(4, 6)
        self.tempo = Tempo()
        self.flash = Flash()
        self.effect = Effect()
        self.seed = 7
        self.devices: dict[str, dict] = {}      # 设备档案（含离线）
        self.presets: dict[str, dict] = {}
        # ---- 帧序列：运行模式 + 图案包 + 剧本（与上面两套完全独立） ----
        self.mode = "beat"                      # "beat" | "frame"
        self.packs: dict[str, dict] = {}        # packId -> {name, updatedAt, frames:[Frame]}
        self.current_pack = ""
        self.sequences: dict[str, dict] = {}    # seqId -> {name, pack, updatedAt, steps:[...]}
        self.frames_ver = 0                     # 帧数据版本号，落盘时用它判断要不要重写

    # ---------------- 序列化 ----------------
    def to_dict(self) -> dict:
        return {
            "matrix": self.matrix.to_dict(),
            "tempo": self.tempo.to_dict(),
            "flash": self.flash.to_dict(),
            "effect": self.effect.to_dict(),
            "seed": self.seed,
            "devices": self.devices,
            "presets": [{"name": n, "savedAt": v.get("savedAt", 0)} for n, v in self.presets.items()],
            "matrixPresets": [{"rows": r, "cols": c} for r, c in MATRIX_PRESETS],
            "effects": fx.catalog(),
            "mode": self.mode,
            "framePacks": [{"id": pid, "name": p.get("name") or pid,
                            "frames": len(p.get("frames") or [])}
                           for pid, p in self.packs.items()],
            "currentPack": self.current_pack,
            "frames": [dict(f) for f in (self.pack() or {}).get("frames") or []],
            "frameCanvas": {"rows": frx.FRAME_ROWS, "cols": frx.FRAME_COLS},
            "sequences": [{"id": sid, "name": s.get("name") or sid,
                           "pack": s.get("pack") or "",
                           "steps": len(s.get("steps") or []),
                           "totalMs": frx.total_of(s.get("steps") or [])}
                          for sid, s in self.sequences.items()],
        }

    def snapshot(self) -> dict:
        """预设保存的配置包：只存表演参数，不含矩阵。

        矩阵是现场临时排布（加一台、换位置、尺寸变），不该被预设带回去；
        加载预设时矩阵保持不动，只换 BPM / 闪光 / 效果。
        """
        return {
            "tempo": {k: v for k, v in self.tempo.to_dict().items() if k != "beatPeriodMs"},
            "flash": self.flash.to_dict(),
            "effect": self.effect.to_dict(),
            "seed": self.seed,
        }

    def load_snapshot(self, snap: dict) -> None:
        # 老预设里可能存了 matrix，这里刻意忽略：矩阵永远以当前现场为准
        self.tempo.apply(snap.get("tempo") or {})
        self.flash.apply(snap.get("flash") or {})
        if snap.get("effect"):
            self.effect.apply(snap["effect"])
        if "seed" in snap:
            self.seed = int(snap["seed"])

    # ---------------- 设备档案 ----------------
    def touch_device(self, device_id: str, **info) -> None:
        rec = self.devices.setdefault(device_id, {})
        rec.update({k: v for k, v in info.items() if v is not None})
        rec["lastSeen"] = int(time.time() * 1000)

    def save_preset(self, name: str) -> None:
        name = (name or "").strip()
        if not name:
            raise BadRequest("预设名不能为空")
        if len(name) > 40:
            raise BadRequest("预设名过长")
        self.presets[name] = {"savedAt": int(time.time() * 1000), "config": self.snapshot()}

    def load_preset(self, name: str) -> None:
        p = self.presets.get(name)
        if not p:
            raise BadRequest("预设不存在")
        self.load_snapshot(p["config"])

    def delete_preset(self, name: str) -> None:
        self.presets.pop(name, None)

    # ---------------- 帧序列：图案包 / 剧本 ----------------
    def touch_frames(self) -> None:
        """帧数据改过了：落盘时据此判断要不要重写 frames.json / sequences.json。"""
        self.frames_ver += 1

    @staticmethod
    def _next_key(table: dict, prefix: str) -> str:
        for i in range(1, 9999):
            key = f"{prefix}{i}"
            if key not in table:
                return key
        return f"{prefix}{len(table) + 1}"

    def pack(self, pack_id: str | None = None) -> dict | None:
        pid = pack_id or self.current_pack
        return self.packs.get(pid) if pid else None

    def _require_pack(self) -> dict:
        p = self.pack()
        if p is not None:
            return p
        if self.packs:
            self.current_pack = next(iter(self.packs))
            return self.packs[self.current_pack]
        self.new_pack("图案包 1")
        return self.packs[self.current_pack]

    def frames_of(self, pack_id: str | None = None) -> dict:
        p = self.pack(pack_id)
        return {f["id"]: f for f in (p or {}).get("frames") or []}

    def new_pack(self, name: str) -> str:
        pid = self._next_key(self.packs, "p")
        self.packs[pid] = {"name": (name or "").strip()[:30] or "图案包",
                           "updatedAt": _now_ms(), "frames": []}
        self.current_pack = pid
        self.touch_frames()
        return pid

    def rename_pack(self, name: str, pack_id: str | None = None) -> None:
        p = self.pack(pack_id)
        if p is None:
            raise BadRequest("图案包不存在")
        p["name"] = (name or "").strip()[:30] or p.get("name") or "图案包"
        p["updatedAt"] = _now_ms()
        self.touch_frames()

    def use_pack(self, pack_id: str) -> None:
        if pack_id not in self.packs:
            raise BadRequest("图案包不存在")
        self.current_pack = pack_id
        self.touch_frames()

    def delete_pack(self, pack_id: str) -> None:
        if pack_id not in self.packs:
            raise BadRequest("图案包不存在")
        self.packs.pop(pack_id, None)
        # 包没了，引用它的剧本一起清掉，避免留下一堆指向空帧的死剧本
        for sid in [s for s, v in self.sequences.items() if v.get("pack") == pack_id]:
            self.sequences.pop(sid, None)
        if self.current_pack == pack_id:
            self.current_pack = next(iter(self.packs), "")
        self.touch_frames()

    def put_frame(self, frame_id: str, name: str, cells) -> str:
        p = self._require_pack()
        fid = (frame_id or "").strip()[:12]
        if not fid:
            fid = self._next_key({f["id"]: f for f in p["frames"]}, "f")
        rec = {"id": fid, "name": (name or "").strip()[:16] or fid,
               "cells": frx.normalize_cells(cells)}
        for i, f in enumerate(p["frames"]):
            if f["id"] == fid:
                p["frames"][i] = rec
                break
        else:
            if len(p["frames"]) >= frx.MAX_FRAMES:
                raise BadRequest(f"一个图案包最多 {frx.MAX_FRAMES} 帧")
            p["frames"].append(rec)
        p["updatedAt"] = _now_ms()
        self.touch_frames()
        return fid

    def delete_frame(self, frame_id: str) -> None:
        p = self.pack()
        if p is None:
            return
        p["frames"] = [f for f in p["frames"] if f["id"] != frame_id]
        p["updatedAt"] = _now_ms()
        for s in self.sequences.values():        # 剧本里的引用一并摘掉
            s["steps"] = [st for st in s.get("steps") or [] if st.get("frame") != frame_id]
        self.touch_frames()

    def sequence(self, seq_id: str) -> dict | None:
        return self.sequences.get(seq_id)

    def save_sequence(self, seq_id: str, name: str, steps) -> str:
        p = self._require_pack()
        frames = {f["id"] for f in p["frames"]}
        clean: list[dict] = []
        for st in steps or []:
            fid = str((st or {}).get("frame") or "")
            if fid not in frames:
                continue                         # 帧不存在就当没这段
            try:
                ms = max(0, min(frx.MAX_SEG_MS, int((st or {}).get("ms") or 0)))
            except (TypeError, ValueError):
                ms = 0
            clean.append({"frame": fid, "ms": ms})
            if len(clean) >= frx.MAX_SEQ_STEPS:
                break
        if not clean:
            raise BadRequest("剧本至少要有 1 段，而且每段的目标帧都得在图案包里")
        sid = (seq_id or "").strip()[:12] or self._next_key(self.sequences, "s")
        old = self.sequences.get(sid) or {}
        self.sequences[sid] = {
            "name": (name or "").strip()[:24] or old.get("name") or sid,
            "pack": self.current_pack,
            "updatedAt": _now_ms(),
            "steps": clean,
        }
        self.touch_frames()
        return sid

    def delete_sequence(self, seq_id: str) -> None:
        self.sequences.pop(seq_id, None)
        self.touch_frames()

    def geo(self, online_ids: list[str] | None = None) -> fx.Geo:
        """舞台几何：只取矩阵里绑定过的设备（没绑定的不参与演出）。"""
        return fx.build_geo(self.matrix.rows, self.matrix.cols, self.matrix.layout)


# --------------------------------------------------------------------------
# 落盘
# --------------------------------------------------------------------------

class Store:
    def __init__(self, path: str) -> None:
        self.path = path
        self.preset_path = os.path.join(os.path.dirname(path), "presets.json")
        # 帧序列单独两个文件，和 state.json / presets.json 分开，互不影响
        self.frame_path = os.path.join(os.path.dirname(path), "frames.json")
        self.seq_path = os.path.join(os.path.dirname(path), "sequences.json")
        self._frames_ver = -1

    def load(self) -> Config:
        cfg = Config()
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            cfg.matrix.apply(data.get("matrix") or {})
            cfg.tempo.apply(data.get("tempo") or {})
            cfg.flash.apply(data.get("flash") or {})
            if data.get("effect"):
                cfg.effect.apply(data["effect"])
            cfg.seed = int(data.get("seed", 7))
            cfg.devices = data.get("devices") or {}
            cfg.mode = data.get("mode") if data.get("mode") in MODES else "beat"
        except FileNotFoundError:
            pass
        except Exception as e:      # 配置损坏不影响启动
            print(f"[store] 读取配置失败，使用默认值：{e}")
        try:
            with open(self.preset_path, "r", encoding="utf-8") as f:
                cfg.presets = json.load(f) or {}
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[store] 读取预设失败：{e}")
        try:
            with open(self.frame_path, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
            cfg.packs = data.get("packs") or {}
            cfg.current_pack = str(data.get("current") or "")
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[store] 读取图案包失败：{e}")
        try:
            with open(self.seq_path, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
            cfg.sequences = data.get("sequences") or {}
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[store] 读取剧本失败：{e}")
        if cfg.current_pack not in cfg.packs:
            cfg.current_pack = next(iter(cfg.packs), "")
        return cfg

    def save(self, cfg: Config) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg.to_dict(), f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)
        tmp2 = self.preset_path + ".tmp"
        with open(tmp2, "w", encoding="utf-8") as f:
            json.dump(cfg.presets, f, ensure_ascii=False, indent=2)
        os.replace(tmp2, self.preset_path)
        if self._frames_ver == cfg.frames_ver:
            return                              # 帧数据没动过，不重复写盘
        self._frames_ver = cfg.frames_ver
        tmp3 = self.frame_path + ".tmp"
        with open(tmp3, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "current": cfg.current_pack, "packs": cfg.packs},
                      f, ensure_ascii=False, indent=2)
        os.replace(tmp3, self.frame_path)
        tmp4 = self.seq_path + ".tmp"
        with open(tmp4, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "sequences": cfg.sequences}, f, ensure_ascii=False, indent=2)
        os.replace(tmp4, self.seq_path)