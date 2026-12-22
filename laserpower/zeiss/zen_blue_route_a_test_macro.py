# -*- coding: utf-8 -*-
"""ZEN blue macro, route A test: set a track's laser power by editing a COPY of the experiment file.

For each level in LEVELS (percent) it:
  1. writes a copy of the active experiment with ONLY the track for LINE active, and that track's
     laser Intensity set to the level (file: laserpower_tmp.czexp, next to the original),
  2. loads that copy into ZEN and makes it the active experiment,
  3. (only if ALLOW_LIGHT) starts a Continuous scan, samples the laser/shutter/monitor-diode
     hardware values for DWELL_S seconds, and stops the scan,
and logs the wall-clock time of every step (epoch seconds, so the FieldMax meter log can be lined up).
At the end it makes your original experiment the active one again and deletes the temporary copy.
Your own experiment file is never modified.

Version 2 (after the first 980 run): StartContinuous() put the system into WIDEFIELD/camera mode (the
shutter stayed closed and the laser monitor never moved), so RUN_MODE below can use
Zen.Acquisition.Execute(experiment) instead, which runs the experiment as ZEN's Start Experiment
button does. A 'fingerprint' of the light path (sideport, reflector, RL/TL switch, shutters) is
logged after every step so we can see exactly WHEN ZEN leaves confocal mode.

SAFETY / HOW TO RUN
  * With ALLOW_LIGHT = False (the default) NO scan is started: it only tests writing and loading the
    experiment copies and reports how long that takes.
  * With ALLOW_LIGHT = True it starts scans, so LIGHT IS EMITTED. Put the power meter on the objective
    (or use no sample and a beam stop), never look into the objective. Keep LEVELS modest.
    To record the meter at the same time, run laserpower in 'Short-term stability' (e.g. 60 s) first.
  * If the macro seems stuck at 'starting scan': StartContinuous may not return until the scan ends.
    Press Stop in ZEN and tell me; that is a result, not a failure.
  * It stops any scan it started if something goes wrong.

SETUP: this macro imports czexp.py. Put the repository's laserpower\\zeiss folder somewhere on the 980
and set ZEISS_DIR below (or set the environment variable LASERPOWER_ZEISS_DIR).
Output: Documents\\zen_blue_route_a_test_<computer>.txt. IronPython 2.7: no Python 3 syntax.
"""
from __future__ import print_function

import os
import sys
import time

# ------------------------------------------------------------------ settings you may edit
LINE = 488                    # laser line to test (nm); the track that uses it is chosen automatically
LEVELS = [0.2, 1.0, 5.0]      # percent
DWELL_S = 6.0                 # seconds of scanning per level ("continuous" mode only)
RUN_MODE = "execute"          # "execute" (Zen.Acquisition.Execute) or "continuous" (StartContinuous)
REPEATS = 3                   # "execute" mode: run the experiment this many times per level
ALLOW_LIGHT = False           # True = run scans (light is emitted!)
ZEISS_DIR = r"C:\laserpower-TUI\laserpower\zeiss"   # folder containing czexp.py
# -------------------------------------------------------------------------------------------

lines = []


def say(msg=""):
    lines.append(str(msg))
    try:
        print(msg)
    except Exception:
        pass


def stamp():
    return "%.3f" % time.time()


def load_czexp():
    cands = [os.environ.get("LASERPOWER_ZEISS_DIR"), ZEISS_DIR,
             os.path.join(os.path.expanduser("~"), "Documents", "Carl Zeiss", "ZEN", "Documents", "Macros")]
    for d in cands:
        if d and os.path.isfile(os.path.join(d, "czexp.py")):
            if d not in sys.path:
                sys.path.insert(0, d)
            import czexp
            return czexp
    raise ImportError("czexp.py not found; edit ZEISS_DIR at the top of this macro (tried %s)" % [c for c in cands if c])


def hw_sample(line):
    """A one-line snapshot of the laser-related hardware state."""
    hs = Zen.Devices.ReadHardwareSetting()  # noqa: F821
    out = []
    for cid, name in (("MTBLKM980Laser%d" % line, "IsEnabled"), ("MTBLKM980Laser%d" % line, "LaserStatus"),
                      ("MTBLKM980LaserLine%d" % line, "Intensity"), ("MTBLKM980Shutter%d" % line, "IsClosed"),
                      ("MTBLKM980MonitordiodeInternValue", "Position"),
                      ("MTBLKM980MonitordiodeExternValue", "Position")):
        try:
            out.append("%s.%s=%s" % (cid.replace("MTBLKM980", ""), name, hs.GetParameter(cid, name)))
        except Exception as e:
            out.append("%s.%s=<%s>" % (cid, name, str(e)[:25]))
    return "  ".join(out)


FP = (("MTBSideportChanger", "PositionName"), ("MTBReflectorChanger", "PositionName"),
      ("MTBRLTLSwitch", "PositionName"), ("MTBTLShutter", "IsClosed"), ("MTBRLShutter", "IsClosed"),
      ("MTBLSM880ShutterVis", "IsClosed"))


def fingerprint():
    """Light-path state that tells confocal from widefield/camera mode."""
    hs = Zen.Devices.ReadHardwareSetting()  # noqa: F821
    out = []
    for cid, name in FP:
        try:
            out.append("%s=%s" % (cid.replace("MTB", ""), hs.GetParameter(cid, name)))
        except Exception as e:
            out.append("%s=<%s>" % (cid, str(e)[:20]))
    return "  ".join(out)


def get_experiment(path):
    """Load the copy into ZEN; tries the likely spellings of the name. Returns (experiment, how)."""
    base = os.path.basename(path)
    for how, arg in (("full path", path), ("file name", base), ("name without extension", os.path.splitext(base)[0])):
        try:
            e = Zen.Acquisition.Experiments.GetByName(arg)  # noqa: F821
            if e is not None:
                return e, "GetByName(%s)" % how
        except Exception as ex:
            say("    GetByName(%s) failed: %s" % (how, str(ex)[:80]))
    raise RuntimeError("could not load %s into ZEN with GetByName" % path)


def scanning():
    return Zen.Acquisition.IsContinuousRunning or Zen.Acquisition.IsLiveRunning  # noqa: F821


def main():
    node = os.environ.get("COMPUTERNAME", "pc")
    say("ZEN blue route A test   %s   line %d nm   levels %s   ALLOW_LIGHT=%s" % (
        time.strftime("%Y-%m-%d %H:%M:%S"), LINE, LEVELS, ALLOW_LIGHT))
    czexp = load_czexp()
    if scanning():
        say("A scan is running - stop it first. Nothing was changed.")
        return
    orig = Zen.Acquisition.Experiments.ActiveExperiment  # noqa: F821
    src = orig.FileName
    say("active experiment: %s" % src)
    say("light path at start: %s" % fingerprint())
    tmp = os.path.join(os.path.dirname(src), "laserpower_tmp.czexp")
    exp = None
    try:
        E = czexp.Experiment.from_file(src)
        tr = E.find_track_for_line(LINE)
        E.activate_only(tr)
        say("using track %d %r (enabled lines %s); other tracks deactivated in the copy" % (tr.index, tr.name, tr.enabled_lines))
        for level in LEVELS:
            say("")
            say("== level %s %% ==" % level)
            t0 = time.time()
            old = E.set_intensity(tr, LINE, level)
            E.save(tmp)
            say("  [%s] wrote %s (Intensity %s -> %s) in %.3f s" % (stamp(), os.path.basename(tmp), old, level, time.time() - t0))
            t1 = time.time()
            if exp is None:
                exp, how = get_experiment(tmp)
                say("  [%s] loaded via %s in %.3f s" % (stamp(), how, time.time() - t1))
            else:
                try:
                    ok = exp.LoadCore(tmp)
                    say("  [%s] exp.LoadCore returned %r in %.3f s" % (stamp(), ok, time.time() - t1))
                except Exception as e:
                    say("  LoadCore failed (%s); using GetByName again" % str(e)[:80])
                    exp, how = get_experiment(tmp)
                    say("  [%s] reloaded via %s in %.3f s" % (stamp(), how, time.time() - t1))
            t2 = time.time()
            exp.SetActive()
            say("  [%s] SetActive took %.3f s; active experiment is now %s" % (
                stamp(), time.time() - t2, Zen.Acquisition.Experiments.ActiveExperiment.Name))  # noqa: F821
            say("  [%s] light path after SetActive: %s" % (stamp(), fingerprint()))
            if not ALLOW_LIGHT:
                say("  (dry run: no scan started)")
                continue
            say("  [%s] hardware before scan: %s" % (stamp(), hw_sample(LINE)))
            if RUN_MODE == "execute":
                for k in range(REPEATS):
                    say("  [%s] Execute #%d starting" % (stamp(), k + 1))
                    img = Zen.Acquisition.Execute(exp)  # noqa: F821  (blocks until the experiment finishes)
                    say("  [%s] Execute #%d finished; light path: %s" % (stamp(), k + 1, fingerprint()))
                    try:
                        img.Close()
                    except Exception as e:
                        say("    (could not close the image: %s - close it in ZEN)" % str(e)[:60])
                say("  [%s] hardware after execute: %s" % (stamp(), hw_sample(LINE)))
                continue
            say("  [%s] starting scan ..." % stamp())
            Zen.Acquisition.StartContinuous()  # noqa: F821
            say("  [%s] StartContinuous returned; running=%s" % (stamp(), scanning()))
            t_end = time.time() + DWELL_S
            while time.time() < t_end:
                time.sleep(1.0)
                say("  [%s] %s" % (stamp(), hw_sample(LINE)))
            Zen.Acquisition.StopContinuous(exp)  # noqa: F821
            tw = time.time()
            while scanning() and time.time() - tw < 15:
                time.sleep(0.2)
            say("  [%s] stopped (running=%s, stop took %.2f s)" % (stamp(), scanning(), time.time() - tw))
            say("  [%s] hardware after scan: %s" % (stamp(), hw_sample(LINE)))
            say("  [%s] light path after scan: %s" % (stamp(), fingerprint()))
    except Exception as e:
        say("")
        say("!! %s: %s" % (type(e).__name__, e))
    finally:
        try:
            if scanning():
                Zen.Acquisition.StopContinuous()  # noqa: F821
                say("stopped a scan left running")
        except Exception as e:
            say("could not stop scan: %s" % e)
        try:
            orig.SetActive()
            say("")
            say("light path at end: %s" % fingerprint())
            say("original experiment active again: %s" % Zen.Acquisition.Experiments.ActiveExperiment.Name)  # noqa: F821
        except Exception as e:
            say("could not re-activate the original experiment (%s): please select it by hand" % e)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
                say("deleted temporary copy")
        except Exception as e:
            say("could not delete %s (%s): delete it by hand" % (tmp, e))
        out = os.path.join(os.path.expanduser("~"), "Documents", "zen_blue_route_a_test_%s.txt" % node)
        try:
            f = open(out, "w")
            f.write("\n".join(lines) + "\n")
            f.close()
            say("Report written to %s" % out)
        except Exception as e:
            say("Could not write report (%s); copy the macro output." % e)


main()
