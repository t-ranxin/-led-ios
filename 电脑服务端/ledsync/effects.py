"""效果引擎：所有矩阵时序算法只在这里实现。

设计原则
--------
1. 任何"效果"都只输出**偏移量**（相对拍点的毫秒数），不关心设备如何点亮；
2. 效果参数以 schema 形式对外暴露（EFFECTS[n].params），网页主控据此自动渲染控件，
   新增效果 / 调整参数不需要改动网页前端，也不需要重新打包安卓 App；
3. 同一 beat 号 + 同一 seed 一定得到同一结果（随机效果可复现）。

坐标约定：row 从上到下（0 起），col 从左到右（0 起）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Iterable


# --------------------------------------------------------------------------
# 几何：把"矩阵 + 设备"变成可计算的坐标表
# --------------------------------------------------------------------------

@dataclass
class Geo:
    rows: int
    cols: int
    pos: dict[str, tuple[float, float]]      # device_id -> (row, col)
    bound: set[str]                          # 真正落在矩阵网格内的设备

    def sorted_ids(self) -> list[str]:
        """按行优先顺序（含未绑定设备的虚拟行）返回设备编号。"""
        return [d for d, _ in sorted(self.pos.items(), key=lambda kv: (kv[1][0], kv[1][1]))]

    def index(self) -> dict[str, int]:
        return {d: i for i, d in enumerate(self.sorted_ids())}

    def extent(self) -> tuple[float, float]:
        if not self.pos:
            return (0.0, 0.0)
        rmax = max(p[0] for p in self.pos.values())
        cmax = max(p[1] for p in self.pos.values())
        return (rmax, cmax)


def build_geo(rows: int, cols: int, layout: dict[str, str],
              extra_ids: Iterable[str] | None = None) -> Geo:
    """layout: {"r-c": deviceId}。

    **只有落在格子里的设备才进几何表**——没绑进矩阵的手机不参与任何效果，
    也就不会有闪光计划。这样「矩阵排布」才是真的排布：格子在哪儿、谁在格子里，
    决定了谁亮、什么时候亮。extra_ids 仅为兼容旧调用保留，不再产生虚拟行。
    """
    rows = max(1, int(rows))
    cols = max(1, int(cols))
    pos: dict[str, tuple[float, float]] = {}
    for key, dev in layout.items():
        try:
            r_s, c_s = str(key).split("-")
            r, c = int(r_s), int(c_s)
        except Exception:
            continue
        if not dev or r < 0 or c < 0 or r >= rows or c >= cols:
            continue
        if dev in pos:
            continue
        pos[dev] = (float(r), float(c))
    return Geo(rows=rows, cols=cols, pos=pos, bound=set(pos))


# --------------------------------------------------------------------------
# 输出结构
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Ev:
    """一个设备在某拍上的闪光安排。"""
    offset: float                 # 相对拍点的偏移（ms）
    dur: float | None = None      # 覆盖全局闪光时长
    level: int | None = None      # 覆盖全局亮度（0-100）


# --------------------------------------------------------------------------
# 确定性随机
# --------------------------------------------------------------------------

_M64 = (1 << 64) - 1


def _mix(x: int) -> int:
    x &= _M64
    x = (x + 0x9E3779B97F4A7C15) & _M64
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _M64
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & _M64
    return (x ^ (x >> 31)) & _M64


def unit(seed: int, beat: int, idx: int, salt: int = 0) -> float:
    """稳定伪随机数 [0,1)：同 seed + beat + idx 永远相同。"""
    return _mix((seed & _M64) + beat * 0x100000001B3 + idx * 0x9E3779B1 + salt * 7919) / float(1 << 64)


# --------------------------------------------------------------------------
# 效果实现
# --------------------------------------------------------------------------

def _snake_order(geo: Geo) -> list[str]:
    rows: dict[float, list[tuple[float, str]]] = {}
    for dev, (r, c) in geo.pos.items():
        rows.setdefault(r, []).append((c, dev))
    out: list[str] = []
    for i, r in enumerate(sorted(rows)):
        line = [d for _, d in sorted(rows[r])]
        if i % 2 == 1:
            line.reverse()
        out.extend(line)
    return out


def _sync(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """全体同步：所有手机在同一时刻一起亮、一起灭，只有闪光时长/亮度在塑造节奏。

    这是最原始的“按节拍同步闪烁”，也是现场最不容易出错的一种——没有逐个偏移，
    40 台手机只要时刻对准就是一片光。
    """
    every = max(1, int(round(float(p["everyBeats"]))))
    if beat % every:
        return {}
    return {d: Ev(offset=0.0) for d in geo.pos}


def _sequential(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    order = geo.sorted_ids()
    n = max(1, len(order) - 1)
    step = min(float(p["stepMs"]), period * 0.92 / n)      # 收不进一拍就压缩间隔
    idx = {d: i for i, d in enumerate(order)}
    return {d: Ev(offset=idx[d] * step) for d in order}


def _snake(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    order = _snake_order(geo)
    n = max(1, len(order) - 1)
    step = min(float(p["stepMs"]), period * 0.92 / n)
    idx = {d: i for i, d in enumerate(order)}
    return {d: Ev(offset=idx[d] * step) for d in order}


def _center(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    spread = min(float(p["spreadMs"]), period * 0.92)
    rmax, cmax = geo.extent()
    cr, cc = rmax / 2.0, cmax / 2.0
    dmax = math.hypot(cr, cc) or 1.0
    out = {}
    for d, (r, c) in geo.pos.items():
        out[d] = Ev(offset=min(spread, math.hypot(r - cr, c - cc) / dmax * spread))
    return out


def _alternate(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """单双两组轮流点亮：每 stepBeats 拍换一组，另一组休息。"""
    span = max(1, int(round(float(p["stepBeats"]))))
    order = geo.sorted_ids()
    idx = {d: i for i, d in enumerate(order)}
    group = (beat // span) % 2
    out = {}
    for d in order:
        if idx[d] % 2 == group:
            out[d] = Ev(offset=0.0)
    return out


def _random(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    seed = int(p["seed"])
    density = float(p["density"]) / 100.0
    spread = float(p["spreadBeat"]) * period
    order = geo.sorted_ids()
    out = {}
    for i, d in enumerate(order):
        if unit(seed, beat, i, 1) > density:
            continue
        out[d] = Ev(offset=unit(seed, beat, i, 2) * spread)
    return out


def _wave(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    trigger = str(p["trigger"])
    if trigger == "bar" and beat % max(1, bar) != 0:
        return {}
    speed = max(0.05, float(p["speed"]))    # 格 / 秒
    width = max(0.3, float(p["widthCells"]))
    d = str(p["direction"])
    rmax, cmax = geo.extent()
    span = max(1.0, {"lr": cmax, "rl": cmax, "tb": rmax, "bt": rmax}[d])
    window = period * (bar if trigger == "bar" else 1) * 0.92 / span
    cell_ms = min(1000.0 / speed, window)   # 一整轮必须落在本拍 / 本小节里
    out = {}
    for dev, (r, c) in geo.pos.items():
        if d == "lr":
            proj = c
        elif d == "rl":
            proj = cmax - c
        elif d == "tb":
            proj = r
        else:                                # bt
            proj = rmax - r
        out[dev] = Ev(offset=proj * cell_ms, dur=width * cell_ms)
    return out


def _ripple(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    trigger = str(p["trigger"])
    if trigger == "bar" and beat % max(1, bar) != 0:
        return {}
    speed = max(0.05, float(p["speed"]))
    width = max(0.3, float(p["widthCells"]))
    r0, c0 = float(p["originRow"]), float(p["originCol"])
    farthest = max((math.hypot(r - r0, c - c0) for r, c in geo.pos.values()), default=1.0)
    farthest = max(1.0, farthest)
    window = period * (bar if trigger == "bar" else 1) * 0.92 / farthest
    cell_ms = min(1000.0 / speed, window)
    out = {}
    for dev, (r, c) in geo.pos.items():
        out[dev] = Ev(offset=math.hypot(r - r0, c - c0) * cell_ms, dur=width * cell_ms)
    return out


# --------------------------------------------------------------------------
# 扫动类效果：往返 / 对撞 / 推移
# --------------------------------------------------------------------------

def _pingpong(step: int, span: int) -> int:
    """0,1,…,span,span-1,…,1 的往返索引（span 为末端格号）。"""
    span = int(span)
    if span <= 0:
        return 0
    m = max(0, int(step)) % (2 * span)
    return m if m <= span else 2 * span - m


def _axis_u(r: float, c: float, axis: str) -> float:
    return c if axis == "lr" else r


def _collide(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """双向对撞：上下（或左右）两端同时向中间推进，正中最后一刻才亮。"""
    if str(p["trigger"]) == "bar" and beat % max(1, bar) != 0:
        return {}
    axis = str(p["axis"])
    rmax, cmax = geo.extent()
    span = max(1.0, cmax if axis == "lr" else rmax)
    cell = min(float(p["cellMs"]), period * 0.92 / (span / 2.0 + 1.0))
    width = max(0.4, float(p["widthCells"]))
    out: dict[str, Ev] = {}
    for d, (r, c) in geo.pos.items():
        u = _axis_u(r, c, axis)
        lead = min(u, span - u)            # 离最近那端的距离：两端先亮
        out[d] = Ev(offset=lead * cell, dur=max(8.0, width * cell * 2))
    return out


def _converge(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """中心收拢：外圈先亮、中心最后亮，光像被吸进中间。"""
    if str(p["trigger"]) == "bar" and beat % max(1, bar) != 0:
        return {}
    spread = min(float(p["spreadMs"]), period * 0.92)
    rmax, cmax = geo.extent()
    cr, cc = rmax / 2.0, cmax / 2.0
    dmax = math.hypot(cr, cc) or 1.0
    out: dict[str, Ev] = {}
    for d, (r, c) in geo.pos.items():
        k = min(1.0, math.hypot(r - cr, c - cc) / dmax)
        out[d] = Ev(offset=round((1.0 - k) * spread, 3))
    return out


def _hbar(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """横条滚动：一整行一起亮，逐拍上下移动，到边折返。"""
    rmax, _ = geo.extent()
    step = max(1, int(round(float(p["stepBeats"]))))
    row = _pingpong(beat // step, int(round(rmax)))
    thick = max(1, int(round(float(p["thick"]))))
    out: dict[str, Ev] = {}
    for d, (r, c) in geo.pos.items():
        if row <= int(round(r)) < row + thick:
            out[d] = Ev(offset=0.0, dur=period * 0.8)
    return out


def _vbar(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """竖条滚动：一整列一起亮，逐拍左右移动，到边折返。"""
    _, cmax = geo.extent()
    step = max(1, int(round(float(p["stepBeats"]))))
    col = _pingpong(beat // step, int(round(cmax)))
    thick = max(1, int(round(float(p["thick"]))))
    out: dict[str, Ev] = {}
    for d, (r, c) in geo.pos.items():
        if col <= int(round(c)) < col + thick:
            out[d] = Ev(offset=0.0, dur=period * 0.8)
    return out


def _fence(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """栅栏滚动：等间距的光栅栅栏每拍挪一格，循环滚动不用折返。"""
    axis = str(p["axis"])
    gap = max(2, int(round(float(p["gap"]))))
    width = max(1, min(gap - 1, int(round(float(p["width"])))))
    shift = beat * max(1, int(round(float(p["stepCells"]))))
    out: dict[str, Ev] = {}
    for d, (r, c) in geo.pos.items():
        u = int(round(_axis_u(r, c, axis)))
        if (u - shift) % gap < width:
            out[d] = Ev(offset=0.0, dur=period * 0.8)
    return out


def _checker(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """棋盘跳变：黑白棋盘两组每几拍整块互换，一次性跳变，不做渐变。"""
    hold = max(1, int(round(float(p["stepBeats"]))))
    group = (beat // hold) % 2
    out: dict[str, Ev] = {}
    for d, (r, c) in geo.pos.items():
        if (int(round(r)) + int(round(c))) % 2 == group:
            out[d] = Ev(offset=0.0, dur=period * 0.85)
    return out


def _zones(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """分区交替：把矩阵沿一个方向切成若干区，逐拍点亮一区，到头折返。"""
    axis = str(p["axis"])
    n = max(2, int(round(float(p["zones"]))))
    step = max(1, int(round(float(p["stepBeats"]))))
    idx = _pingpong(beat // step, n - 1)
    rmax, cmax = geo.extent()
    limit = cmax if axis == "lr" else rmax
    unit_w = (limit + 1.0) / n
    out: dict[str, Ev] = {}
    for d, (r, c) in geo.pos.items():
        u = _axis_u(r, c, axis)
        z = int(min(n - 1, max(0, math.floor(u / unit_w))))
        if z == idx:
            out[d] = Ev(offset=0.0, dur=period * 0.8)
    return out


def _curtain(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """开合卷帘：一拍从中心往两边拉开，下一拍从两边往中心合上，反复开合。"""
    spread = min(float(p["spreadMs"]), period * 0.92)
    hold = max(1, int(round(float(p["stepBeats"]))))
    opening = (beat // hold) % 2 == 0
    rmax, cmax = geo.extent()
    cr, cc = rmax / 2.0, cmax / 2.0
    dmax = math.hypot(cr, cc) or 1.0
    out: dict[str, Ev] = {}
    for d, (r, c) in geo.pos.items():
        k = min(1.0, math.hypot(r - cr, c - cc) / dmax)
        out[d] = Ev(offset=round((k if opening else 1.0 - k) * spread, 3))
    return out


def _stair(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """阶梯推移：按对角（r+c）一级一级推过去，每小节反向一次形成往返。"""
    rmax, cmax = geo.extent()
    reverse = (beat // max(1, bar)) % 2 == 1
    cell = min(float(p["cellMs"]), period * 0.92 / max(1.0, rmax + cmax))
    width = max(0.4, float(p["widthCells"]))
    out: dict[str, Ev] = {}
    for d, (r, c) in geo.pos.items():
        rr = (rmax - r) if reverse else r
        cc = (cmax - c) if reverse else c
        out[d] = Ev(offset=(rr + cc) * cell, dur=max(8.0, width * cell * 2))
    return out


def _comet(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """拖尾彗星：蛇形路径上一个亮头逐拍前进，身后几格按亮度递减留下拖尾。"""
    path = _snake_order(geo)
    if not path:
        return {}
    n = len(path)
    tail = max(1, min(n, int(round(float(p["tail"])))))
    decay = max(4.0, float(p["decay"])) / 100.0
    step = max(1, int(round(float(p["stepBeats"]))))
    head = _pingpong(beat // step, n - 1)
    out: dict[str, Ev] = {}
    for i in range(tail):
        idx = head - i
        if idx < 0:                       # 刚起步时拖尾还没生出来，别绕到路径末尾冒充
            break
        dev = path[idx]
        lvl = int(round(100 - i * decay * 100))
        lvl = max(10, min(100, lvl))
        prev = out.get(dev)
        if prev is not None and (prev.level or 0) >= lvl:
            continue
        out[dev] = Ev(offset=i * 8.0, dur=period * 0.7, level=lvl)
    return out


def _burst(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """爆闪：每拍按密度抽一批手机同时打一下，闪长只占拍子的一小段。"""
    seed = int(p["seed"])
    density = float(p["density"]) / 100.0
    ratio = min(0.95, max(0.05, float(p["ratio"]) / 100.0))
    out: dict[str, Ev] = {}
    for i, d in enumerate(geo.sorted_ids()):
        if unit(seed, beat, i, 5) >= density:
            continue
        lvl = 85 + int(round(unit(seed, beat, i, 6) * 15))
        out[d] = Ev(offset=0.0, dur=period * ratio, level=min(100, lvl))
    return out


def _shot(geo: Geo, p: dict, beat: int, period: float, bar: int) -> dict[str, Ev]:
    """点射：每拍只点几台，按蛇形顺序往前挪，像枪口一格一格点过去。"""
    order = _snake_order(geo)
    if not order:
        return {}
    n = len(order)
    k = max(1, min(n, int(round(float(p["count"])))))
    gap = min(float(p["gapMs"]), period * 0.45)
    start = (beat * k) % n
    out: dict[str, Ev] = {}
    for j in range(k):
        out[order[(start + j) % n]] = Ev(offset=j * gap, dur=max(8.0, period * 0.4))
    return out


# --------------------------------------------------------------------------
# 效果目录（schema 给前端自动渲染）
# --------------------------------------------------------------------------

def _range(key, label, minv, maxv, step, default, unit=None, hint=None):
    return {"key": key, "label": label, "type": "range", "min": minv, "max": maxv,
            "step": step, "default": default, "unit": unit, "hint": hint}


def _select(key, label, options, default, hint=None):
    return {"key": key, "label": label, "type": "select", "options": options,
            "default": default, "hint": hint}


EFFECTS: list[dict[str, Any]] = [
    {
        "id": "sync",
        "name": "全体同步闪",
        "desc": "每一拍所有手机同时亮、同时灭，就是最基础的“跟着节拍一起闪”。节奏感完全由 BPM 和闪光时长决定，40 台也只要时刻对准就是一片光。",
        "params": [
            _range("everyBeats", "每几拍闪一次", 1, 8, 1, 1, "拍", "1 = 每一拍都闪；2 = 隔一拍一闪；4 = 每小节一下"),
        ],
        "fn": _sync,
    },
    {
        "id": "sequential",
        "name": "顺序流水",
        "desc": "按矩阵行优先顺序（左→右、上→下）逐个点亮，节奏像跑马灯。",
        "params": [
            _range("stepMs", "逐个间隔", 10, 300, 5, 45, "ms"),
        ],
        "fn": _sequential,
    },
    {
        "id": "snake",
        "name": "蛇形流水",
        "desc": "第一行从左到右、第二行从右到左，走完再折回，路径像蛇。",
        "params": [
            _range("stepMs", "逐个间隔", 10, 300, 5, 45, "ms"),
        ],
        "fn": _snake,
    },
    {
        "id": "center",
        "name": "中心散开",
        "desc": "从矩阵几何中心向四周扩散，越靠外的手机越晚点亮。",
        "params": [
            _range("spreadMs", "扩散时长", 0, 800, 10, 220, "ms", "从中心到最外圈的时间差"),
        ],
        "fn": _center,
    },
    {
        "id": "alternate",
        "name": "单双交替",
        "desc": "按行优先后序号分成单双两组，一组点亮、一组休息，按设定拍数轮换。",
        "params": [
            _range("stepBeats", "每组持续", 1, 4, 1, 1, "拍", "越大越慢，1 拍即速度最快的乒乓"),
        ],
        "fn": _alternate,
    },
    {
        "id": "random",
        "name": "统一种子随机闪",
        "desc": "以固定种子生成随机时序，所有手机共用同一套随机数，节奏永远对齐且可复现。",
        "params": [
            _range("density", "点亮密度", 20, 100, 5, 70, "%"),
            _range("spreadBeat", "随机跨度", 0.05, 1.0, 0.05, 0.5, "拍"),
            _range("seed", "随机种子", 1, 99999, 1, 7, None, "改种子即换一套节奏；同种子重放一致"),
        ],
        "fn": _random,
    },
    {
        "id": "wave",
        "name": "单向波浪",
        "desc": "按行列投影做匀速传播，宽度决定同时亮起的“波带”长度；速度过快时会自动压到一拍/一小节内跑完。",
        "params": [
            _select("direction", "方向", [
                {"value": "lr", "label": "左 → 右"},
                {"value": "rl", "label": "右 → 左"},
                {"value": "tb", "label": "上 → 下"},
                {"value": "bt", "label": "下 → 上"},
            ], "lr"),
            _select("trigger", "触发时机", [
                {"value": "bar", "label": "每小节一次"},
                {"value": "beat", "label": "每一拍一次"},
            ], "bar"),
            _range("speed", "传播速度", 0.5, 20, 0.5, 4, "格/秒"),
            _range("widthCells", "波纹宽度", 0.5, 8, 0.5, 1.5, "格"),
        ],
        "fn": _wave,
    },
    {
        "id": "ripple",
        "name": "涟漪波浪",
        "desc": "从指定坐标起，按欧氏距离一圈圈推开，适合环绕观众席的布阵。",
        "params": [
            _range("originRow", "起点行", 0, 11, 1, 1, None),
            _range("originCol", "起点列", 0, 11, 1, 2, None),
            _select("trigger", "触发时机", [
                {"value": "bar", "label": "每小节一次"},
                {"value": "beat", "label": "每一拍一次"},
            ], "bar"),
            _range("speed", "扩散速度", 0.5, 20, 0.5, 3, "格/秒"),
            _range("widthCells", "波纹宽度", 0.5, 8, 0.5, 2, "格"),
        ],
        "fn": _ripple,
    },
    {
        "id": "collide",
        "name": "双向对撞",
        "desc": "两端同时起步往中间推，光带在正中撞上；每一拍反复对撞，越靠边越早亮。",
        "params": [
            _select("axis", "对撞方向", [
                {"value": "tb", "label": "上下对撞"},
                {"value": "lr", "label": "左右对撞"},
            ], "tb"),
            _select("trigger", "触发时机", [
                {"value": "beat", "label": "每一拍一次"},
                {"value": "bar", "label": "每小节一次"},
            ], "beat"),
            _range("cellMs", "每格推进", 5, 120, 5, 40, "ms"),
            _range("widthCells", "光带宽度", 0.5, 6, 0.5, 1.5, "格"),
        ],
        "fn": _collide,
    },
    {
        "id": "converge",
        "name": "中心收拢",
        "desc": "和「中心散开」反向：外圈先亮，光一路往中心收，最后一刻聚在中间。",
        "params": [
            _select("trigger", "触发时机", [
                {"value": "beat", "label": "每一拍一次"},
                {"value": "bar", "label": "每小节一次"},
            ], "beat"),
            _range("spreadMs", "收拢时长", 0, 800, 10, 260, "ms", "从最外圈收到中心的时间差"),
        ],
        "fn": _converge,
    },
    {
        "id": "hbar",
        "name": "横条滚动",
        "desc": "一整行同时亮，逐拍往下走，到底再折回来，像一根灯管上下扫。",
        "params": [
            _range("stepBeats", "每走一格", 1, 4, 1, 1, "拍"),
            _range("thick", "亮几行", 1, 4, 1, 1, "行"),
        ],
        "fn": _hbar,
    },
    {
        "id": "vbar",
        "name": "竖条滚动",
        "desc": "一整列同时亮，逐拍左右移动，到边折返，横向扫场时最带方向感。",
        "params": [
            _range("stepBeats", "每走一格", 1, 4, 1, 1, "拍"),
            _range("thick", "亮几列", 1, 4, 1, 1, "列"),
        ],
        "fn": _vbar,
    },
    {
        "id": "fence",
        "name": "栅栏滚动",
        "desc": "等间距的光栅每拍平移一格，循环滚动不折返，适合做持续流动的底紋。",
        "params": [
            _select("axis", "栅栏方向", [
                {"value": "lr", "label": "竖栅栏（左右滚）"},
                {"value": "tb", "label": "横栅栏（上下滚）"},
            ], "lr"),
            _range("gap", "条纹间距", 2, 6, 1, 3, "格"),
            _range("width", "条纹宽度", 1, 3, 1, 1, "格"),
            _range("stepCells", "每拍移动", 1, 3, 1, 1, "格"),
        ],
        "fn": _fence,
    },
    {
        "id": "checker",
        "name": "棋盘跳变",
        "desc": "黑白棋盘两组整块互换，跳变不做过渡，节奏最“硬”，适合重拍强调。",
        "params": [
            _range("stepBeats", "每组持续", 1, 4, 1, 1, "拍", "1 拍即最快的黑白翻牌"),
        ],
        "fn": _checker,
    },
    {
        "id": "zones",
        "name": "分区交替",
        "desc": "把矩阵沿一个方向切成几区，逐拍点亮一区，到头折返，像灯光控制器推子。",
        "params": [
            _select("axis", "分区方向", [
                {"value": "lr", "label": "按列分区"},
                {"value": "tb", "label": "按行分区"},
            ], "lr"),
            _range("zones", "分区数", 2, 8, 1, 3, "区"),
            _range("stepBeats", "每区停留", 1, 4, 1, 1, "拍"),
        ],
        "fn": _zones,
    },
    {
        "id": "curtain",
        "name": "开合卷帘",
        "desc": "一拍从中心往两边拉开，下一拍从两边往中心合上，来回开合像幕布。",
        "params": [
            _range("spreadMs", "开合时长", 0, 800, 10, 240, "ms"),
            _range("stepBeats", "开/合各持续", 1, 6, 1, 1, "拍"),
        ],
        "fn": _curtain,
    },
    {
        "id": "stair",
        "name": "阶梯推移",
        "desc": "按对角线一级一级推过去，每过一小节反向，形成斜向的往返阶梯。",
        "params": [
            _range("cellMs", "每级间隔", 5, 120, 5, 35, "ms"),
            _range("widthCells", "阶梯宽度", 0.5, 6, 0.5, 1.2, "格"),
        ],
        "fn": _stair,
    },
    {
        "id": "comet",
        "name": "拖尾彗星",
        "desc": "一个亮头沿蛇形路径前进，身后几格按亮度递减留下拖尾，走到头再折回。",
        "params": [
            _range("stepBeats", "每走一格", 1, 3, 1, 1, "拍"),
            _range("tail", "拖尾长度", 1, 8, 1, 4, "格"),
            _range("decay", "拖尾衰减", 5, 40, 1, 22, "%", "每往后一格亮度掉多少"),
        ],
        "fn": _comet,
    },
    {
        "id": "burst",
        "name": "彩频爆闪",
        "desc": "每拍按密度抽一批手机同时打一下，闪长只占拍子一小段，密而短就是爆闪。手机灯是白光，颜色由灯珠本身决定。",
        "params": [
            _range("density", "参与密度", 20, 100, 5, 65, "%"),
            _range("ratio", "闪长占比", 5, 60, 1, 22, "%", "占一拍的比例，越小越“闪”"),
            _range("seed", "随机种子", 1, 99999, 1, 7, None, "同种子重放一致"),
        ],
        "fn": _burst,
    },
    {
        "id": "shot",
        "name": "快闪点射",
        "desc": "每拍只点几台，按蛇形顺序一格一格点过去，像枪口扫射，留白多、辨识度高。",
        "params": [
            _range("count", "每拍点几台", 1, 8, 1, 2, "台"),
            _range("gapMs", "点与点间隔", 0, 200, 5, 30, "ms"),
        ],
        "fn": _shot,
    },
]

EFFECT_MAP: dict[str, dict[str, Any]] = {e["id"]: e for e in EFFECTS}


def catalog() -> list[dict[str, Any]]:
    """给前端的精简目录（不含函数对象）。"""
    return [{k: v for k, v in e.items() if k != "fn"} for e in EFFECTS]


def default_params(effect_id: str) -> dict[str, Any]:
    spec = EFFECT_MAP.get(effect_id) or EFFECTS[0]
    return {p["key"]: p["default"] for p in spec["params"]}


def normalize_params(effect_id: str, params: dict[str, Any] | None) -> dict[str, Any]:
    """按 schema 校验并补全参数，越界直接夹紧，非法值回落默认值。"""
    spec = EFFECT_MAP.get(effect_id) or EFFECTS[0]
    src = params or {}
    out: dict[str, Any] = {}
    for p in spec["params"]:
        key = p["key"]
        val = src.get(key, p["default"])
        if p["type"] == "range":
            try:
                v = float(val)
            except (TypeError, ValueError):
                v = float(p["default"])
            v = max(float(p["min"]), min(float(p["max"]), v))
            if float(p["step"]).is_integer() and float(p["min"]).is_integer():
                v = float(round(v))
            out[key] = round(v, 3)
        elif p["type"] == "select":
            allowed = [o["value"] for o in p["options"]]
            out[key] = val if val in allowed else p["default"]
    return out


def compute(effect_id: str, params: dict[str, Any], geo: Geo, beat: int, period_ms: float,
            beats_per_bar: int = 4) -> dict[str, Ev]:
    spec = EFFECT_MAP.get(effect_id) or EFFECTS[0]
    fn: Callable[[Geo, dict, int, float, int], dict[str, Ev]] = spec["fn"]
    return fn(geo, normalize_params(spec["id"], params), beat, period_ms, max(1, beats_per_bar))