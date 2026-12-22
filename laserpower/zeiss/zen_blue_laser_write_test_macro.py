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

Edit TEST_LINE below if you want a different line (405, 488, 561 or 639).
Output: Documents\\zen_blue_laser_write_test_<computer>.txt. IronPython 2.7.
"""
from __future__ import print_function

import os
import sys
import time

TEST_LINE = "488"
FACTOR = 2.0  # test value = original * FACTOR (clipped to avoid going past the top)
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


def apply_value(cid, value):
    """Set PARAM on just this component and apply; returns seconds taken."""
    hs = Zen.Devices.ReadHardwareSetting()  # noqa: F821
    hs.SetAllComponentInactive()
    hs.SetComponentActive(cid)
    try:
        hs.SetParameter(cid, PARAM, float(value))
    except Exception as e:
        say("  SetParameter(float) failed (%s); trying string" % str(e)[:80])
        hs.SetParameter(cid, PARAM, str(value))
    t = time.time()
    Zen.Devices.ApplyHardwareSetting(hs)  # noqa: F821
    return time.time() - t


def main():
    cid = "MTBLKM980LaserLine%s" % TEST_LINE
    say("ZEN blue laser write test   %s   component %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), cid))
    try:
        Zen  # noqa: F821
    except NameError:
        say("Run this inside ZEN.")
        return
    if Zen.Acquisition.IsLiveRunning or Zen.Acquisition.IsContinuousRunning:  # noqa: F821
        say("A live/continuous scan is running - stop it first. Nothing was changed.")
        return

    hs, orig, dt = read_value(cid)
    say("original %s = %r  (type %s)   ReadHardwareSetting+GetParameter took %.3f s" % (PARAM, orig, type(orig).__name__, dt))
    try:
        orig_f = float(orig)
    except Exception:
        say("Cannot interpret the original value as a number; stopping without changes.")
        return
    try:
        say("MaxPowerMilliWatts = %r, IsEnabled = %r" % (hs.GetParameter(cid, "MaxPowerMilliWatts"),
                                                         hs.GetParameter(cid, "IsEnabled")))
    except Exception as e:
        say("could not read extra parameters: %s" % e)

    test = orig_f * FACTOR if orig_f > 0 else 0.01
    try:
        say("")
        say("setting %s = %r ..." % (PARAM, test))
        dt = apply_value(cid, test)
        say("  ApplyHardwareSetting took %.3f s" % dt)
        for i in range(3):
            time.sleep(0.5)
            _, v, rdt = read_value(cid)
            say("  read back after %.1f s: %r   (read took %.3f s)" % (0.5 * (i + 1), v, rdt))
    except Exception as e:
        say("  TEST FAILED: %s: %s" % (type(e).__name__, e))
    finally:
        say("")
        say("restoring original %r ..." % orig)
        try:
            dt = apply_value(cid, orig)
            say("  restore apply took %.3f s" % dt)
            time.sleep(0.5)
            _, v, _ = read_value(cid)
            say("  value after restore: %r  (original was %r)" % (v, orig))
            if abs(float(v) - orig_f) > 1e-9 * max(1.0, abs(orig_f)):
                say("  !! DIFFERENT from the original: please set %s back by hand in ZEN" % cid)
        except Exception as e:
            say("  !! RESTORE FAILED (%s). Original value was %r: set it back by hand in ZEN." % (e, orig))

        out = os.path.join(os.path.expanduser("~"), "Documents",
                           "zen_blue_laser_write_test_%s.txt" % os.environ.get("COMPUTERNAME", "pc"))
        try:
            f = open(out, "w")
            f.write("\n".join(lines) + "\n")
            f.close()
            say("Report written to %s" % out)
        except Exception as e:
            say("Could not write report (%s); copy the macro output." % e)


main()
