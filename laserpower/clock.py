"""Time source abstraction.

The acquisition engine and the simulated meter both work in *experiment
seconds* taken from a :class:`Clock`.  With ``speed=1`` that is wall-clock time;
with ``speed>1`` (simulation only) a 30 minute run can be demoed in under a
minute.  Tests use :class:`VirtualClock`, which never really sleeps.
"""

from __future__ import annotations

import threading
import time


class Clock:
    def __init__(self, speed: float = 1.0) -> None:
        self.speed = float(speed)
        self._t0 = time.monotonic()
        self._epoch0 = time.time()

    def now(self) -> float:
        """Experiment seconds since the clock was created."""
        return (time.monotonic() - self._t0) * self.speed

    def epoch(self) -> float:
        """Unix timestamp corresponding to :meth:`now`."""
        return self._epoch0 + self.now()

    def wait(self, event: threading.Event, timeout: float) -> bool:
        """Wait up to ``timeout`` experiment seconds; True if ``event`` was set."""
        return event.wait(max(0.0, timeout) / self.speed)


class VirtualClock(Clock):
    """Deterministic clock for tests: ``wait`` advances time instantly."""

    def __init__(self, epoch0: float = 1_700_000_000.0) -> None:
        self.speed = 1.0
        self._t = 0.0
        self._epoch0 = epoch0

    def now(self) -> float:
        return self._t

    def wait(self, event: threading.Event, timeout: float) -> bool:
        if event.is_set():
            return True
        self._t += max(0.0, timeout)
        return event.is_set()
