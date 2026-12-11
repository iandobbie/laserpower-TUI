"""Acquisition engine (no UI dependencies).

A run is a list of :class:`~laserpower.settings.Segment`.  For each segment the
engine optionally waits for the operator, drains the meter queue, then polls
the meter every ``POLL_INTERVAL_S`` (0.4 s: well inside the 0.8 s the 8-sample
queue holds) and builds the gap-free 10 Hz record.  Reported readings are the
mean of ``avg_s`` of samples taken every ``interval_s``.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from typing import Callable

from .clock import Clock
from .meter import CHUNK, MeterError, PowerMeter
from .settings import SAMPLE_PERIOD_S, Segment

POLL_INTERVAL_S = 0.4
TREND_MIN_SPAN_S = 600.0  # a drift rate is only meaningful over runs at least this long
STALL_TIMEOUT_S = 3.0  # no samples for this long => meter considered lost


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Reading:
    epoch: float  # unix time of the start of the averaging window
    t_s: float  # seconds since segment start
    power_w: float
    set_point: float  # fraction 0..1
    integration_s: float
    segment: int


@dataclass
class RunResult:
    readings: list[Reading] = field(default_factory=list)
    completed: bool = False
    error: str | None = None  # None if completed or user-cancelled
    overruns: int = 0  # polls that returned a full chunk (possible dropped samples)
    # 10 Hz samples (W) and start time of the most recent segment (kept for post-processing,
    # e.g. auto linearity). The list may hold a few more samples than the segment needed.
    last_samples: list[float] = field(default_factory=list)
    last_start_epoch: float = 0.0


def _noop(*_a, **_k):
    pass


class Acquisition:
    def __init__(
        self,
        meter: PowerMeter,
        plan: list[Segment],
        clock: Clock,
        on_live: Callable[[float], None] = _noop,
        on_reading: Callable[[Reading], None] = _noop,
        on_progress: Callable[[float, float], None] = _noop,
        on_prompt: Callable[[int, int, Segment], None] = _noop,
        on_segment_start: Callable[[int, int, Segment], None] = _noop,
    ) -> None:
        self.meter, self.plan, self.clock = meter, plan, clock
        self.on_live, self.on_reading, self.on_progress = on_live, on_reading, on_progress
        self.on_prompt, self.on_segment_start = on_prompt, on_segment_start
        self._stop = threading.Event()
        self._go = threading.Event()
        self._total_s = sum(s.recording_s for s in plan)
        self._done_s = 0.0
        self.result = RunResult()

    # -- control (any thread) ------------------------------------------------
    def stop(self) -> None:
        self._stop.set()
        self._go.set()

    def proceed(self) -> None:
        """Operator pressed Continue."""
        self._go.set()

    # -- engine (worker thread) ----------------------------------------------
    def run(self) -> RunResult:
        res = self.result
        try:
            for i, seg in enumerate(self.plan):
                if seg.prompt:
                    self._wait_for_operator(i, seg)
                self._record(i, seg)
            res.completed = True
        except Cancelled:
            pass
        except MeterError as e:
            res.error = str(e)
        return res

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise Cancelled

    def _wait_for_operator(self, i: int, seg: Segment) -> None:
        self._go.clear()
        self.on_prompt(i, len(self.plan), seg)
        # Keep polling so the operator sees live power while adjusting the laser.
        last = self.clock.now()
        while not self._go.is_set():
            self._check_stop()
            samples = self.meter.read()
            if samples:
                last = self.clock.now()
                self.on_live(samples[-1])
            elif self.clock.now() - last > STALL_TIMEOUT_S:
                raise MeterError("No data from meter")
            self.clock.wait(self._go, POLL_INTERVAL_S)
        self._check_stop()

    def _record(self, i: int, seg: Segment) -> None:
        self.on_segment_start(i, len(self.plan), seg)
        self.meter.drain()
        clk = self.clock
        seg_epoch = clk.epoch()
        needed, step, navg = seg.samples_needed, seg.step_samples, seg.avg_samples
        samples: list[float] = []
        self.result.last_samples, self.result.last_start_epoch = samples, seg_epoch
        next_reading = 0
        last_data = clk.now()
        next_poll = clk.now()
        while len(samples) < needed:
            self._check_stop()
            new = self.meter.read()
            if new:
                last_data = clk.now()
                if len(new) >= CHUNK:
                    self.result.overruns += 1
                samples.extend(new)
                self.on_live(new[-1])
            elif clk.now() - last_data > STALL_TIMEOUT_S:
                raise MeterError("No data from meter")
            n = min(len(samples), needed)
            while next_reading < seg.n_readings and next_reading * step + navg <= n:
                idx = next_reading * step
                window = samples[idx : idx + navg]
                t = idx * SAMPLE_PERIOD_S
                r = Reading(seg_epoch + t, t, sum(window) / len(window), seg.set_point,
                            navg * SAMPLE_PERIOD_S, i)
                self.result.readings.append(r)
                self.on_reading(r)
                next_reading += 1
            self.on_progress(self._done_s + n * SAMPLE_PERIOD_S, self._total_s)
            next_poll += POLL_INTERVAL_S
            clk.wait(self._stop, next_poll - clk.now())
        self._done_s += seg.recording_s
        self.on_progress(self._done_s, self._total_s)


# -- analysis ------------------------------------------------------------------
def _mean(xs):
    return sum(xs) / len(xs)


def _sd(xs):
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def _fit(xs, ys):
    """Least-squares line. Returns (slope, intercept, r2)."""
    mx, my = _mean(xs), _mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return 0.0, my, 1.0
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    icpt = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (slope * x + icpt)) ** 2 for x, y in zip(xs, ys))
    return slope, icpt, (1.0 if ss_tot == 0 else 1 - ss_res / ss_tot)


def stability_stats(readings: list[Reading]) -> dict | None:
    if not readings:
        return None
    p = [r.power_w for r in readings]
    m = _mean(p)
    out = {"n": len(p), "mean_w": m, "sd_w": _sd(p), "min_w": min(p), "max_w": max(p),
           "cv_pct": 100 * _sd(p) / m if m else float("nan"),
           "range_pct": 100 * (max(p) - min(p)) / m if m else float("nan"),
           "drift_pct_per_h": float("nan")}
    span = readings[-1].t_s - readings[0].t_s
    if len(p) >= 3 and m and span >= TREND_MIN_SPAN_S:
        slope, _, _ = _fit([r.t_s for r in readings], p)  # W per s
        out["drift_pct_per_h"] = 100 * slope * 3600 / m
    return out


def linearity_stats(readings: list[Reading]) -> dict | None:
    """Per-level means plus a straight-line fit of mean power vs. level."""
    if not readings:
        return None
    by_level: dict[float, list[float]] = {}
    for r in readings:
        by_level.setdefault(round(r.set_point * 100, 6), []).append(r.power_w)
    levels = sorted(by_level)
    rows = [(lv, _mean(by_level[lv]), _sd(by_level[lv]), len(by_level[lv])) for lv in levels]
    out = {"rows": rows, "r2": float("nan"), "max_dev_pct": float("nan")}
    if len(rows) >= 3:
        xs, ys = [r[0] for r in rows], [r[1] for r in rows]
        slope, icpt, r2 = _fit(xs, ys)
        top = max(ys)
        out["r2"] = r2
        out["max_dev_pct"] = 100 * max(abs(y - (slope * x + icpt)) for x, y in zip(xs, ys)) / top
    return out
