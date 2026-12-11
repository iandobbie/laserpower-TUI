"""Acquisition modes, their editable settings and defaults, and the run plan they expand to."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from typing import Callable

SAMPLE_PERIOD_S = 0.1  # meter updates at 10 Hz


def _f(default, label, unit="", kind="float"):
    return field(default=default, metadata={"label": label, "unit": unit, "kind": kind})


def _on_grid(value: float) -> bool:
    return abs(value / SAMPLE_PERIOD_S - round(value / SAMPLE_PERIOD_S)) < 1e-6


@dataclass(frozen=True)
class Segment:
    """One contiguous recording at a single laser level."""

    set_point: float  # fraction of full power, 0..1
    duration_s: float
    interval_s: float  # spacing between reported readings
    avg_s: float  # each reading averages this many seconds of 10 Hz samples
    prompt: bool = False  # wait for the operator before recording
    label: str = ""

    @property
    def step_samples(self) -> int:
        return max(1, round(self.interval_s / SAMPLE_PERIOD_S))

    @property
    def avg_samples(self) -> int:
        return max(1, round(self.avg_s / SAMPLE_PERIOD_S))

    @property
    def n_readings(self) -> int:
        return int(math.floor(self.duration_s / self.interval_s + 1e-9))

    @property
    def samples_needed(self) -> int:
        return self.n_readings * self.step_samples

    @property
    def recording_s(self) -> float:
        return self.samples_needed * SAMPLE_PERIOD_S


def plan_duration_s(plan: list[Segment]) -> float:
    return sum(s.recording_s for s in plan)


def plan_readings(plan: list[Segment]) -> int:
    return sum(s.n_readings for s in plan)


@dataclass
class StabilitySettings:
    duration_s: float = _f(300.0, "Total duration", "s")
    interval_s: float = _f(1.0, "Reading interval", "s")
    avg_s: float = _f(0.1, "Averaging per reading", "s")
    set_point_pct: float = _f(100.0, "Laser set point (recorded)", "%")

    def validate(self) -> None:
        for name in ("duration_s", "interval_s", "avg_s"):
            v = getattr(self, name)
            if not v > 0:
                raise ValueError(f"{name} must be > 0")
            if not _on_grid(v):
                raise ValueError(f"{name} must be a multiple of 0.1 s (meter samples at 10 Hz)")
        if self.avg_s > self.interval_s + 1e-9:
            raise ValueError("Averaging time cannot exceed the reading interval")
        if self.duration_s < self.interval_s:
            raise ValueError("Duration must be at least one reading interval")
        if not 0 < self.set_point_pct <= 100:
            raise ValueError("Set point must be in (0, 100] %")

    def to_plan(self) -> list[Segment]:
        return [Segment(self.set_point_pct / 100, self.duration_s, self.interval_s, self.avg_s)]


@dataclass
class LongStabilitySettings(StabilitySettings):
    duration_s: float = _f(1800.0, "Total duration", "s")
    interval_s: float = _f(30.0, "Reading interval", "s")


@dataclass
class LinearitySettings:
    start_pct: float = _f(10.0, "First level", "%")
    stop_pct: float = _f(100.0, "Last level", "%")
    step_pct: float = _f(10.0, "Step", "%")
    dwell_s: float = _f(30.0, "Measure time per level", "s")
    avg_s: float = _f(1.0, "Averaging per reading", "s")
    confirm_each: bool = _f(True, "Pause for laser adjustment before each level", kind="bool")

    def levels(self) -> list[float]:
        n = int(math.floor((self.stop_pct - self.start_pct) / self.step_pct + 1e-9)) + 1
        return [round(self.start_pct + i * self.step_pct, 6) for i in range(n)]

    def validate(self) -> None:
        if not 0 < self.start_pct <= self.stop_pct <= 100:
            raise ValueError("Levels must satisfy 0 < first <= last <= 100 %")
        if not self.step_pct > 0:
            raise ValueError("Step must be > 0")
        for name in ("dwell_s", "avg_s"):
            v = getattr(self, name)
            if not v > 0 or not _on_grid(v):
                raise ValueError(f"{name} must be a positive multiple of 0.1 s")
        if self.dwell_s < self.avg_s:
            raise ValueError("Measure time must be at least the averaging time")

    def to_plan(self) -> list[Segment]:
        lv = self.levels()
        return [
            Segment(p / 100, self.dwell_s, self.avg_s, self.avg_s, self.confirm_each,
                    f"{p:g}%")
            for p in lv
        ]


@dataclass
class AutoLinearitySettings:
    """Macro-driven linearity: laserpower only records; steps are found in the data afterwards."""

    step_pct: float = _f(10.0, "Level step (macro)", "%")
    dwell_s: float = _f(30.0, "Time per level (macro)", "s")
    zero_start: bool = _f(True, "Macro starts with a 0 % level", kind="bool")
    zero_end: bool = _f(True, "Macro ends with a 0 % level", kind="bool")
    slack_s: float = _f(10.0, "Extra recording time", "s")
    trim_before_s: float = _f(2.5, "Discard before each power change", "s")
    trim_after_s: float = _f(2.5, "Discard after each power change", "s")
    avg_s: float = _f(1.0, "Averaging per reading", "s")

    def levels(self) -> list[float]:
        n = int(math.floor(100 / self.step_pct + 1e-9))
        mid = [round(self.step_pct * (i + 1), 6) for i in range(n)]
        return ([0.0] if self.zero_start else []) + mid + ([0.0] if self.zero_end else [])

    def validate(self) -> None:
        if not 0 < self.step_pct <= 100:
            raise ValueError("Level step must be in (0, 100] %")
        for name in ("dwell_s", "avg_s"):
            v = getattr(self, name)
            if not v > 0 or not _on_grid(v):
                raise ValueError(f"{name} must be a positive multiple of 0.1 s")
        for name in ("slack_s", "trim_before_s", "trim_after_s"):
            v = getattr(self, name)
            if v < 0 or not _on_grid(v):
                raise ValueError(f"{name} must be a multiple of 0.1 s, not negative")
        if self.trim_before_s + self.trim_after_s >= self.dwell_s:
            raise ValueError("The discarded time around each change must be less than the "
                             "time per level")
        if self.avg_s > self.dwell_s - self.trim_before_s - self.trim_after_s + 1e-9:
            raise ValueError("Averaging time is longer than the data kept at each level")

    def to_plan(self) -> list[Segment]:
        total = len(self.levels()) * self.dwell_s + self.slack_s
        # One continuous recording; readings are untagged (NaN set point) until analysed.
        return [Segment(float("nan"), total, self.avg_s, self.avg_s, False, "macro run")]


@dataclass(frozen=True)
class ModeSpec:
    key: str
    title: str
    description: str
    settings_cls: type
    file_prefix: str
    post_analysis: bool = False  # steps are detected and tagged after the recording


MODES: dict[str, ModeSpec] = {
    "short": ModeSpec("short", "Short-term stability",
                      "Records power at a fixed laser setting at regular intervals.",
                      StabilitySettings, "shortterm"),
    "long": ModeSpec("long", "Long-term stability",
                     "Records power at a fixed laser setting at regular intervals.",
                     LongStabilitySettings, "longterm"),
    "linearity": ModeSpec("linearity", "Linearity",
                          "Steps through laser intensity levels, averaging the meter at each.",
                          LinearitySettings, "linearity"),
    "autolin": ModeSpec("autolin", "Auto linearity",
                        "Start this, then start the microscope macro that steps the laser power. "
                        "Steps are detected in the data and tagged afterwards.",
                        AutoLinearitySettings, "autolinearity-raw", post_analysis=True),
}


def parse_settings(cls: type, raw: dict[str, str | bool]):
    """Build and validate a settings object from UI strings. Raises ValueError."""
    kwargs = {}
    for f in fields(cls):
        v = raw[f.name]
        if f.metadata["kind"] == "bool":
            kwargs[f.name] = bool(v)
        else:
            try:
                kwargs[f.name] = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{f.metadata['label']}: '{v}' is not a number") from None
    s = cls(**kwargs)
    s.validate()
    return s
