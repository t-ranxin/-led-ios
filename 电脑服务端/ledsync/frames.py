"""帧序列动画：手绘帧 + 过渡时长 → 连续亮度事件。

设计约束
--------
1. 逻辑画布固定 6 行 × 5 列（30 格），现场矩阵行列数可以不同，按格中心比例采样；
2. 一段过渡只由「目标帧 + 过渡时长」决定，线性插值，没有曲线，也没有内置倒计时；
3. 所有时刻都是服务端绝对毫秒，走和节拍会话完全相同的 plan 协议；
4. 步长有下限、单段步数有上限、相同亮度合并成一条，事件量可控；
5. 手机端不参与任何计算，只按 [id, 时刻, 时长, 亮度] 执行。

时间轴语义
----------
`steps = [{"frame": 帧ID, "ms": 过渡时长}, ...]`，按顺序首尾相接：
第 i 段用 ms 毫秒，把画面从「第 i-1 段结束时的样子」线性变到目标帧；
目标帧和上一段相同，就等于停留。第一段从全黑淡入（ms=0 即直接亮）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

FRAME_ROWS = 6
FRAME_COLS = 5
FRAME_CELLS = FRAME_ROWS * FRAME_COLS

LEVEL_MAX = 100
MIN_STEP_MS = 30          # 插值最小步长：再细人眼看不出来，只会把手机队列塞满
MAX_STEPS = 120           # 单段最多插多少步（6000ms 的段 → 50ms/步）
TAIL_OFF_MS = 8           # 收尾关灯事件的时长
HOLD_MS = 500             # 暂停时“定住画面”的续发步长
PAUSE_LEAD_MS = 200       # 暂停点相对当前时刻的余量，留给手机收 cutover
MAX_SEG_MS = 600000       # 单段最长 10 分钟，防止手滑多敲几个 0
MAX_FRAMES = 96
MAX_SEQ_STEPS = 400


# --------------------------------------------------------------------------
# 画布
# --------------------------------------------------------------------------

def blank() -> list[int]:
    return [0] * FRAME_CELLS


def normalize_cells(raw) -> list[int]:
    """任何输入都收敛成 30 个 0-100 整数：长度不对补齐/截断，脏值归 0。"""
    out = blank()
    if isinstance(raw, (list, tuple)):
        for i in range(min(FRAME_CELLS, len(raw))):
            try:
                v = int(round(float(raw[i])))
            except (TypeError, ValueError):
                v = 0
            out[i] = max(0, min(LEVEL_MAX, v))
    return out


def sample(cells: list[int], rows: int, cols: int, r: int, c: int) -> int:
    """6×5 画布 → 实际矩阵格子 (r,c)：取该格中心落在画布上的那个像素。

    现场是 5×5、4×4、4×6 都能用，矩阵形状和画布不一致也不会错位或漏设备。
    """
    rows, cols = max(1, int(rows)), max(1, int(cols))
    fr = min(FRAME_ROWS - 1, int((r + 0.5) * FRAME_ROWS / rows))
    fc = min(FRAME_COLS - 1, int((c + 0.5) * FRAME_COLS / cols))
    return cells[fr * FRAME_COLS + fc]


def step_for(dur: int) -> int:
    """过渡时长 → 插值步长。0 表示硬切，仍给一个最小步长当作事件时长。"""
    if dur <= 0:
        return MIN_STEP_MS
    return max(MIN_STEP_MS, int(math.ceil(dur / MAX_STEPS)))


def total_of(steps: list[dict]) -> int:
    """剧本总时长（毫秒），面板显示进度用。"""
    total = 0
    for st in steps or []:
        try:
            total += max(0, int(st.get("ms") or 0))
        except (TypeError, ValueError):
            continue
    return total


# --------------------------------------------------------------------------
# 时间轴片段
# --------------------------------------------------------------------------

@dataclass
class Segment:
    """一段过渡：从 from_cells 的采样值，用 dur 毫秒线性过渡到 to_cells。"""
    start: int
    dur: int
    step: int
    from_cells: list[int]
    to_cells: list[int]

    @property
    def end(self) -> int:
        return self.start + self.dur

    def level(self, pos: tuple[int, int], rows: int, cols: int, k: int) -> int:
        """第 k 步时该设备的亮度（k 可以超出段内步数，自动夹到终点值）。"""
        r, c = pos
        a = sample(self.from_cells, rows, cols, r, c)
        b = sample(self.to_cells, rows, cols, r, c)
        if self.dur <= 0:
            return b
        ratio = min(1.0, (k * self.step) / self.dur)
        return int(round(a + (b - a) * ratio))


# --------------------------------------------------------------------------
# 播放器
# --------------------------------------------------------------------------

class FramePlayer:
    """一条绝对时间轴 + 每台设备的游标。

    自己不看时钟、不 sleep：由 Planner 的 120ms 循环反复问「未来这段窗口里
    这台设备该发哪些事件」，和节拍模式的用法完全一致。
    """

    def __init__(self) -> None:
        self.session_id = ""
        self.seq_name = ""
        self.t0 = 0
        self.total = 0
        self.rows = 1
        self.cols = 1
        self.pos: dict[str, tuple[int, int]] = {}
        self.segments: list[Segment] = []
        self.paused = False
        self._paused_at = 0
        self.pause_cut = 0
        self.cut = 0                             # 下发给手机的 cutover
        self._elapsed_paused = 0
        self._frozen: dict[str, int] = {}
        self._cursor: dict[str, int] = {}
        self._pending_off: dict[str, int] = {}   # 播放中被解绑的设备：补一条关灯

    # ---------------- 装载 ----------------
    def load(self, steps: list[dict], frames: dict, rows: int, cols: int,
             pos: dict[str, tuple[int, int]], t0: int, name: str = "") -> None:
        prev = blank()
        segs: list[Segment] = []
        t = t0
        for st in steps or []:
            f = frames.get(str(st.get("frame") or ""))
            if not f:
                continue                      # 帧被删了就跳过这一段，不让整场播放失败
            try:
                dur = max(0, min(MAX_SEG_MS, int(st.get("ms") or 0)))
            except (TypeError, ValueError):
                dur = 0
            cells = normalize_cells(f.get("cells"))
            segs.append(Segment(t, dur, step_for(dur), prev, cells))
            t += dur
            prev = cells
        self.segments = segs
        self.total = max(1, t - t0)      # 全是 0ms 硬切时也至少给 1 帧画面留 1 秒
        self.seq_name = name
        self.t0 = t0
        self.cut = t0
        self.rows, self.cols = max(1, int(rows)), max(1, int(cols))
        self.pos = dict(pos)
        self.paused = False
        self.pause_cut = t0
        self._frozen = {d: self.level_at(d, t0) for d in self.pos}
        self._cursor = {d: t0 for d in self.pos}

    def rebind(self, rows: int, cols: int, pos: dict[str, tuple[int, int]], now: int) -> None:
        """播放中矩阵变了：新绑进来的从「现在」开始接，被解绑的补一条关灯。"""
        self.rows, self.cols = max(1, int(rows)), max(1, int(cols))
        for dev in [d for d in self.pos if d not in pos]:
            self.pos.pop(dev, None)
            self._frozen.pop(dev, None)
            self._cursor.pop(dev, None)
            self._pending_off[dev] = now + 120
        for dev, rc in pos.items():
            if dev not in self.pos:
                self.pos[dev] = (int(rc[0]), int(rc[1]))
                self._cursor[dev] = now
                self._frozen[dev] = self.level_at(dev, now)

    # ---------------- 查询 ----------------
    def level_at(self, dev: str, t: int) -> int:
        rc = self.pos.get(dev)
        if rc is None or not self.segments:
            return 0
        cur = 0
        for seg in self.segments:
            if seg.start > t:
                break
            if seg.dur <= 0:
                cur = seg.level(rc, self.rows, self.cols, 1)
            elif t >= seg.end:
                cur = seg.level(rc, self.rows, self.cols, math.ceil(seg.dur / seg.step))
            else:
                cur = seg.level(rc, self.rows, self.cols, int((t - seg.start) // seg.step))
        return cur

    def progress(self, now: int) -> float:
        """0..1 的播放进度，面板画进度条用。"""
        return 0.0 if self.total <= 0 else max(0.0, min(1.0, self.elapsed(now) / self.total))

    def elapsed(self, now: int) -> int:
        if self.paused:                       # 暂停时进度定住，别让进度条继续跑
            return self._elapsed_paused
        return max(0, min(self.total, now - self.t0))

    def cut_at(self, now: int) -> int:
        """下发给手机的 cutover：手机据此丢掉这一刻之后的旧事件。"""
        return self.cut

    def finished(self, now: int) -> bool:
        return (not self.paused) and now > self.t0 + self.total + 300

    # ---------------- 事件生成 ----------------
    def events_for(self, dev: str, w0: int, w1: int) -> list[list]:
        """[w0,w1) 窗口内该设备的事件：[[id, 绝对时刻, 时长, 亮度], ...]。

        id 里带绝对时刻，同一条事件重复下发天然幂等（手机端按 id 去重）。
        连续插值时事件时长严格等于步长：手机端靠 activeOn 计数接力，
        无缝、不闪黑；静止画面被合并成一条长事件。
        """
        rc = self.pos.get(dev)
        sid = self.session_id
        if rc is None or not self.segments:
            at = self._pending_off.pop(dev, 0) if rc is None else 0
            if at and w1 > at:                # 播放中被解绑：补一条关灯再退场
                return [[f"f{sid}.off.{at}", at, TAIL_OFF_MS, 0]]
            return []
        if self.paused:                       # 暂停：清掉未来事件，从定住那一刻起续发冻结亮度
            start = max(w0, self.pause_cut, self._cursor.get(dev, 0))
            if w1 <= start:
                return []
            lvl = self._frozen.get(dev, 0)
            out: list[list] = []
            t = start
            while t < w1:                     # 用 500ms 小段填满窗口，不留缝
                d = min(HOLD_MS, w1 - t)
                out.append([f"f{sid}.hold.{t}", t, d, lvl])
                t += d
            self._cursor[dev] = w1
            return out

        w0 = max(w0, self.t0, self._cursor.get(dev, self.t0))
        if w1 <= w0:
            return []

        rows, cols = self.rows, self.cols
        out: list[list] = []
        end_all = self.t0 + self.total

        for si, seg in enumerate(self.segments):
            if seg.end <= w0 or seg.start >= w1:
                continue
            if seg.dur <= 0:                  # 硬切：到点直接换成目标亮度
                if w0 <= seg.start < w1:
                    out.append([f"f{sid}.{si}", seg.start, seg.step,
                                seg.level(rc, rows, cols, 1)])
                continue

            a = sample(seg.from_cells, rows, cols, rc[0], rc[1])
            b = sample(seg.to_cells, rows, cols, rc[0], rc[1])
            if a == b:                        # 整段一个亮度：一条事件解决，别细分
                t0s = max(seg.start, w0)
                dur = min(seg.end, w1) - t0s
                out.append([f"f{sid}.{si}.flat.{t0s}", t0s, dur, a])
                continue

            step = seg.step
            k0 = max(0, math.ceil((w0 - seg.start) / step))
            k1 = min(math.ceil(seg.dur / step), math.floor((w1 - seg.start - 1) / step))
            if k1 < k0:
                continue
            run: list | None = None
            start_idx = len(out)
            for k in range(k0, k1 + 1):
                t = seg.start + k * step
                ratio = min(1.0, (k * step) / seg.dur)
                lvl = int(round(a + (b - a) * ratio))
                if run is not None and run[2] == lvl:
                    run[1] = t + step - run[0]      # 同亮度：延长上一条，不发新事件
                else:
                    if run is not None:
                        out.append([f"f{sid}.{si}.{run[0]}", run[0], run[1], run[2]])
                    run = [t, step, lvl]
            if run is not None:
                out.append([f"f{sid}.{si}.{run[0]}", run[0], run[1], run[2]])
            # 末步不能越过段尾，否则会和下一段重叠
            for item in out[start_idx:]:
                item[2] = max(1, min(item[2], seg.end - item[1]))

        if w0 <= end_all < w1:                # 收尾关灯（亮度 0 即关灯）
            out.append([f"f{sid}.end", end_all, TAIL_OFF_MS, 0])

        self._cursor[dev] = w1
        return out

    # ---------------- 暂停 / 恢复 ----------------
    def pause(self, now: int) -> None:
        if self.paused:
            return
        # 手机上还压着最多 6 秒的未来事件，所以暂停点要再往后留一点，
        # 好让 Planner 先用这个 cutover 把旧事件清掉，再从这一刻定住画面。
        cut = now + PAUSE_LEAD_MS
        self._paused_at = cut
        self.pause_cut = cut
        self.cut = cut
        self._elapsed_paused = max(0, min(self.total, cut - self.t0))
        self._frozen = {d: self.level_at(d, cut) for d in self.pos}
        self._cursor = {d: cut for d in self.pos}
        self.paused = True

    def resume(self, now: int) -> None:
        if not self.paused:
            return
        # 把「暂停时画面停在哪」映射到新的 cutover 时刻，时间轴整体后移；
        # 残留的冻结事件靠这个更晚的 cutover 一次性清掉。
        cut = now + PAUSE_LEAD_MS
        old_t0 = self.t0
        self.t0 = cut - (self._paused_at - old_t0)
        shift = self.t0 - old_t0
        for seg in self.segments:
            seg.start += shift
        self.cut = cut
        self.paused = False
        self._cursor = {d: cut for d in self.pos}