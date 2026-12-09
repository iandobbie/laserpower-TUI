"""Fake PM100D2 speaking the SCPI subset ThorlabsMeter uses (per Thorlabs' pm100d2 docs)."""

import re

from laserpower.meter import MeterError


class FakePM100D2:
    CAP = 10

    def __init__(self, clock, sensor_connected=True, base_power_w=0.005, background_w=2e-5):
        self.clock, self.sensor_connected = clock, sensor_connected
        self.base, self.background, self.offset = base_power_w, background_w, 0.0
        self.avg = 1
        self.streaming = False
        self.queue: list[float] = []
        self.seen = 0
        self.t_ref = 0.0
        self.errors: list[str] = []
        self.wl = 488
        self.zero_polls = 0
        self.fail_zero = False
        self.alive = True
        self.log: list[str] = []
        self._reply = ""
        self.closed = False

    def _advance(self):
        if not self.streaming:
            return
        total = int((self.clock.now() - self.t_ref) * 1000 / self.avg)
        for i in range(self.seen, total):
            if len(self.queue) < self.CAP:  # full queue discards new results
                self.queue.append(self.base + self.background - self.offset)
        self.seen = total

    def write(self, cmd: str) -> None:
        if not self.alive:
            raise OSError("device gone")
        self.log.append(cmd)
        self._advance()
        u = cmd.strip().upper()
        self._reply = ""
        if u == "*IDN?":
            self._reply = "Thorlabs,PM100D2,P0000001,1.0.0"
        elif u == "SYST:SENS:IDN?":
            self._reply = ('"S170C","12345678","1-JAN-2025",1,3,33' if self.sensor_connected
                           else '"No sensor","","",0,0,0')
        elif u.startswith("SENS:AVER "):
            self.avg = int(u.split()[1])
        elif u == "ABOR":
            self.streaming, self.queue = False, []
        elif u == "INIT:CONT":
            self.streaming, self.t_ref, self.seen = True, self.clock.now(), 0
        elif u in ("CONF:POW", "SENS:POW:UNIT W", "SENS:POW:RANG:AUTO 1"):
            pass
        elif u.startswith("FETC:ARR:TEXT?"):
            n = int(u.split("?")[1].split(",")[1])
            take, self.queue = self.queue[:n], self.queue[n:]
            self._reply = f"{len(take)}," + ",".join(f"{v:.6e}" for v in take) if take else "0"
        elif m := re.fullmatch(r"SENS:CORR:WAV (\d+)", u):
            self.wl = min(1100, max(350, int(m.group(1))))
        elif u == "SENS:CORR:WAV?":
            self._reply = str(float(self.wl))
        elif u == "SENS:CORR:WAV? MIN":
            self._reply = "350"
        elif u == "SENS:CORR:WAV? MAX":
            self._reply = "1100"
        elif u == "SENS:CORR:COLL:ZERO":
            self.zero_polls = 3
            if self.fail_zero:
                self.errors.append('-221,"Settings conflict"')
            else:
                self.offset = self.background
        elif u == "SENS:CORR:COLL:ZERO:STAT?":
            self._reply = "1" if self.zero_polls > 0 else "0"
            self.zero_polls = max(0, self.zero_polls - 1)
        elif u == "SYST:ERR?":
            self._reply = self.errors.pop(0) if self.errors else '0,"No error"'
        else:
            self.errors.append('-113,"Undefined header"')
            if u.endswith("?"):
                self._reply = None  # real meter just never answers -> read times out

    def read(self) -> str:
        if not self.alive:
            raise OSError("device gone")
        if self._reply is None:
            raise MeterError("Timeout expired before operation completed.")
        return self._reply

    def close(self) -> None:
        self.closed = True


class FakePM100A(FakePM100D2):
    """Older console: no FETC:ARR queue, no zero-state query; polled via MEAS:POW?."""

    def write(self, cmd: str) -> None:
        u = cmd.strip().upper()
        if u == "*IDN?":
            self.log.append(cmd)
            self._reply = "Thorlabs,PM100A,P1000558,2.2.0"
        elif u.startswith("SENS:AVER:COUN "):
            self.log.append(cmd)
            self.avg = int(u.split()[1])
            self._reply = ""
        elif u == "MEAS:POW?":
            self.log.append(cmd)
            self._reply = f"{self.base + self.background - self.offset:.8E}"
        elif u.startswith(("ABOR", "INIT:CONT", "FETC", "SENS:AVER ", "SYST:SENS1")) or \
                u == "SENS:CORR:COLL:ZERO:STAT?":
            self.log.append(cmd)
            self.errors.append('-113,"Undefined header"')
            self._reply = None if u.endswith("?") else ""
        else:
            super().write(cmd)
