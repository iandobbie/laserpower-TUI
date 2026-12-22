# -*- coding: utf-8 -*-
"""ZEN blue macro: where do the track / laser-power settings live inside an experiment? (read-only)

Background: the hardware parameter 'Intensity' of MTBLKM980LaserLine<nm> accepts writes in the
setting object but never changes on the hardware, with the laser on and a scan running, so the
per-track laser power must be set elsewhere. The active experiment's Core object has
ExperimentBlocks and HardwareSettingsPool; this macro follows those, listing only members that look
related to tracks / channels / lasers / intensity, with their current values and .NET signatures.

It also COPIES the active experiment's .czexp file (the XML that holds the track settings) to your
Documents folder with a new name, so it can be inspected. It reads and copies files only: it does
not change the experiment, start a scan, or touch any laser/shutter.

HOW TO RUN: open your confocal experiment (e.g. the 4-track 405/488/561/639 one) in the
Acquisition tab so it is the active experiment, then run this macro.
Output: Documents\\zen_blue_experiment_probe_<computer>.txt  and a copy of the .czexp.
IronPython 2.7: no Python 3 syntax.
"""
from __future__ import print_function

import os
import re
import shutil
import sys
import time

MAXLINES = 5000
MAXDEPTH = 6
WANT = re.compile(r"track|channel|laser|intens|power|aotf|light|source|line|setting|acquisition|"
                  r"block|illum|excit|wavelen|scan|pool|name|detector|gain|active|enabled|"
                  r"parameter|item|count", re.I)
SKIP = re.compile(r"^(GetHashCode|GetType|GetLifetimeService|InitializeLifetimeService|CreateObjRef|"
                  r"Equals|ToString|MemberwiseClone|ReferenceEquals|.*Event.*|.*Changed|.*Changing|"
                  r"Dispatcher|CreatingDispatcher|Weak.*|.*Lock.*|Dispose.*|.*Frozen.*|Freeze.*|"
                  r"SyncRoot|Comparer|Keys|Values|Metadata|.*Metadata)$", re.I)
lines = []
seen_ids = set()


def say(msg=""):
    if len(lines) < MAXLINES:
        lines.append(str(msg))
    elif len(lines) == MAXLINES:
        lines.append("... truncated at %d lines ..." % MAXLINES)
    try:
        print(msg)
    except Exception:
        pass


def scalar(v):
    return isinstance(v, (int, long, float, bool, basestring))  # noqa: F821 - IronPython 2.7


def names_of(o):
    try:
        return sorted(n for n in dir(o) if not n.startswith("_"))
    except Exception:
        return []


def sig(v):
    try:
        d = v.__doc__
        if d:
            return str(d).strip().splitlines()[0][:150]
    except Exception:
        pass
    return ""


def walk(o, path, depth):
    ind = "  " * depth
    try:
        oid = id(o)
        if oid in seen_ids:
            say("%s(already shown)" % ind)
            return
        seen_ids.add(oid)
    except Exception:
        pass
    # collections: describe, and descend into the first few items
    try:
        if not scalar(o) and hasattr(o, "__iter__"):
            items = list(o)
            say("%s[collection of %d: %s]" % (ind, len(items), ", ".join(
                (str(getattr(i, "Name", None) or type(i).__name__)) for i in items[:12])))
            if depth + 1 < MAXDEPTH:
                for k, it in enumerate(items[:6]):
                    if not scalar(it):
                        say("%sitem %d (%s):" % (ind, k, type(it).__name__))
                        walk(it, "%s[%d]" % (path, k), depth + 1)
            return
    except Exception as e:
        say("%s<cannot iterate: %s>" % (ind, str(e)[:60]))
    for n in names_of(o):
        if SKIP.match(n) or not WANT.search(n):
            continue
        try:
            v = getattr(o, n)
        except Exception as e:
            say("%s%s = <error: %s>" % (ind, n, str(e)[:50]))
            continue
        if callable(v):
            if re.search(r"track|channel|laser|intens|power|setting|get|set", n, re.I):
                say("%s%s()   %s" % (ind, n, sig(v)))
        elif scalar(v):
            say("%s%s = %r" % (ind, n, v))
        elif v is None:
            say("%s%s = None" % (ind, n))
        else:
            say("%s%s -> %s" % (ind, n, type(v).__name__))
            if depth + 1 < MAXDEPTH:
                walk(v, path + "." + n, depth + 1)


def main():
    say("ZEN blue experiment survey   %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    try:
        exp = Zen.Acquisition.Experiments.ActiveExperiment  # noqa: F821
    except Exception as e:
        say("No Zen object / active experiment: %s" % e)
        return
    say("active experiment: %s" % exp.Name)
    src = exp.FileName
    say("file: %s" % src)
    core = exp.Core

    say("")
    say("---- HardwareSettingsPool (all names) ----")
    try:
        for i, it in enumerate(core.HardwareSettingsPool):
            say("  %d: %s  (%s)" % (i, getattr(it, "Name", "?"), type(it).__name__))
    except Exception as e:
        say("  failed: %s" % e)

    say("")
    say("---- Core.ExperimentBlocks ----")
    try:
        walk(core.ExperimentBlocks, "Core.ExperimentBlocks", 0)
    except Exception as e:
        say("  failed: %s" % e)

    say("")
    say("---- Core.CurrentExperimentBlock ----")
    try:
        walk(core.CurrentExperimentBlock, "Core.CurrentExperimentBlock", 0)
    except Exception as e:
        say("  failed: %s" % e)

    docs = os.path.join(os.path.expanduser("~"), "Documents")
    node = os.environ.get("COMPUTERNAME", "pc")
    try:
        dst = os.path.join(docs, "laserpower_probe_copy_%s.czexp" % node)
        shutil.copyfile(src, dst)
        say("")
        say("Copied the experiment file to %s" % dst)
    except Exception as e:
        say("Could not copy the experiment file (%s). Please copy it by hand from the path above." % e)

    out = os.path.join(docs, "zen_blue_experiment_probe_%s.txt" % node)
    try:
        f = open(out, "w")
        f.write("\n".join(lines) + "\n")
        f.close()
        say("Report written to %s" % out)
    except Exception as e:
        say("Could not write report (%s); copy the macro output." % e)


main()
