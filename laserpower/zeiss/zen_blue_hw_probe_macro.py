# -*- coding: utf-8 -*-
"""ZEN blue macro: list every hardware component and parameter ZEN can read (read-only).

Why: the ZEN blue scripting API has no 'laser power' object, but Zen.Devices.ReadHardwareSetting()
returns a hardware setting whose components/parameters (GetAllComponentIds, GetAllParameterNames,
GetParameter) mirror the microscope's hardware tree, which on a confocal should include the laser
lines, AOTF and scanner. SetParameter + Zen.Devices.ApplyHardwareSetting could then change them.
This macro only READS: it does not set, apply, scan or open any shutter.

HOW TO RUN: just run it as a macro on the LSM (ZEN idle, no acquisition running; ideally with a
confocal experiment loaded so its tracks exist). IronPython 2.7: no Python 3 syntax.
Output: Documents\\zen_blue_hw_probe_<computer>.txt  (send it back; may be a few thousand lines).
"""
from __future__ import print_function

import os
import re
import sys
import time

KEY = re.compile(r"laser|aotf|power|intens|lamp|led|shutter|scan|track|attenu|line|"
                 r"excit|wavelen|colibri|pinhole|zoom|pixel|dwell|speed|blank", re.I)
lines = []


def say(msg=""):
    lines.append(str(msg))
    try:
        print(msg)
    except Exception:
        pass


def names_of(obj):
    try:
        return sorted(n for n in dir(obj) if not n.startswith("_"))
    except Exception as e:
        return ["<dir failed: %s>" % e]


def dump_setting(label, hs, max_components=400):
    say("")
    say("==== %s ====" % label)
    try:
        cids = list(hs.GetAllComponentIds())
    except Exception as e:
        say("GetAllComponentIds failed: %s" % e)
        return
    say("%d components" % len(cids))
    # components whose id or any parameter looks relevant first
    rows = []
    for cid in cids[:max_components]:
        try:
            pnames = list(hs.GetAllParameterNames(cid))
        except Exception as e:
            rows.append((False, cid, [], "<names failed: %s>" % str(e)[:60]))
            continue
        rel = bool(KEY.search(str(cid))) or any(KEY.search(str(p)) for p in pnames)
        rows.append((rel, cid, pnames, ""))
    for want in (True, False):
        say("")
        say("-- %s components --" % ("laser/lamp/scan-related" if want else "other"))
        for rel, cid, pnames, err in rows:
            if rel != want:
                continue
            say("[%s] %s" % (cid, err))
            for p in pnames:
                try:
                    v = hs.GetParameter(cid, p)
                    if v is not None and not isinstance(v, (int, long, float, bool, basestring)):  # noqa: F821
                        v = "<%s> %s" % (type(v).__name__, v)
                except Exception as e:
                    v = "<error: %s>" % str(e)[:50]
                say("    %s = %r" % (p, v))


def main():
    say("ZEN blue hardware survey   %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    say("python: %s" % sys.version.replace("\n", " "))
    try:
        Z = Zen  # noqa: F821 - predefined by ZEN
    except NameError:
        say("Run this inside ZEN.")
        return

    say("")
    say("---- Zen.Devices.Core.Devices (component ids) ----")
    try:
        for d in Z.Devices.Core.Devices:
            say("  %s / %s / %s" % (getattr(d, "Primary", "?"), getattr(d, "Secondary", ""), d))
    except Exception as e:
        say("  not available: %s" % e)

    try:
        hs = Z.Devices.ReadHardwareSetting()
        say("")
        say("ReadHardwareSetting() -> %s" % type(hs).__name__)
        dump_setting("Current hardware state (Zen.Devices.ReadHardwareSetting)", hs)
    except Exception as e:
        say("ReadHardwareSetting failed: %s" % e)

    try:
        exp = Z.Acquisition.Experiments.ActiveExperiment
        say("")
        say("Active experiment: %s" % exp.Name)
        core = exp.Core
        say("exp.Core members mentioning block/track/channel/laser/setting:")
        for n in names_of(core):
            if re.search(r"block|track|channel|laser|setting|scan|pool", n, re.I):
                say("    " + n)
        try:
            pool = core.HardwareSettingsPool
            say("HardwareSettingsPool: %s" % [getattr(i, "Name", type(i).__name__) for i in pool])
        except Exception as e:
            say("HardwareSettingsPool: %s" % e)
        try:
            dump_setting("Experiment detector settings, block 0",
                         Z.Acquisition.Experiments.GetDetectorSettings(exp, 0))
        except Exception as e:
            say("GetDetectorSettings(exp, 0) failed: %s" % e)
    except Exception as e:
        say("No active experiment: %s" % e)

    out = os.path.join(os.path.expanduser("~"), "Documents",
                       "zen_blue_hw_probe_%s.txt" % os.environ.get("COMPUTERNAME", "pc"))
    try:
        f = open(out, "w")
        f.write("\n".join(lines) + "\n")
        f.close()
        say("")
        say("Report written to %s" % out)
    except Exception as e:
        say("Could not write report (%s); copy the macro output instead." % e)


main()
