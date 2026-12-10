"""Thorlabs PM100-series consoles (PM100D2, PM100A, ...) with photodiode heads via the TLPMX DLL.

The DLL is only used as a SCPI pipe (``TLPMX_writeRaw`` / ``TLPMX_readRaw``), exactly as in
Thorlabs' ``PM_WriteReadRaw.py`` example, so everything else is documented SCPI
(see Thorlabs/Light_Analysis_Examples, ``commandDocu/pm100d2.html``).

Two acquisition modes, chosen from the model name reported by ``*IDN?``:

* **queue** (PM100D2/D3, newer consoles): the meter's internal measurement queue (10 entries):

    ABOR; CONF:POW; SENS:AVER 100; INIT:CONT      # 1 kHz / 100 = 10 Hz, one entry per 0.1 s
    FETC:ARR:TEXT? 0,8,0                          # -> "<n>,<w1>,...,<wn>", oldest first

* **polled** (PM100A, PM100D, PM100USB: no queue commands): a background thread calls
  ``MEAS:POW?`` on a 10 Hz schedule with the meter's averaging count tuned so each reading
  integrates ~80 ms, and buffers the results.

Both mirror the FieldMaxII behaviour (10 Hz samples, <= 8 per read, drained at the start of a
recording), so the acquisition engine needs no special-casing.  Needs the Thorlabs Optical Power
Monitor software / VISA drivers installed (provides ``TLPMX_64.dll``).
"""

from __future__ import annotations

import csv
import ctypes as c
import logging
import os
import threading
import time
from collections import deque
from typing import Callable, Protocol

from .meter import CHUNK, SAMPLE_RATE_HZ, MeterError, PowerMeter, WavelengthInfo

log = logging.getLogger(__name__)
_QUIET = ('FETC:ARR:TEXT?', 'MEAS:POW?')  # data polling (several times a second): not logged

DEFAULT_DLL_PATH = r"C:\Program Files\IVI Foundation\VISA\Win64\Bin\TLPMX_64.dll"
AVG_FOR_10HZ = 100  # slow measurement system runs at 1 kHz / AVG
ZERO_TIMEOUT_S = 20.0
ZERO_POLL_S = 0.1
LEGACY_MODELS = {"PM100A", "PM100D", "PM100USB"}  # no FETC:ARR queue
TARGET_INTEGRATION_S = 0.08  # polled mode: per-reading averaging time (leaves slack in 0.1 s)
LEGACY_ZERO_WAIT_S = 6.0  # used if the meter cannot report zeroing state


class ScpiTransport(Protocol):
    def write(self, cmd: str) -> None: ...
    def read(self) -> str: ...
    def close(self) -> None: ...


class TlpmxTransport:
    """SCPI over ``TLPMX_64.dll`` (ctypes)."""

    def __init__(self, dll_path: str | None = None, resource: str | None = None) -> None:
        path = dll_path or os.environ.get("TLPMX_DLL") or DEFAULT_DLL_PATH
        try:
            self._lib = lib = c.cdll.LoadLibrary(path)
        except (OSError, AttributeError) as e:
            raise MeterError(f"Cannot load Thorlabs driver {path!r}: {e}") from e
        i32, u32, u16, cp = c.c_int32, c.c_uint32, c.c_uint16, c.c_char_p
        for name, args in {
            "TLPMX_findRsrc": [u32, c.POINTER(u32)],
            "TLPMX_getRsrcName": [u32, u32, cp],
            "TLPMX_init": [cp, u16, u16, c.POINTER(u32)],
            "TLPMX_close": [u32],
            "TLPMX_writeRaw": [u32, cp],
            "TLPMX_readRaw": [u32, cp, u32, c.POINTER(u32)],
            "TLPMX_errorMessage": [u32, i32, cp],
        }.items():
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = i32, args
        self._h = u32(0)
        self._open = False
        self._last = ""
        count = u32(0)
        self._chk(lib.TLPMX_findRsrc(0, c.byref(count)), "findRsrc")
        log.info("TLPMX_findRsrc: %d device(s)", count.value)
        if count.value == 0:
            raise MeterError("No Thorlabs power meter found (plugged in? Thorlabs VISA driver active?)")
        names: list[bytes] = []
        for i in range(count.value):
            buf = c.create_string_buffer(256)
            self._chk(lib.TLPMX_getRsrcName(0, i, buf), "getRsrcName")
            names.append(buf.value)
            log.info("  resource[%d] = %s", i, buf.value.decode(errors="replace"))
        candidates = [resource.encode()] if resource else names
        failures = []
        for name_b in candidates:
            # IDQuery=1 checks the model against the driver's list; fall back to 0 if refused.
            for idq in (1, 0):
                handle = u32(0)
                status = lib.TLPMX_init(name_b, idq, 0, c.byref(handle))
                log.info("TLPMX_init(%s, IDQuery=%d) -> status 0x%08X",
                         name_b.decode(errors="replace"), idq, status & 0xFFFFFFFF)
                if status >= 0:
                    self._h = handle
                    self._open = True
                    log.info("opened %s (IDQuery=%d)", name_b.decode(errors="replace"), idq)
                    return
                failures.append(f"{name_b.decode(errors='replace')} (IDQuery={idq}): "
                                f"{self._message(status)}")
                log.warning("init failed: %s", failures[-1])
        raise MeterError(
            "TLPMX init failed. " + " | ".join(failures) +
            "  (If the Thorlabs Optical Power Monitor app is running, close it: it holds the meter.)")

    def _message(self, status: int) -> str:
        msg = c.create_string_buffer(512)
        try:
            self._lib.TLPMX_errorMessage(self._h, status, msg)
        except Exception:
            pass
        return f"{msg.value.decode(errors='replace') or 'unknown error'} [0x{status & 0xFFFFFFFF:08X}]"

    def _chk(self, status: int, what: str) -> None:
        if status < 0:  # positive values are warnings
            raise MeterError(f"TLPMX {what} failed: {self._message(status)}")

    def write(self, cmd: str) -> None:
        if not cmd.startswith(_QUIET):
            log.debug("SCPI > %s", cmd)
        self._last = cmd
        self._chk(self._lib.TLPMX_writeRaw(self._h, cmd.encode("ascii")), f"write {cmd!r}")

    def read(self) -> str:
        buf = c.create_string_buffer(4096)
        n = c.c_uint32(0)
        self._chk(self._lib.TLPMX_readRaw(self._h, buf, 4096, c.byref(n)),
                  f"read (after {self._last!r})")
        reply = buf.raw[: n.value].decode("ascii", "replace").strip()
        if not self._last.startswith(_QUIET):
            log.debug("SCPI < %s", reply)
        return reply

    def close(self) -> None:
        if self._open:
            self._open = False
            self._lib.TLPMX_close(self._h)


def _csv_fields(s: str) -> list[str]:
    return next(csv.reader([s], skipinitialspace=True), [])


class ThorlabsMeter(PowerMeter):
    """PM100-series console + photodiode head (e.g. S170C slide sensor, S121C)."""

    name = "PM100"

    def __init__(self, dll_path: str | None = None, resource: str | None = None,
                 transport_factory: Callable[[], ScpiTransport] | None = None) -> None:
        super().__init__()
        self._factory = transport_factory or (lambda: TlpmxTransport(dll_path, resource))
        self._t: ScpiTransport | None = None
        self.sensor = ""
        self.sensor_serial = ""
        self.polled = False  # True for consoles without the measurement queue
        self._buf: deque[float] = deque(maxlen=100)
        self._buf_lock = threading.Lock()
        self._reader_stop: threading.Event | None = None
        self._reader: threading.Thread | None = None
        self._reader_error: str | None = None
        self.missed_slots = 0

    def describe(self) -> str:
        sensor = f"  +  {self.sensor} S/N {self.sensor_serial}" if self.sensor else ""
        return f"{self.name} S/N {self.serial}{sensor}"

    # -- low level -------------------------------------------------------------
    def _q(self, cmd: str) -> str:
        assert self._t is not None
        self._t.write(cmd)
        return self._t.read()

    def _w(self, cmd: str) -> None:
        assert self._t is not None
        self._t.write(cmd)

    def _errors(self) -> list[str]:
        """Pop the SCPI error queue; returns messages (empty list = no error)."""
        out = []
        for _ in range(20):
            code, _, msg = self._q("SYST:ERR?").partition(",")
            try:
                if int(code) == 0:  # "+0" on the PM100A
                    break
            except ValueError:
                break
            out.append(f"{code} {msg.strip(chr(34))}")
        return out

    def _start_stream(self) -> None:
        """Queue mode: (re)start continuous measurement."""
        self._w("ABOR")  # stops any measurement and flushes the queue
        self._w("CONF:POW")
        self._w("INIT:CONT")

    def _fetch(self) -> list[float]:
        reply = self._q(f"FETC:ARR:TEXT? 0,{CHUNK},0")
        parts = [p for p in reply.split(",") if p.strip()]
        if not parts:
            return []
        try:
            n = int(float(parts[0]))
            return [float(x) for x in parts[1 : 1 + n]]
        except ValueError as e:
            raise MeterError(f"Unexpected FETC reply {reply!r}") from e

    # -- polled mode (PM100A etc.) -----------------------------------------------
    def _time_meas(self, n: int) -> float:
        t0 = time.monotonic()
        for _ in range(n):
            self._q("MEAS:POW?")
        return (time.monotonic() - t0) / n

    def _calibrate_average(self) -> None:
        """Choose SENS:AVER:COUN so one MEAS:POW? integrates about TARGET_INTEGRATION_S."""
        self._w("SENS:AVER:COUN 1")
        t1 = self._time_meas(5)
        self._w("SENS:AVER:COUN 50")
        t50 = self._time_meas(3)
        per = (t50 - t1) / 49
        count = 1
        if per > 1e-5:
            count = max(1, min(500, round((TARGET_INTEGRATION_S - t1) / per) + 1))
        self._w(f"SENS:AVER:COUN {count}")
        t_n = self._time_meas(3)
        log.info("averaging calibration: 1 avg=%.1f ms, 50 avg=%.1f ms, -> count %d (%.1f ms/reading)",
                 t1 * 1e3, t50 * 1e3, count, t_n * 1e3)

    def _start_reader(self) -> None:
        stop = threading.Event()
        self._reader_stop, self._reader_error = stop, None
        with self._buf_lock:
            self._buf.clear()
        self._reader = threading.Thread(target=self._reader_loop, args=(stop,), daemon=True,
                                        name="thorlabs-reader")
        self._reader.start()

    def _reader_loop(self, stop: threading.Event) -> None:
        period = 1.0 / SAMPLE_RATE_HZ
        nxt = time.monotonic()
        while not stop.is_set():
            try:
                with self._lock:
                    if stop.is_set() or self._t is None:
                        return
                    value = float(self._q("MEAS:POW?"))
            except Exception as e:  # lost USB link, driver error, bad reply...
                if not stop.is_set():
                    log.error("reader thread failed: %s", e)
                    self._reader_error = f"Read failed: {e}"
                    self._connected = False
                return
            with self._buf_lock:
                self._buf.append(value)
            nxt += period
            delay = nxt - time.monotonic()
            if delay < -period:  # fell behind by more than a slot: resynchronise
                self.missed_slots += 1
                log.warning("reader fell behind the 10 Hz schedule by >0.1 s (%d so far); "
                            "readings are being delayed", self.missed_slots)
                nxt = time.monotonic()
            elif delay > 0:
                stop.wait(delay)

    def _stop_reader(self) -> None:
        if self._reader_stop is not None:
            self._reader_stop.set()
        self._reader = self._reader_stop = None

    def _guard(self, fn, what: str):
        try:
            return fn()
        except MeterError:
            self._connected = False
            raise
        except Exception as e:
            self._connected = False
            raise MeterError(f"{what} failed: {e}") from e

    def _require(self) -> None:
        if self._t is None or not self._connected:
            raise MeterError(self._reader_error or "Meter not connected")

    # -- PowerMeter ------------------------------------------------------------
    def connect(self) -> None:
        with self._lock:
            self._release()
            try:
                self._t = self._factory()
                idn = _csv_fields(self._q("*IDN?"))
                if len(idn) < 3:
                    raise MeterError("Meter did not identify itself")
                self.name, self.serial = idn[1].strip() or "PM100", idn[2].strip()
                self.polled = self.name.upper() in LEGACY_MODELS
                sid = _csv_fields(self._q("SYST:SENS:IDN?"))
                self.sensor = sid[0].strip() if sid else ""
                self.sensor_serial = sid[1].strip() if len(sid) > 1 else ""
                if not self.sensor or self.sensor.lower().startswith("no sensor"):
                    raise MeterError("Power meter found but no sensor head is connected")
                self._errors()  # discard stale errors
                self._w("SENS:POW:UNIT W")
                self._w("SENS:POW:RANG:AUTO 1")
                if self.polled:
                    self._calibrate_average()
                else:
                    self._w(f"SENS:AVER {AVG_FOR_10HZ}")
                    self._start_stream()
                errs = self._errors()
                if errs:
                    raise MeterError("Meter rejected setup: " + "; ".join(errs))
                self._connected = True
                if self.polled:
                    self._start_reader()
                log.info("connected: %s (%s mode)", self.describe(),
                         "polled" if self.polled else "queue")
            except MeterError as e:
                log.error("connect failed: %s", e)
                self._release()
                raise
            except Exception as e:
                log.exception("connect failed")
                self._release()
                raise MeterError(str(e) or type(e).__name__) from e

    def _release(self) -> None:
        self._stop_reader()
        t, self._t, self._connected = self._t, None, False
        if t is not None:
            if not self.polled:
                try:
                    t.write("ABOR")
                except Exception:
                    pass
            try:
                t.close()
            except Exception:
                pass

    def disconnect(self) -> None:
        with self._lock:
            self._release()

    def read(self) -> list[float]:
        if self.polled:
            self._require()
            with self._buf_lock:
                return [self._buf.popleft() for _ in range(min(CHUNK, len(self._buf)))]
        with self._lock:
            self._require()
            return self._guard(self._fetch, "Read")

    def drain(self) -> None:
        if self.polled:
            self._require()
            with self._buf_lock:
                self._buf.clear()
            return
        with self._lock:
            self._require()

            def go():
                for _ in range(20):  # queue holds <= 10 entries
                    if not self._fetch():
                        return

            self._guard(go, "Drain")

    def _wait_zero_done(self) -> None:
        deadline = time.monotonic() + ZERO_TIMEOUT_S
        while True:
            try:
                state = self._q("SENS:CORR:COLL:ZERO:STAT?").strip()
            except MeterError:
                # Older consoles don't report zeroing state: wait a fixed time instead.
                log.info("meter cannot report zeroing state; waiting %.0f s", LEGACY_ZERO_WAIT_S)
                self._errors()  # discard the 'undefined header' this provoked
                time.sleep(LEGACY_ZERO_WAIT_S)
                return
            try:
                if float(state) == 0:
                    return
            except ValueError:
                pass
            if time.monotonic() > deadline:
                self._w("SENS:CORR:COLL:ZERO:ABOR")
                raise MeterError("Zeroing timed out")
            time.sleep(ZERO_POLL_S)

    def zero(self) -> None:
        with self._lock:  # also blocks the polled reader thread while zeroing
            self._require()

            def go():
                self._errors()
                self._w("SENS:CORR:COLL:ZERO")
                self._wait_zero_done()
                errs = self._errors()
                if self.polled:
                    with self._buf_lock:
                        self._buf.clear()
                else:
                    self._start_stream()  # zeroing interrupts the stream; restart (also flushes)
                if errs:
                    raise MeterError("Zeroing failed: " + "; ".join(errs) +
                                     " (is the sensor fully covered?)")

            self._guard(go, "Zeroing")

    def get_wavelength(self) -> WavelengthInfo:
        with self._lock:
            self._require()

            def go():
                cur = float(self._q("SENS:CORR:WAV?"))
                lo = float(self._q("SENS:CORR:WAV? MIN"))
                hi = float(self._q("SENS:CORR:WAV? MAX"))
                return WavelengthInfo(round(cur), round(lo), round(hi))

            return self._guard(go, "Wavelength query")

    def set_wavelength(self, nm: int) -> WavelengthInfo:
        with self._lock:
            self._require()
            self._guard(lambda: self._w(f"SENS:CORR:WAV {int(nm)}"), "Wavelength set")
        return self.get_wavelength()  # the meter coerces out-of-range values
