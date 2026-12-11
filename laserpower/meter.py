"""Power meter back-ends: the real FieldMaxII (Windows + vendor DLL) and a simulator.

Both implement :class:`PowerMeter`, so the UI and acquisition engine never
touch ctypes and can be developed/tested on a machine with no hardware.

Device facts (see pyFieldMaxII/fieldmax.py):
* the meter fills an internal queue at 10 Hz;
* ``read()`` returns up to 8 queued samples, oldest first, so it must be
  called at least every 0.8 s (we use 0.4 s) to get a gap-free record;
* ``drain()`` empties the queue and must be called at the start of a recording.
"""

from __future__ import annotations

import logging
import math
import os
import random
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

log = logging.getLogger(__name__)

SAMPLE_RATE_HZ = 10
CHUNK = 8  # max samples returned by one read()


class MeterError(RuntimeError):
    """Communication / connection failure."""


@dataclass(frozen=True)
class WavelengthInfo:
    set_nm: int
    min_nm: int
    max_nm: int


def _parse_wavelength(reply: str) -> WavelengthInfo:
    # Reply format per "Meter Settings Commands.pdf": "<set>,<min>,<max>"
    try:
        s, lo, hi = (int(float(p)) for p in reply.strip().split(",")[:3])
    except ValueError as e:
        raise MeterError(f"Unexpected wavelength reply {reply!r}") from e
    return WavelengthInfo(s, lo, hi)


class PowerMeter(ABC):
    name = "meter"
    serial = ""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def mark_lost(self) -> None:
        """Flag the link as down without touching the driver (safe from any thread)."""
        self._connected = False

    def describe(self) -> str:
        return f"{self.name}  S/N {self.serial}"

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def read(self) -> list[float]:
        """Queued power samples in watts (0..8), oldest first."""

    @abstractmethod
    def drain(self) -> None:
        """Discard everything queued so far."""

    @abstractmethod
    def zero(self) -> None:
        """Run the meter's zeroing routine (blocks until done). Laser light must be blocked."""

    @abstractmethod
    def get_wavelength(self) -> WavelengthInfo: ...

    @abstractmethod
    def set_wavelength(self, nm: int) -> WavelengthInfo: ...


class FieldMaxMeter(PowerMeter):
    """Real meter via the vendor DLL wrapper in ``pyFieldMaxII`` (Windows only)."""

    name = "FMII"

    def __init__(self, dll_path: str | None = None) -> None:
        super().__init__()
        self._dll_path = dll_path
        self._fm = None

    def connect(self) -> None:
        with self._lock:
            self._release()
            try:
                from fieldmax import FieldMax  # pyFieldMaxII
            except ImportError as e:
                raise MeterError("pyFieldMaxII ('fieldmax') is not installed") from e
            try:
                path = find_fieldmax_dll(self._dll_path)
                log.info("using FieldMax DLL %s", path)
                fm = FieldMax(path)
                self._fm = fm
                fm.open_driver()
                fm.sync()
                if fm.send_reply("PWR") == "0":
                    fm.send_reply("PWR1")
                    time.sleep(2)  # meter takes a while to power up
                self.serial = fm.get_serial_number()
                if not self.serial:
                    raise MeterError("Meter did not report a serial number (not plugged in?)")
                self._connected = True
                log.info("connected: %s S/N %s", self.name, self.serial)
            except MeterError as e:
                log.error("connect failed: %s", e)
                self._release()
                raise
            except (FileNotFoundError, AttributeError, OSError, RuntimeError) as e:
                log.exception("connect failed")
                self._release()
                raise MeterError(str(e) or type(e).__name__) from e

    def _release(self) -> None:
        fm, self._fm, self._connected = self._fm, None, False
        if fm is not None:
            for fn in (fm.close_driver, fm.deinit):
                try:
                    fn()
                except Exception:  # best effort during teardown
                    pass

    def disconnect(self) -> None:
        with self._lock:
            self._release()

    def _require(self):
        if self._fm is None or not self._connected:
            raise MeterError("Meter not connected")
        return self._fm

    def read(self) -> list[float]:
        with self._lock:
            fm = self._require()
            try:
                return fm.get_powers()
            except Exception as e:
                self._connected = False
                raise MeterError(f"Read failed: {e}") from e

    def drain(self) -> None:
        with self._lock:
            fm = self._require()
            try:
                fm.get_latest_power()
            except Exception as e:
                self._connected = False
                raise MeterError(f"Drain failed: {e}") from e

    def zero(self) -> None:
        with self._lock:
            fm = self._require()
            try:
                fm.zeroing()
                time.sleep(0.2)  # let fresh samples arrive
                fm.get_latest_power()  # drop anything measured before/while zeroing
            except Exception as e:
                raise MeterError(f"Zeroing failed: {e}") from e

    def get_wavelength(self) -> WavelengthInfo:
        with self._lock:
            return _parse_wavelength(self._require().send_reply("WOO"))

    def set_wavelength(self, nm: int) -> WavelengthInfo:
        with self._lock:
            # Out-of-range values are coerced by the meter; the reply is the value in force.
            return _parse_wavelength(self._require().send_reply(f"WOO{int(nm)}"))


class SimulatedMeter(PowerMeter):
    """Fake meter producing 10 Hz samples from a :class:`~laserpower.clock.Clock`.

    ``set_level(fraction)`` mimics the operator changing laser intensity.
    ``unplug()`` / ``replug()`` mimic a USB disconnect.
    """

    name = "FMII (simulated)"

    def __init__(self, clock, base_power_w: float = 0.010, seed: int | None = None,
                 connect_delay_s: float = 0.5) -> None:
        super().__init__()
        self._clock = clock
        self._base = base_power_w
        self._rng = random.Random(seed)
        self._connect_delay = connect_delay_s
        self._level = 1.0
        self._macro = None
        self._background = 2e-5  # stray light the meter sees until zeroed
        self._offset = 0.0
        self._wl = 488
        self.wl_log: list[tuple[float, int]] = []  # (experiment time, nm) of each change
        self.plugged = True
        self._t_ref = 0.0
        self._consumed = 0

    # -- simulation controls -------------------------------------------------
    def set_level(self, fraction: float) -> None:
        self._level = max(0.0, fraction)
        self._macro = None

    def run_macro(self, levels_fraction: list[float], dwell_s: float, delay_s: float = 5.0,
                  overshoot: float = 0.05) -> None:
        """Mimic a microscope macro: from ``delay_s`` from now, hold each level for ``dwell_s``.

        A change overshoots by ``overshoot`` (fraction of the step) and settles in ~1.5 s.
        """
        self.run_script([(lv, dwell_s) for lv in levels_fraction], delay_s, overshoot)

    def run_script(self, steps: list[tuple[float, float]], delay_s: float = 5.0,
                   overshoot: float = 0.05) -> None:
        """Like :meth:`run_macro` with a ``(level_fraction, duration_s)`` pair per step."""
        self._macro = (self._clock.now() + delay_s, list(steps), overshoot)

    def _level_at(self, t: float) -> float:
        m = getattr(self, "_macro", None)
        if m is None:
            return self._level
        t0, steps, over = m
        if t < t0:
            return steps[0][0]
        k, start = 0, t0
        while k < len(steps) - 1 and t >= start + steps[k][1]:
            start += steps[k][1]
            k += 1
        lvl = steps[k][0]
        if k > 0:
            lvl += over * (lvl - steps[k - 1][0]) * math.exp(-(t - start) / 1.5)
        return lvl

    def unplug(self) -> None:
        self.plugged = False

    def replug(self) -> None:
        self.plugged = True

    # -- PowerMeter ----------------------------------------------------------
    def connect(self) -> None:
        if not self.plugged:
            raise MeterError("No FieldMaxII found on USB (simulated: unplugged)")
        time.sleep(self._connect_delay)
        with self._lock:
            self.serial = "SIM-0001"
            self._t_ref = self._clock.now()
            self._consumed = 0
            self._connected = True

    def disconnect(self) -> None:
        with self._lock:
            self._connected = False

    def _produced(self) -> int:
        return int((self._clock.now() - self._t_ref) * SAMPLE_RATE_HZ)

    def _sample(self, idx: int) -> float:
        t = self._t_ref + idx / SAMPLE_RATE_HZ
        lvl = self._level_at(t)
        ideal = self._base * (lvl - 0.04 * lvl * lvl) / 0.96  # slight saturation at high level
        slow = 1 + 0.002 * math.sin(t / 37.0) + 0.01 * (t / 3600.0)  # wobble + 1 %/h drift
        laser = ideal * slow * (1 + self._rng.gauss(0, 0.003))
        return laser + self._background - self._offset

    def read(self) -> list[float]:
        with self._lock:
            if not self.plugged:
                self._connected = False
            if not self._connected:
                raise MeterError("Meter not connected")
            n = min(CHUNK, self._produced() - self._consumed)
            out = [self._sample(self._consumed + i) for i in range(max(0, n))]
            self._consumed += max(0, n)
            return out

    def drain(self) -> None:
        with self._lock:
            if not (self.plugged and self._connected):
                self._connected = False
                raise MeterError("Meter not connected")
            self._consumed = self._produced()

    def zero(self) -> None:
        with self._lock:
            if not (self.plugged and self._connected):
                self._connected = False
                raise MeterError("Meter not connected")
            time.sleep(0.5)
            self._offset = self._background
            self._consumed = self._produced()

    def get_wavelength(self) -> WavelengthInfo:
        return WavelengthInfo(self._wl, 190, 11000)

    def set_wavelength(self, nm: int) -> WavelengthInfo:
        self._wl = min(11000, max(190, int(nm)))
        self.wl_log.append((self._clock.now(), self._wl))
        return self.get_wavelength()


def _program_files_roots() -> list[str]:
    roots = [os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
             r"C:\Program Files (x86)", r"C:\Program Files"]
    return [r for i, r in enumerate(roots) if r and r not in roots[:i]]


def find_fieldmax_dll(explicit: str | None = None, roots: list[str] | None = None) -> str:
    """Locate ``FieldMax2Lib.dll``.

    Order: the ``--dll`` argument, ``$FIELDMAX2LIB_DLL``, the known install layouts, then a search
    under ``<Program Files>\\Coherent\\FieldMaxII PC\\Drivers``. Prefers the build matching the
    Python bitness. Raises :class:`MeterError` listing every place tried.
    """
    import glob
    import struct

    explicit = explicit or os.environ.get("FIELDMAX2LIB_DLL")
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        raise MeterError(f"FieldMax2Lib.dll not found at {explicit!r} "
                         f"(from {'--dll' if not os.environ.get('FIELDMAX2LIB_DLL') else '$FIELDMAX2LIB_DLL'})")
    arch = "x64" if struct.calcsize("P") == 8 else "x86"
    tried: list[str] = []
    for root in roots if roots is not None else _program_files_roots():
        base = os.path.join(root, "Coherent", "FieldMaxII PC", "Drivers")
        for rel in (("Win10", arch), ("Win10", "FieldMax2Lib", arch), ("Win10",)):
            cand = os.path.join(base, *rel, "FieldMax2Lib.dll")
            tried.append(cand)
            if os.path.isfile(cand):
                return cand
        found = sorted(glob.glob(os.path.join(base, "**", "FieldMax2Lib.dll"), recursive=True),
                       key=lambda f: (arch not in f.lower(), f))
        tried.append(os.path.join(base, "**", "FieldMax2Lib.dll"))
        if found:
            return found[0]
    raise MeterError("FieldMax2Lib.dll not found. Looked in: " + "; ".join(tried) +
                     ". Install the FieldMaxII PC software or pass --dll PATH.")
