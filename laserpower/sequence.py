"""Macro-driven multi-laser sequences, configured per computer in a TOML file.

A microscope macro steps through several laser lines. For each line it holds 0 %, then runs
the line's levels (a linearity staircase, or one fixed level for stability), then switches to the
next line *at 0 %*. The drop from the top level to dark is the signal for laserpower to switch
the meter's wavelength to the next line, so power is always read with the right calibration:

    0 %  10 ... 100 %  | 0 %  10 ... 100 %  | 0 % ...  | 0 %
    ---- laser 1 ----- | ---- laser 2 ----- |          | closing zero

Because the config says exactly what to expect, any mismatch (wrong number of levels, a drop too
early or late, no light, extra light after the last line) means the macro and the meter are out of
step, and the run **stops** instead of recording readings with the wrong calibration.

Config file (``sequences.toml``): one table per computer name, see the example in the repository.
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .acquisition import STALL_TIMEOUT_S, POLL_INTERVAL_S, Cancelled, Reading, _mean
from .autolinearity import AutoResult, analyse
from .clock import Clock
from .meter import CHUNK, MeterError, PowerMeter
from .settings import SAMPLE_PERIOD_S
from .storage import CsvRecorder, RunInfo

log = logging.getLogger("laserpower.sequence")

SUSTAIN_N = 20  # ...and stay above the threshold for this many samples (2 s) to count as light
MIN_ON_S = 3.0  # ignore drops this soon after a rise (switch-on transients)
SETTLE_N = 10  # samples ignored after a drop before the dark level is measured
DARK_WINDOW_N = 30
DARK_MIN_N = 30


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class LaserStep:
    wavelength_nm: int
    kind: str = "linearity"  # "linearity" or "stability"
    step_pct: float = 10.0  # linearity
    dwell_s: float = 30.0  # linearity: time per level
    duration_s: float = 300.0  # stability: time at the level
    set_point_pct: float = 100.0  # stability: level the macro uses (recorded)

    def levels_pct(self) -> list[float]:
        if self.kind == "stability":
            return [self.set_point_pct]
        n = int(math.floor(100 / self.step_pct + 1e-9))
        return [round(self.step_pct * (i + 1), 6) for i in range(n)]

    @property
    def on_s(self) -> float:
        """Expected time from the first rise to the drop."""
        return self.duration_s if self.kind == "stability" else len(self.levels_pct()) * self.dwell_s

    @property
    def check_dwell_s(self) -> float:
        return self.on_s if self.kind == "stability" else self.dwell_s

    @property
    def title(self) -> str:
        return f"{self.wavelength_nm} nm"


@dataclass(frozen=True)
class SequenceConfig:
    system: str
    lasers: tuple[LaserStep, ...]
    macro: str = ""
    dark_dwell_s: float = 10.0  # 0 % before each line (and after the last)
    slack_s: float = 10.0  # timing tolerance before the run is declared out of step
    start_timeout_s: float = 600.0  # how long to wait for the macro to start
    trim_before_s: float = 2.5
    trim_after_s: float = 2.5
    avg_s: float = 1.0
    output_dir: str = ""  # where this sequence writes its CSVs ("" = the Output folder field)
    min_light_uw: float = 2.0  # rise above dark (µW) that counts as laser light
    closing_zero: bool = True
    name: str = ""  # sequence name within the computer's section ("" for the single layout)
    description: str = ""

    @property
    def label(self) -> str:
        return f"{self.system}/{self.name}" if self.name else self.system

    @property
    def expected_total_s(self) -> float:
        total = sum(self.dark_dwell_s + lz.on_s for lz in self.lasers)
        return total + (self.dark_dwell_s if self.closing_zero else 0.0)

    def validate(self) -> None:
        if not self.lasers:
            raise ConfigError(f"[{self.label}]: no lasers listed")
        if self.dark_dwell_s < self.trim_before_s + self.trim_after_s + 3:
            raise ConfigError(f"[{self.label}] dark_dwell_s ({self.dark_dwell_s:g}) must exceed "
                              f"the trim times by at least 3 s")
        if not self.slack_s > 0:
            raise ConfigError(f"[{self.label}] slack_s must be > 0")
        for lz in self.lasers:
            where = f"[{self.label}] laser {lz.wavelength_nm} nm"
            if lz.kind not in ("linearity", "stability"):
                raise ConfigError(f"{where}: type must be 'linearity' or 'stability'")
            if lz.wavelength_nm <= 0:
                raise ConfigError(f"{where}: bad wavelength")
            if lz.kind == "linearity":
                if not 0 < lz.step_pct <= 100:
                    raise ConfigError(f"{where}: step_pct must be in (0, 100]")
                if self.slack_s >= lz.dwell_s:
                    raise ConfigError(f"{where}: slack_s must be less than dwell_s, or a "
                                      f"missing level would go unnoticed")
                if self.trim_before_s + self.trim_after_s + self.avg_s > lz.dwell_s:
                    raise ConfigError(f"{where}: dwell_s too short for the trim times")
            elif not 0 < lz.set_point_pct <= 100 or lz.duration_s < 10:
                raise ConfigError(f"{where}: needs set_point_pct in (0, 100] and duration_s >= 10")


_SETTING_KEYS = {"macro", "dark_dwell_s", "slack_s", "start_timeout_s", "trim_before_s",
                 "trim_after_s", "avg_s", "min_light_uw", "closing_zero", "output_dir"}
_NUM_KEYS = ("dark_dwell_s", "slack_s", "start_timeout_s", "trim_before_s", "trim_after_s",
             "avg_s", "min_light_uw")
_LASER_KEYS = {"wavelength_nm", "type", "step_pct", "dwell_s", "duration_s", "set_point_pct"}


def _load_toml(path: Path) -> dict:
    try:
        import tomllib
    except ModuleNotFoundError:  # Python < 3.11
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ModuleNotFoundError:
            raise ConfigError("Reading the sequence config needs Python 3.11+ "
                              "(or: pip install tomli)") from None
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except OSError as e:
        raise ConfigError(f"Cannot read {path}: {e}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None


def _norm(name: str) -> str:
    return name.strip().lower()


def available_systems(path: str | Path) -> list[str]:
    return [k for k, v in _load_toml(Path(path)).items() if isinstance(v, dict)]


def _build(system: str, name: str, shared: dict, own: dict, lasers_raw: list) -> SequenceConfig:
    where = f"[{system}]" + (f" sequence '{name}'" if name else "")
    bad = set(own) - _SETTING_KEYS - {"description", "laser"}
    if bad:
        raise ConfigError(f"{where}: unknown setting(s) {', '.join(sorted(bad))}")
    lasers = []
    for i, raw in enumerate(lasers_raw, 1):
        bad = set(raw) - _LASER_KEYS
        if bad:
            raise ConfigError(f"{where} laser #{i}: unknown setting(s) {', '.join(sorted(bad))}")
        if "wavelength_nm" not in raw:
            raise ConfigError(f"{where} laser #{i}: wavelength_nm is required")
        try:
            kw = {k: float(v) for k, v in raw.items() if k not in ("type", "wavelength_nm")}
            lasers.append(LaserStep(int(raw["wavelength_nm"]), str(raw.get("type", "linearity")),
                                    **kw))
        except (TypeError, ValueError) as e:
            raise ConfigError(f"{where} laser #{i}: {e}") from None
    merged = {**{k: v for k, v in shared.items() if k in _SETTING_KEYS},
              **{k: v for k, v in own.items() if k in _SETTING_KEYS}}
    try:
        simple = {k: float(merged[k]) for k in _NUM_KEYS if k in merged}
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{where}: {e}") from None
    cfg = SequenceConfig(system, tuple(lasers), str(merged.get("macro", "")),
                         closing_zero=bool(merged.get("closing_zero", True)),
                         output_dir=str(merged.get("output_dir", "")).strip(), name=name,
                         description=str(own.get("description", "")), **simple)
    cfg.validate()
    return cfg


def load_sequences(path: str | Path, system: str) -> list[SequenceConfig]:
    """All sequences for ``system`` (computer name, case-insensitive), in file order.

    Returns an empty list if the file has no section for this computer. Raises
    :class:`ConfigError` if the file or the matching section is invalid.

    Two layouts are accepted. Several named sequences, with settings in the computer's section
    shared by all of them and optionally overridden in each::

        [PC]
        slack_s = 10
        [PC.sequence.full]
        description = "everything"
        [[PC.sequence.full.laser]]
        wavelength_nm = 488

    or, for a computer with only one, laser lists directly under the computer's section.
    """
    data = _load_toml(Path(path))
    key = next((k for k in data if isinstance(data[k], dict) and _norm(k) == _norm(system)), None)
    if key is None:
        return []
    sec = data[key]
    unknown = set(sec) - _SETTING_KEYS - {"laser", "sequence"}
    if unknown:
        raise ConfigError(f"[{key}]: unknown setting(s) {', '.join(sorted(unknown))}")
    seqs = sec.get("sequence", {})
    if not isinstance(seqs, dict):
        raise ConfigError(f"[{key}]: 'sequence' must be a table, e.g. [{key}.sequence.full]")
    if "laser" in sec and seqs:
        raise ConfigError(f"[{key}]: use either [[{key}.laser]] or named [{key}.sequence.NAME] "
                          f"sections, not both")
    if "laser" in sec:
        return [_build(key, "", sec, {}, sec["laser"])]
    if not seqs:
        raise ConfigError(f"[{key}]: no lasers or sequences listed")
    return [_build(key, name, sec, body, body.get("laser", [])) for name, body in seqs.items()]


# -- analysis of one laser's block ----------------------------------------------------------
@dataclass
class BlockResult:
    laser: LaserStep
    index: int
    auto: AutoResult | None = None
    path: Path | None = None
    start_t_s: float = 0.0  # run time of the block's first sample
    end_t_s: float = 0.0
    error: str | None = None
    raw_path: Path | None = None  # untagged partial data when the block was rejected


def analyse_block(samples: list[float], laser: LaserStep, cfg: SequenceConfig, last: bool,
                  start_epoch: float) -> AutoResult:
    levels = [0.0] + laser.levels_pct() + ([0.0] if last and cfg.closing_zero else [])
    return analyse(samples, levels, laser.check_dwell_s, cfg.trim_before_s, cfg.trim_after_s,
                   cfg.avg_s, start_epoch=start_epoch)


@dataclass
class SequenceResult:
    blocks: list[BlockResult] = field(default_factory=list)
    completed: bool = False
    error: str | None = None  # a stop caused by a mismatch or a meter fault
    out_of_step: bool = False  # error is a sync/mismatch problem (not a meter fault)
    overruns: int = 0

    @property
    def baseline_w(self) -> float | None:
        """Opening 0 % level (before the first line)."""
        a = self.blocks[0].auto if self.blocks else None
        return a.zero_start_w if a else None

    @property
    def final_zero_w(self) -> float | None:
        """Closing 0 % level (after the last line), if the run got that far."""
        a = self.blocks[-1].auto if self.blocks else None
        return a.zero_end_w if a else None

    @property
    def drift_w(self) -> float | None:
        if self.baseline_w is None or self.final_zero_w is None:
            return None
        return self.final_zero_w - self.baseline_w


def _noop(*_a, **_k):
    pass


class SequenceRun:
    """Follows the macro live: finds each rise/drop, switches the wavelength, saves each line."""

    def __init__(self, meter: PowerMeter, cfg: SequenceConfig, clock: Clock, out_dir: Path,
                 info_for: Callable[[LaserStep], RunInfo],
                 on_live: Callable[[float], None] = _noop,
                 on_reading: Callable[[Reading], None] = _noop,
                 on_progress: Callable[[float, float], None] = _noop,
                 on_status: Callable[[str], None] = _noop,
                 on_block: Callable[[BlockResult], None] = _noop,
                 on_wavelength: Callable[[int], None] = _noop,
                 on_section: Callable[[float, int], None] = _noop,
                 on_laser: Callable[[int], None] = _noop) -> None:
        self.meter, self.cfg, self.clock, self.out_dir = meter, cfg, clock, Path(out_dir)
        self.info_for = info_for
        self.on_live, self.on_reading, self.on_progress = on_live, on_reading, on_progress
        self.on_status, self.on_block, self.on_wavelength = on_status, on_block, on_wavelength
        self.on_laser = on_laser  # index of the laser now running
        self.on_section = on_section  # (run time s, nm) when a laser's section begins
        self.result = SequenceResult()
        self._stop = threading.Event()
        self._x: list[float] = []  # every 10 Hz sample since the start of the run
        self._epoch0 = 0.0
        self._workers: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._async_error: str | None = None

    def stop(self) -> None:
        self._stop.set()

    # -- helpers ---------------------------------------------------------------------------
    def _t(self, idx: int) -> float:
        return idx * SAMPLE_PERIOD_S

    def _fail(self, msg: str) -> None:
        self.result.error, self.result.out_of_step = msg, True
        log.error("sequence stopped: %s", msg)

    def _set_wavelength(self, nm: int) -> None:
        info = self.meter.set_wavelength(nm)
        if info.set_nm != nm:
            raise MeterError(f"Meter would not accept {nm} nm (range {info.min_nm}-"
                             f"{info.max_nm} nm, now {info.set_nm} nm)")
        log.info("sequence: meter wavelength set to %d nm", nm)
        self.on_wavelength(nm)

    # -- main loop -------------------------------------------------------------------------
    def run(self) -> SequenceResult:
        res, cfg = self.result, self.cfg
        n_lasers = len(cfg.lasers)
        clk = self.clock
        try:
            self._set_wavelength(cfg.lasers[0].wavelength_nm)
            self.meter.drain()
            self._epoch0 = clk.epoch()
            self.on_section(0.0, cfg.lasers[0].wavelength_nm)
            self.on_laser(0)
            x = self._x
            phase = "dark"  # dark | on | closing
            cand: int | None = None  # start of a possible rise being confirmed
            cand_m = cand_thr = 0.0
            j = 0  # laser being run
            phase_start = 0  # index where the current phase began
            rise_idx = 0
            dm = 0.0  # dark level before the current block
            peak = 0.0
            block_start = 0  # first sample belonging to block j
            self._cur_j, self._cur_start, self._cur_on = 0, 0, False
            nxt = 0  # next sample to examine
            nread = 0  # 1 s readings already emitted
            total = cfg.expected_total_s
            last_data = clk.now()
            next_poll = clk.now()
            self.on_status(f"Waiting for the macro to start ({cfg.lasers[0].title})…")
            while True:
                if self._stop.is_set():
                    raise Cancelled
                if self._async_error:
                    self._fail(self._async_error)
                    break
                new = self.meter.read()
                if new:
                    last_data = clk.now()
                    if len(new) >= CHUNK:
                        res.overruns += 1
                    x.extend(new)
                    self.on_live(new[-1])
                elif clk.now() - last_data > STALL_TIMEOUT_S:
                    raise MeterError("No data from meter")
                while nread * 10 + 10 <= len(x):  # live 1 s readings for the plot
                    w = _mean(x[nread * 10: nread * 10 + 10])
                    self.on_reading(Reading(self._epoch0 + self._t(nread * 10), self._t(nread * 10),
                                            w, float("nan"), 1.0, j))
                    nread += 1
                self.on_progress(min(self._t(len(x)), total), total)

                finished = False
                while nxt < len(x) and not finished and not res.error:
                    i, nxt = nxt, nxt + 1
                    if i < 9:
                        continue
                    r5 = _mean(x[i - 4: i + 1])
                    r10 = _mean(x[i - 9: i + 1])
                    if phase in ("dark", "closing"):
                        if cand is None:
                            lo = max(phase_start + SETTLE_N, i - DARK_WINDOW_N - 5)
                            win = x[lo: i - 4]
                            if len(win) >= DARK_MIN_N:
                                m = _mean(win)
                                sd = math.sqrt(sum((v - m) ** 2 for v in win) / (len(win) - 1))
                                thr = max(8 * sd, cfg.min_light_uw * 1e-6)
                                if r5 > m + thr:
                                    cand, cand_m, cand_thr = i, m, thr  # possible light: confirm
                        else:
                            m, thr = cand_m, cand_thr
                            if r5 <= m + thr:  # a spike or noise, not light
                                log.info("sequence: ignored a transient at %.1f s (%.1f s long, "
                                         "dark %.3g W, threshold +%.2g W)", self._t(cand),
                                         (i - cand) * SAMPLE_PERIOD_S, m, thr)
                                cand = None
                            elif i - cand + 1 >= SUSTAIN_N:
                                rise = cand
                                cand = None
                                if phase == "closing":
                                    self._fail(f"Light came back after the last line "
                                               f"({cfg.lasers[-1].title}) at "
                                               f"{self._t(rise):.0f} s: the macro has more steps "
                                               f"than the config")
                                    continue
                                if j > 0:
                                    obs = (rise - phase_start) * SAMPLE_PERIOD_S
                                    if abs(obs - cfg.dark_dwell_s) > cfg.slack_s:
                                        self._fail(f"Before {cfg.lasers[j].title}: dark time "
                                                   f"{obs:.0f} s, config says "
                                                   f"{cfg.dark_dwell_s:g} s ±{cfg.slack_s:g}")
                                        continue
                                phase, rise_idx, dm, peak = "on", rise, m, r10
                                if j == 0:  # keep only the last dark_dwell of the wait
                                    block_start = max(0, rise - int(round(cfg.dark_dwell_s
                                                                          / SAMPLE_PERIOD_S)))
                                self._cur_j, self._cur_start, self._cur_on = (
                                    j, block_start, True)
                                if j == 0 and (rise - phase_start) * SAMPLE_PERIOD_S < (
                                        cfg.dark_dwell_s - cfg.slack_s):
                                    log.warning("sequence: only %.0f s of 0 %% before the first "
                                                "light (config says %g s): was the macro started "
                                                "before Start?", (rise - phase_start)
                                                * SAMPLE_PERIOD_S, cfg.dark_dwell_s)
                                log.info("sequence: %s light seen at %.1f s (dark %.3g W, "
                                         "threshold +%.2g W, r5 %.3g W, dark lasted %.1f s)",
                                         cfg.lasers[j].title, self._t(rise), m, thr, r5,
                                         (rise - phase_start) * SAMPLE_PERIOD_S)
                                self.on_status(f"{cfg.lasers[j].title} ({j + 1}/{n_lasers}): "
                                               f"{'linearity levels' if cfg.lasers[j].kind == 'linearity' else 'stability'}")
                                continue
                        if phase == "dark":
                            limit = (cfg.start_timeout_s if j == 0 else cfg.dark_dwell_s + cfg.slack_s)
                            if (i - phase_start) * SAMPLE_PERIOD_S > limit:
                                if j == 0:
                                    self._fail(f"No laser light seen within {limit:.0f} s of "
                                               f"Start: is the macro running, and the first "
                                               f"step above 0 %?")
                                else:
                                    self._fail(f"Light did not come back after "
                                               f"{cfg.lasers[j - 1].title} (waited "
                                               f"{limit:.0f} s): macro and config disagree")
                        elif (cand is None and (i - phase_start) * SAMPLE_PERIOD_S
                              >= cfg.dark_dwell_s + SUSTAIN_N * SAMPLE_PERIOD_S):
                            finished = True  # closing zero collected
                    else:  # on
                        peak = max(peak, r10)
                        lz = cfg.lasers[j]
                        on_s = (i - rise_idx) * SAMPLE_PERIOD_S
                        if on_s >= MIN_ON_S and r5 < dm + 0.5 * (peak - dm):
                            log.info("sequence: %s power dropped at %.1f s after %.1f s on "
                                     "(config %.1f s +-%.1f; dark %.3g W, peak %.3g W, r5 %.3g W)",
                                     lz.title, self._t(i), on_s, lz.on_s, cfg.slack_s, dm, peak,
                                     r5)
                            if abs(on_s - lz.on_s) > cfg.slack_s:
                                self._fail(
                                    f"{lz.title}: power dropped after {on_s:.0f} s, config "
                                    f"expects {lz.on_s:.0f} s ±{cfg.slack_s:g} "
                                    f"({'levels' if lz.kind == 'linearity' else 'duration'} "
                                    f"mismatch)")
                                self._save_raw(j, block_start, i)
                                continue
                            last = j == n_lasers - 1
                            end = i + 1 if last and cfg.closing_zero else i - 4 - int(
                                round(cfg.trim_before_s / SAMPLE_PERIOD_S))
                            if last and not cfg.closing_zero:
                                finished = True
                            if not last:
                                self._set_wavelength(cfg.lasers[j + 1].wavelength_nm)
                                self.on_section(self._t(i), cfg.lasers[j + 1].wavelength_nm)
                                self.on_status(f"{cfg.lasers[j].title} done; meter set to "
                                               f"{cfg.lasers[j + 1].title}")
                            drop = i
                            if last and cfg.closing_zero:
                                phase, phase_start = "closing", drop
                                self.on_status("Last line done: collecting closing 0 %")
                                self._pending_last = (j, block_start, drop)
                            else:
                                self._launch(j, block_start, max(block_start + 30, end), last)
                                self._cur_on = False
                                if not last:
                                    j += 1
                                    self.on_laser(j)
                                    phase, phase_start = "dark", drop
                                    block_start = drop + int(round(cfg.trim_after_s
                                                                   / SAMPLE_PERIOD_S))
                                    self._cur_j, self._cur_start = j, block_start
                if res.error:
                    break
                if finished:
                    j_, bs, _drop = self._pending_last if phase == "closing" else (
                        n_lasers - 1, block_start, 0)
                    if phase == "closing":
                        self._launch(j_, bs, len(x), True)
                    res.completed = True
                    break
                next_poll += POLL_INTERVAL_S
                clk.wait(self._stop, next_poll - clk.now())
        except Cancelled:
            self._save_unfinished()
        except MeterError as e:
            res.error = str(e)
            self._save_unfinished()
        finally:
            for t in self._workers:
                t.join()
        if self._async_error and not res.error:
            self._fail(self._async_error)
        if res.error:
            res.completed = False
        if res.baseline_w is not None:
            log.info("sequence: 0 %% baseline at start %.3g W, at end %s", res.baseline_w,
                     "%.3g W (change %.3g W)" % (res.final_zero_w, res.drift_w)
                     if res.final_zero_w is not None else "n/a")
        return res

    # -- per-block work (off the polling thread so the meter queue is never starved) -------
    _pending_last: tuple[int, int, int] = (0, 0, 0)

    def _save_unfinished(self) -> None:
        """Keep (untagged) whatever was collected for a line that was in progress when stopped."""
        if getattr(self, "_cur_on", False):
            self._save_raw(self._cur_j, self._cur_start, len(self._x))

    def _save_raw(self, j: int, a: int, b: int) -> None:
        if j >= len(self.cfg.lasers) or b - a < 20:
            return
        lz = self.cfg.lasers[j]
        try:
            rec = CsvRecorder(self.out_dir, "sequence-partial", self.info_for(lz),
                              self._epoch0 + self._t(a))
            for k in range((b - a) // 10):
                t = self._t(a + k * 10)
                rec.add(Reading(self._epoch0 + t, t, _mean(self._x[a + k * 10: a + k * 10 + 10]),
                                float("nan"), 1.0, j))
            path = rec.close(False)
            log.warning("sequence: unverified data for %s kept in %s", lz.title, path)
        except OSError as e:
            log.error("sequence: could not save partial data: %s", e)

    def _launch(self, j: int, a: int, b: int, last: bool) -> None:
        lz = self.cfg.lasers[j]
        window = self._x[a:b]
        epoch = self._epoch0 + self._t(a)
        blk = BlockResult(lz, j, start_t_s=self._t(a), end_t_s=self._t(b))

        def work() -> None:
            try:
                auto = analyse_block(window, lz, self.cfg, last, epoch)
                blk.auto = auto
                if auto.problems:
                    raise ValueError("; ".join(auto.problems))
                rec = CsvRecorder(self.out_dir, f"seq-{lz.kind}", self.info_for(lz), epoch)
                for r in auto.readings:
                    rec.add(r)
                blk.path = rec.close(True)
                log.info("sequence: %s saved to %s (%d readings, warnings=%s)", lz.title,
                         blk.path, len(auto.readings), auto.warnings)
            except (ValueError, OSError) as e:
                blk.error = f"{lz.title}: data do not match the config ({e})"
                log.error("sequence: %s", blk.error)
                self._save_raw(j, a, b)
                with self._lock:
                    self._async_error = self._async_error or blk.error
            with self._lock:
                self.result.blocks.append(blk)
                self.result.blocks.sort(key=lambda b_: b_.index)
            self.on_block(blk)

        t = threading.Thread(target=work, name=f"seq-analyse-{j}", daemon=True)
        self._workers.append(t)
        t.start()
