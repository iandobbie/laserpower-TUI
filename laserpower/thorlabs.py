"""Thorlabs PM100D2 console + S170C (or any photodiode head) via the TLPMX driver DLL.

The DLL is only used as a SCPI pipe (``TLPMX_writeRaw`` / ``TLPMX_readRaw``), exactly as in
Thorlabs' ``PM_WriteReadRaw.py`` example, so everything else is documented SCPI
(see Thorlabs/Light_Analysis_Examples, ``commandDocu/pm100d2.html``).

Continuous recording uses the meter's internal measurement queue (10 entries):

    ABOR; CONF:POW; SENS:AVER 100; INIT:CONT      # 1 kHz / 100 = 10 Hz, one entry per 0.1 s
    FETC:ARR:TEXT? 0,8,0                          # -> "<n>,<w1>,...,<wn>", oldest first

which mirrors the FieldMaxII behaviour (10 Hz samples, <= 8 per read, drained at the start of a
recording), so the acquisition engine needs no special-casing.  Needs the Thorlabs Optical Power
Monitor software / VISA drivers installed (provides ``TLPMX_64.dll``).
"""

from __future__ import annotations

import csv
import ctypes as c
import logging
import os
import time
from typing import Callable, Protocol

from .meter import CHUNK, MeterError, PowerMeter, WavelengthInfo

log = logging.getLogger(__name__)
_QUIET = ('FETC:ARR:TEXT?',)  # polled several times a second; not worth logging

DEFAULT_DLL_PATH = r"C:\Program Files\IVI Foundation\VISA\Win64\Bin\TLPMX_64.dll"
AVG_FOR_10HZ = 100  # slow measurement system runs at 1 kHz / AVG
ZERO_TIMEOUT_S = 20.0
ZERO_POLL_S = 0.1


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
                log.info("TLPMX_init(%s, IDQuery=%d) -> status 0x%08X", name_b.decode(errors="replace"),
                         idq, status & 0xFFFFFFFF)
                if status >= 0:
                    self._h = handle
                    log.info("opened %s (IDQuery=%d)", name_b.decode(errors="replace"), idq)
                    break
                failures.append(f"{name_b.decode(errors='replace')} (IDQuery={idq}): "
                                f"{self._message(status)}")
                log.warning("init failed: %s", failures[-1])
            else:
                continue
            break
        else:
            raise MeterError("TLPMX init failed. " + " | ".join(failures))
        self._open = True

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
                log.info("TLPMX_init(%s, IDQuery=%d) -> status 0x%08X", name_b.decode(errors="replace"),
                         idq, status & 0xFFFFFFFF)
                if status >= 0:
                    self._h = handle
                    log.info("opened %s (IDQuery=%d)", name_b.decode(errors="replace"), idq)
                    break
                failures.append(f"{name_b.decode(errors='replace')} (IDQuery={idq}): "
                                f"{self._message(status)}")
                log.warning("init failed: %s", failures[-1])
            else:
                continue
            break
        else:
            raise MeterError("TLPMX init failed. " + " | ".join(failures))
        self._open = True

    def _chk(self, status: int, what: str) -> None:
        if status < 0:  # positive values are warnings
            msg = c.create_string_buffer(512)
            try:
                self._lib.TLPMX_errorMessage(self._h, status, msg)
            except Exception:
                pass
            raise MeterError(f"TLPMX {what} failed: {msg.value.decode(errors='replace') or hex(status & 0xFFFFFFFF)}")

    def write(self, cmd: str) -> None:
        if not cmd.startswith(_QUIET):
            log.debug("SCPI > %s", cmd)
        self._chk(self._lib.TLPMX_writeRaw(self._h, cmd.encode("ascii")), f"write {cmd!r}")
        self._last = cmd

    def read(self) -> str:
        buf = c.create_string_buffer(4096)
        n = c.c_uint32(0)
        self._chk(self._lib.TLPMX_readRaw(self._h, buf, 4096, c.byref(n)),
                  f"read (after {getattr(self, '_last', '?')!r})")
        reply = buf.raw[: n.value].decode("ascii", "replace").strip()
        if not getattr(self, "_last", "").startswith(_QUIET):
            log.debug("SCPI < %s", reply)
        return reply

    def close(self) -> None:
        if self._open:
            self._open = False
            self._lib.TLPMX_close(self._h)


def _csv_fields(s: str) -> list[str]:
    return next(csv.reader([s], skipinitialspace=True), [])


class ThorlabsMeter(PowerMeter):
    """PM100D2 + photodiode head (S170C slide sensor)."""

    name = "PM100D2"

    def __init__(self, dll_path: str | None = None, resource: str | None = None,
                 transport_factory: Callable[[], ScpiTransport] | None = None) -> None:
        super().__init__()
        self._factory = transport_factory or (lambda: TlpmxTransport(dll_path, resource))
        self._t: ScpiTransport | None = None
        self.sensor = ""
        self.sensor_serial = ""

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
                if int(code) == 0:
                    break
            except ValueError:
                break
            out.append(f"{code} {msg.strip(chr(34))}")
        return out

    def _start_stream(self) -> None:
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
            raise MeterError("Meter not connected")

    # -- PowerMeter ------------------------------------------------------------
    def connect(self) -> None:
        with self._lock:
            self._release()
            try:
                self._t = self._factory()
                idn = _csv_fields(self._q("*IDN?"))
                if len(idn) < 3:
                    raise MeterError("Meter did not identify itself")
                self.name, self.serial = idn[1].strip() or "PM100D2", idn[2].strip()
                if self._q("SYST:SENS1:CONN?").strip().lower() not in ("1", "true"):
                    raise MeterError("Power meter found but no sensor head is connected")
                sid = _csv_fields(self._q("SYST:SENS1:IDN?"))
                self.sensor = sid[0] if sid else ""
                self.sensor_serial = sid[1] if len(sid) > 1 else ""
                self._errors()  # discard stale errors
                self._w("SENS:POW:UNIT W")
                self._w("SENS:POW:RANG:AUTO 1")
                self._w(f"SENS:AVER {AVG_FOR_10HZ}")
                self._start_stream()
                errs = self._errors()
                if errs:
                    raise MeterError("Meter rejected setup: " + "; ".join(errs))
                self._connected = True
                log.info("connected: %s", self.describe())
            except MeterError as e:
                log.error("connect failed: %s", e)
                self._release()
                raise
            except Exception as e:
                log.exception("connect failed")
                self._release()
                raise MeterError(str(e) or type(e).__name__) from e

    def _release(self) -> None:
        t, self._t, self._connected = self._t, None, False
        if t is not None:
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
        with self._lock:
            self._require()
            return self._guard(self._fetch, "Read")

    def drain(self) -> None:
        with self._lock:
            self._require()

            def go():
                for _ in range(20):  # queue holds <= 10 entries
                    if not self._fetch():
                        return

            self._guard(go, "Drain")

    def zero(self) -> None:
        with self._lock:
            self._require()

            def go():
                self._errors()
                self._w("SENS:CORR:COLL:ZERO")
                deadline = time.monotonic() + ZERO_TIMEOUT_S
                while self._q("SENS:CORR:COLL:ZERO:STAT?").strip() not in ("0", "false"):
                    if time.monotonic() > deadline:
                        self._w("SENS:CORR:COLL:ZERO:ABOR")
                        raise MeterError("Zeroing timed out")
                    time.sleep(ZERO_POLL_S)
                errs = self._errors()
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
