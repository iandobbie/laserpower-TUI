"""Date-stamped log file for diagnosing connection and acquisition problems."""

from __future__ import annotations

import datetime as dt
import logging
import platform
import struct
import sys
from pathlib import Path

LOG_NAME = "laserpower"


def setup_logging(log_dir: str | Path = "logs", argv: list[str] | None = None) -> Path | None:
    """Log to ``<log_dir>/laserpower-YYYY-MM-DD.log`` (appended; every line time-stamped).

    Returns the log path, or None if the file could not be created.
    """
    log = logging.getLogger(LOG_NAME)
    log.setLevel(logging.DEBUG)
    log.propagate = False
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()
    try:
        d = Path(log_dir)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"laserpower-{dt.date.today().isoformat()}.log"
        fh = logging.FileHandler(path, encoding="utf-8")
    except OSError as e:
        print(f"warning: cannot write log file in {log_dir!r}: {e}", file=sys.stderr)
        return None
    fh.setFormatter(logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)-7s %(name)s: %(message)s",
                                      "%Y-%m-%d %H:%M:%S"))
    log.addHandler(fh)
    log.info("=" * 60)
    log.info("laserpower started: argv=%s", argv if argv is not None else sys.argv[1:])
    log.info("python %s (%d-bit) on %s", platform.python_version(),
             struct.calcsize("P") * 8, platform.platform())
    return path
