import argparse

from .clock import Clock
from .meter import FieldMaxMeter, SimulatedMeter


def main() -> None:
    p = argparse.ArgumentParser(prog="laserpower", description="Laser power measurement TUI")
    p.add_argument("--meter", choices=["fieldmax", "thorlabs"], default="fieldmax",
                   help="power meter type (default: fieldmax = Coherent FieldMaxII; "
                        "thorlabs = PM100D2 + S170C via TLPMX)")
    p.add_argument("--simulate", action="store_true",
                   help="use a simulated meter (no hardware / non-Windows)")
    p.add_argument("--sim-speed", type=float, default=1.0,
                   help="with --simulate: run experiments this many times faster than real time")
    p.add_argument("--dll", help="path to the meter's DLL (FieldMax2Lib.dll, or TLPMX_64.dll for "
                                 "--meter thorlabs); defaults to the vendor install paths, or "
                                 "$FIELDMAX2LIB_DLL / $TLPMX_DLL")
    p.add_argument("--resource", help="thorlabs only: VISA resource name if several meters are "
                                      "attached (default: first one found)")
    p.add_argument("--log-dir", default="logs", help="where the date-stamped log file is written")
    p.add_argument("--output-dir", default="data", help="where CSV files are written")
    a = p.parse_args()

    from .app import LaserPowerApp
    from .logs import setup_logging

    log_path = setup_logging(a.log_dir)

    if a.simulate:
        clock = Clock(a.sim_speed)
        meter = SimulatedMeter(clock)
    else:
        clock = Clock()
        if a.meter == "thorlabs":
            from .thorlabs import ThorlabsMeter
            meter = ThorlabsMeter(a.dll, a.resource)
        else:
            meter = FieldMaxMeter(a.dll)
    LaserPowerApp(meter, clock, a.output_dir, log_path).run()


if __name__ == "__main__":
    main()
