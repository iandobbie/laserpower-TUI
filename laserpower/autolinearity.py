"""Find the laser-power steps in a macro-driven linearity recording and tag them.

A microscope macro steps the laser through a known sequence of levels (e.g. 0, 10 ... 100, 0 %)
holding each for about ``dwell`` seconds, with no signal to laserpower. This module recovers
the step positions from the power trace itself:

1. average the samples into 1 s bins;
2. split the bins into exactly ``len(levels)`` flat plateaus by dynamic programming (minimum total
   squared error), which uses the known number of levels and so is far more robust than
   thresholding jumps;
3. refine each boundary on the full-resolution samples;
4. discard ``trim_before_s`` before and ``trim_after_s`` after every boundary (the macro's power
   change is not instantaneous and the laser can overshoot) and average what is left in
   ``avg_s`` bins, tagged with the level.

Pure functions, no UI or hardware dependency.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .acquisition import Reading, _fit, _mean, _sd

MIN_PLATEAU_BINS = 3


@dataclass
class Plateau:
    level_pct: float
    start_s: float  # boundary positions (before trimming)
    end_s: float
    kept_start_s: float
    kept_end_s: float
    mean_w: float = float("nan")
    sd_w: float = float("nan")
    n_readings: int = 0


@dataclass
class AutoResult:
    plateaus: list[Plateau]
    readings: list[Reading]
    warnings: list[str] = field(default_factory=list)
    # Warnings that mean the recording does not match the expected levels (sequence mode
    # treats these as the macro and meter being out of step).
    problems: list[str] = field(default_factory=list)
    zero_start_w: float | None = None
    zero_end_w: float | None = None
    r2: float = float("nan")
    max_dev_pct: float = float("nan")

    @property
    def drift_w(self) -> float | None:
        if self.zero_start_w is None or self.zero_end_w is None:
            return None
        return self.zero_end_w - self.zero_start_w


def _segment(bins: list[float], k: int, min_len: int) -> list[int]:
    """Optimal split of ``bins`` into ``k`` contiguous plateaus. Returns the k-1 boundary indices."""
    n = len(bins)
    pre, pre2 = [0.0], [0.0]
    for v in bins:
        pre.append(pre[-1] + v)
        pre2.append(pre2[-1] + v * v)

    def cost(i: int, j: int) -> float:  # squared error of bins[i:j] about its mean
        m = j - i
        s = pre[j] - pre[i]
        return pre2[j] - pre2[i] - s * s / m

    inf = float("inf")
    best = [[inf] * (n + 1) for _ in range(k + 1)]
    arg = [[0] * (n + 1) for _ in range(k + 1)]
    best[0][0] = 0.0
    for seg in range(1, k + 1):
        lo = seg * min_len
        for j in range(lo, n - (k - seg) * min_len + 1):
            b, a = inf, 0
            for i in range((seg - 1) * min_len, j - min_len + 1):
                prev = best[seg - 1][i]
                if prev == inf:
                    continue
                c = prev + cost(i, j)
                if c < b:
                    b, a = c, i
            best[seg][j], arg[seg][j] = b, a
    bounds, j = [], n
    for seg in range(k, 0, -1):
        i = arg[seg][j]
        bounds.append(i)
        j = i
    return sorted(bounds)[1:]  # drop the leading 0


def _refine(x: list[float], centre: int, reach: int, w: int) -> int:
    """Sample index near ``centre`` where the mean jumps most (step position)."""
    best, pos = -1.0, centre
    for i in range(max(w, centre - reach), min(len(x) - w, centre + reach) + 1):
        d = abs(_mean(x[i : i + w]) - _mean(x[i - w : i]))
        if d > best:
            best, pos = d, i
    return pos


def analyse(samples: list[float], levels_pct: list[float], dwell_s: float,
            trim_before_s: float = 2.5, trim_after_s: float = 2.5, avg_s: float = 1.0, sample_period_s: float = 0.1, start_epoch: float = 0.0
            ) -> AutoResult:
    """Tag a recording made while a macro stepped through ``levels_pct``.

    ``samples`` are watts at ``sample_period_s`` spacing. Raises ValueError if the recording is
    too short to contain the expected number of plateaus.
    """
    k = len(levels_pct)
    per_bin = max(1, round(1.0 / sample_period_s))
    nbins = len(samples) // per_bin
    if nbins < k * MIN_PLATEAU_BINS:
        raise ValueError(f"Recording too short ({len(samples) * sample_period_s:.0f} s) for "
                         f"{k} levels")
    bins = [_mean(samples[i * per_bin : (i + 1) * per_bin]) for i in range(nbins)]
    cuts_bins = _segment(bins, k, MIN_PLATEAU_BINS)

    edges = [0]
    for cb in cuts_bins:
        edges.append(_refine(samples, cb * per_bin, 2 * per_bin, max(1, per_bin // 2)))
    edges.append(len(samples))
    warnings: list[str] = []
    problems: list[str] = []

    before_n = int(round(trim_before_s / sample_period_s))  # discarded before each change
    after_n = int(round(trim_after_s / sample_period_s))  # discarded after each change
    avg_n = max(1, int(round(avg_s / sample_period_s)))
    plateaus: list[Plateau] = []
    readings: list[Reading] = []
    for idx, lvl in enumerate(levels_pct):
        a, b = edges[idx], edges[idx + 1]
        ka = a + (after_n if idx > 0 else 0)
        kb = b - (before_n if idx < k - 1 else 0)
        p = Plateau(lvl, a * sample_period_s, b * sample_period_s, ka * sample_period_s,
                    kb * sample_period_s)
        vals: list[float] = []
        pos = ka
        while pos + avg_n <= kb:
            v = _mean(samples[pos : pos + avg_n])
            t = pos * sample_period_s
            readings.append(Reading(start_epoch + t, t, v, lvl / 100, avg_n * sample_period_s, idx))
            vals.append(v)
            pos += avg_n
        if vals:
            p.mean_w, p.sd_w, p.n_readings = _mean(vals), _sd(vals), len(vals)
        else:
            warnings.append(f"Level {lvl:g}%: no data left after trimming")
            problems.append(warnings[-1])
        plateaus.append(p)

    # --- sanity checks -----------------------------------------------------------------------
    top = max((p.mean_w for p in plateaus if p.n_readings), default=0.0)
    for idx, p in enumerate(plateaus):
        if 0 < idx < k - 1 and abs(p.end_s - p.start_s - dwell_s) > 0.25 * dwell_s:
            warnings.append(f"Level {p.level_pct:g}% lasted {p.end_s - p.start_s:.0f} s "
                            f"(expected ~{dwell_s:g} s)")
            problems.append(warnings[-1])
        if idx and p.n_readings and plateaus[idx - 1].n_readings:
            prev = plateaus[idx - 1]
            noise = max(p.sd_w, prev.sd_w, 1e-12)
            step = p.mean_w - prev.mean_w
            if (p.level_pct > prev.level_pct) != (step > 0) or abs(step) < 5 * noise:
                warnings.append(f"No clear step between {prev.level_pct:g}% and "
                                f"{p.level_pct:g}% (change {step * 1e3:+.4g} mW)")
                problems.append(warnings[-1])
        if p.level_pct == 0 and p.n_readings and top and p.mean_w > 0.02 * top:
            warnings.append(f"0% level reads {p.mean_w * 1e3:.4g} mW "
                            f"({100 * p.mean_w / top:.1f}% of max): background or sync problem?")

    zeros = [p for p in plateaus if p.level_pct == 0 and p.n_readings]
    res = AutoResult(plateaus, readings, warnings, problems)
    if zeros and zeros[0] is plateaus[0]:  # the macro opened with a 0 % baseline
        res.zero_start_w = zeros[0].mean_w
    if len(zeros) >= 2:
        res.zero_end_w = zeros[-1].mean_w
    pts = [p for p in plateaus if p.n_readings]
    if len(pts) >= 3 and top:
        xs, ys = [p.level_pct for p in pts], [p.mean_w for p in pts]
        slope, icpt, res.r2 = _fit(xs, ys)
        res.max_dev_pct = 100 * max(abs(y - (slope * x + icpt)) for x, y in zip(xs, ys)) / top
    return res
