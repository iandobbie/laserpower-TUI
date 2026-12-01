import argparse

from .clock import Clock
from .meter import FieldMaxMeter, SimulatedMeter


def main() -> None:
    p = argparse.ArgumentParser(prog="laserpower", description=__doc__)
    p.add_argument("--simulate", action="store_true",
                   help="use a simulated meter (no hardware / non-Windows)")
    p.add_argument("--sim-speed", type=float, default=1.0,
                   help="with --simulate: run experiments this many times faster than real time")
    p.add_argument("--dll", help="path to FieldMax2Lib.dll (default: vendor install path "
                                 "or $FIELDMAX2LIB_DLL)")
    p.add_argument("--output-dir", default="data", help="where CSV files are written")
    a = p.parse_args()

    from .app import LaserPowerApp

    if a.simulate:
        clock = Clock(a.sim_speed)
        meter = SimulatedMeter(clock)
    else:
        clock = Clock()
        meter = FieldMaxMeter(a.dll)
    LaserPowerApp(meter, clock, a.output_dir).run()


if __name__ == "__main__":
    main()
