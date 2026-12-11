"""CSV output in the layout used by the dev notebook (omero-metrics input format)."""

from __future__ import annotations

import csv
import re
import socket
import datetime as dt
from dataclasses import dataclass
from pathlib import Path

from .acquisition import Reading

COLUMNS = ["acquisition_datetime", "light_source", "power_meter", "measuring_location",
           "power_set_point", "power_mw", "integration_time_seconds"]


@dataclass
class RunInfo:
    light_source: str
    power_meter: str
    location: str
    wavelength_nm: int
    computer_name: str = ""
    note: str = ""


def computer_name() -> str:
    return socket.gethostname().split(".")[0] or "unknown"


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_") or "unknown"


def _ts(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S.%f")


class CsvRecorder:
    """Writes readings as they arrive so a crash or abort never loses data.

    The file is called ``*-INPROGRESS.csv`` until :meth:`close`, which renames it to
    the final name, or to ``*-partial.csv`` if the run did not finish.
    """

    def __init__(self, out_dir: Path, prefix: str, info: RunInfo, start_epoch: float) -> None:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.fromtimestamp(start_epoch).strftime("%Y%m%d-%H%M%S")
        self._base = f"{prefix}-{_safe(info.computer_name)}-{info.wavelength_nm}nm-{stamp}"
        self._dir = out_dir
        self._tmp = out_dir / f"{self._base}-INPROGRESS.csv"
        self._info = info
        self._fh = open(self._tmp, "w", newline="")
        self._w = csv.writer(self._fh)
        w = self._w
        w.writerow(["#computer_name"]); w.writerow([info.computer_name])
        w.writerow(["#notes"]); w.writerow([info.note])
        w.writerow(["#light_sources"]); w.writerow([info.light_source])
        w.writerow(["#power_meters"]); w.writerow([info.power_meter])
        w.writerow(["#acquisition_datetime"]); w.writerow([_ts(start_epoch)])
        w.writerow(["#input_data"]); w.writerow(["##power_measurements"])
        w.writerow(COLUMNS)
        self._fh.flush()
        self.path = self._tmp

    def add(self, r: Reading) -> None:
        i = self._info
        set_point = "" if r.set_point != r.set_point else f"{r.set_point:g}"  # blank = untagged
        self._w.writerow([_ts(r.epoch), i.light_source, i.power_meter, i.location,
                          set_point, f"{r.power_w * 1000:.6g}", f"{r.integration_s:g}"])
        self._fh.flush()

    def close(self, completed: bool) -> Path:
        self._fh.close()
        final = self._dir / f"{self._base}{'' if completed else '-partial'}.csv"
        self._tmp.replace(final)
        self.path = final
        return final
