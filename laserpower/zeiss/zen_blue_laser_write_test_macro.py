# -*- coding: utf-8 -*-
"""ZEN blue macro: can a script change a laser line's Intensity, and how fast? (restores it)

The hardware survey showed components MTBLKM980LaserLine405/488/561/639, each with an
'Intensity' parameter (and IsEnabled, MaxPowerMilliWatts). This macro tests, for ONE line:
  1. read Intensity;  2. set it to a different value and apply;  3. read it back;
  4. put the original back and apply;  5. read back again to confirm.
It prints how long each read/apply takes (needed to plan a time series) and writes a report.

SAFETY
  * It never enables a laser, opens a shutter, or starts a scan: no light is emitted by this macro.
    (Laser enable/shutters stay as they are. In the survey the lasers were off and shutters closed.)
  * Only the one chosen laser-line component is activated for the apply; everything else in the
    setting is made inactive first so nothing else is re-applied (stage, focus, ...).
  * The original value is restored in a finally block, even if a step fails.
  * Do not run during an acquisition.

Version 2: tries several test values (x2, x10, x100 of the original, plus the string form), checks
whether the setting object itself accepted the value BEFORE applying, and records the state of the
laser and shutter, so the report separates "setting object ignored it", "hardware ignored it" and
"value was snapped to a step". Run it twice: once with MODE off (lasers idle), once with MODE manual
while a Live scan is running. The macro never enables a laser or opens a shutter itself.

MODE (below):
  off      (default) refuses to run if a scan is running; no light is emitted. Lasers are idle.
  manual   for the laser-ON test. YOU start a Live scan in ZEN's normal way first (the system then
           switches the laser on by itself); the macro does not start or stop any scan. LIGHT IS
           EMITTED, so: put the power meter on the objective or use a beam stop/no sample, never
           look into the objective, and select only the track for TEST_LINE in the experiment.
           In this mode only x2 and x10 are tried. Stop the Live scan yourself afterwards.

Edit TEST_LINE below if you want a different line (405, 488, 561 or 639).
Output: Documents\\zen_blue_laser_write_test_<computer>.txt. IronPython 2.7.
"""
from __future__ import print_function

import os
import sys
import time

TEST_LINE = "488"
MODE = "off"   # "off" or "manual" (see above)
FACTORS = (2.0, 10.0, 100.0)  # test values = original * factor ("manual" uses only the first two)
PARAM = "Intensity"

lines = []


def say(msg=""):
    lines.append(str(msg))
    try:
        print(msg)
    except Exception:
        pass


def read_value(cid):
    t = time.time()
    hs = Zen.Devices.ReadHardwareSetting()  # noqa: F821
    v = hs.GetParameter(cid, PARAM)
    return hs, v, time.time() - t


def state(label, line):
    """Print laser / shutter state so reports from laser-off and laser-on runs can be compared."""
    hs = Zen.Devices.ReadHardwareSetting()  # noqa: F821
    for cid, names in (("MTBLKM980Laser%s" % line, ("IsEnabled", "LaserStatus", "IsWarmingUp", "WarmUpProgress")),
                       ("MTBLKM980LaserLine%s" % line, ("IsEnabled", "Intensity", "IsTuning", "LaserLineStatus")),
                       ("MTBLKM980Shutter%s" % line, ("IsClosed",))):
        vals = []
        for n in names:
            try:
                vals.append("%s=%r" % (n, hs.GetParameter(cid, n)))
            except Exception as e:
                vals.append("%s=<%s>" % (n, str(e)[:30]))
        say("  [%s] %s: %s" % (label, cid, ", ".join(vals)))


def apply_value(cid, value, as_string):
    """Set PARAM on just this component, check the setting object took it, apply, return timings."""
    hs = Zen.Devices.ReadHardwareSetting()  # noqa: F821
    hs.SetAllComponentInactive()
    hs.SetComponentActive(cid)
    v = repr(value) if as_string else float(value)
    hs.SetParameter(cid, PARAM, v)
    say("    in the setting object after SetParameter(%s %r): %r" % (type(v).__name__, v, hs.GetParameter(cid, PARAM)))
    t = time.time()
    Zen.Devices.ApplyHardwareSetting(hs)  # noqa: F821
    return time.time() - t


def main():
    cid = "MTBLKM980LaserLine%s" % TEST_LINE
    say("ZEN blue laser write test v2   %s   component %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), cid))
    try:
        Zen  # noqa: F821
    except NameError:
        say("Run this inside ZEN.")
        return
    running = Zen.Acquisition.IsLiveRunning or Zen.Acquisition.IsContinuousRunning  # noqa: F821
    say("MODE = %s, scan running = %s" % (MODE, running))
    if MODE == "off" and running:
        say("A live/continuous scan is running - stop it first (or set MODE = 'manual'). Nothing was changed.")
        return
    if MODE == "manual" and not running:
        say("MODE is 'manual' but no Live/Continuous scan is running. Start Live in ZEN first. Nothing was changed.")
        return
    factors = FACTORS[:2] if MODE == "manual" else FACTORS

    hs, orig, dt = read_value(cid)
    say("original %s = %r  (type %s)   read took %.3f s" % (PARAM, orig, type(orig).__name__, dt))
    try:
        orig_f = float(orig)
    except Exception:
        say("Cannot interpret the original value as a number; stopping without changes.")
        return
    try:
        say("all parameters of %s: %s" % (cid, ", ".join(hs.GetAllParameterNames(cid))))
    except Exception as e:
        say("could not list parameters: %s" % e)
    state("before", TEST_LINE)
    try:
        for factor in factors:
            for as_string in (False, True):
                test = orig_f * factor
                say("")
                say("setting %s = %r (%s) ..." % (PARAM, test, "string" if as_string else "float"))
                try:
                    dt = apply_value(cid, test, as_string)
                    say("    ApplyHardwareSetting took %.3f s" % dt)
                    time.sleep(1.0)
                    _, v, _ = read_value(cid)
                    say("    read back from hardware 1 s later: %r  %s" % (v, "<-- CHANGED" if abs(float(v) - orig_f) > 1e-9 else "(unchanged)"))
                except Exception as e:
                    say("    FAILED: %s: %s" % (type(e).__name__, e))
    finally:
        say("")
        say("restoring original %r ..." % orig)
        try:
            dt = apply_value(cid, orig_f, False)
            say("  restore apply took %.3f s" % dt)
            time.sleep(1.0)
            _, v, _ = read_value(cid)
            say("  value after restore: %r  (original was %r)" % (v, orig))
            if abs(float(v) - orig_f) > 1e-9 * max(1.0, abs(orig_f)):
                say("  !! DIFFERENT from the original: please set %s back by hand in ZEN" % cid)
        except Exception as e:
            say("  !! RESTORE FAILED (%s). Original value was %r: set it back by hand in ZEN." % (e, orig))
        state("after", TEST_LINE)

        out = os.path.join(os.path.expanduser("~"), "Documents",
                           "zen_blue_laser_write_test_v2_%s.txt" % os.environ.get("COMPUTERNAME", "pc"))
        try:
            f = open(out, "w")
            f.write("\n".join(lines) + "\n")
            f.close()
            say("Report written to %s" % out)
        except Exception as e:
            say("Could not write report (%s); copy the macro output." % e)


main()
