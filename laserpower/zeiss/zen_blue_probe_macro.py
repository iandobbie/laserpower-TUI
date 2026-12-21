# -*- coding: utf-8 -*-
"""ZEN blue macro: read-only survey of the scripting API available inside ZEN (version 2).

HOW TO RUN (ZEN blue, e.g. LSM 980 with ZEN 3.6, or LLS):
  1. FIRST load an LSM experiment you normally use (with the laser tracks, e.g. 405/488/561/640)
     and make it the active experiment (open it in the Acquisition tab). The survey of the
     experiment object is empty if no experiment is active.
  2. Run this file as a macro (macro editor, or copy it into the Macros folder and run it).
  3. Send back the text file it writes (Documents\\zen_blue_probe_<computer>.txt).

Version 2 goes deeper than version 1: it follows Zen.Devices.Core, the hardware settings objects
and the active experiment (these are where lasers/AOTF would be if the scripting API exposes
them), prints the .NET signature of laser/power-related methods, lists collection contents, and
lists the loaded .NET assemblies (to see whether the Zeiss MTB hardware API is reachable).

It is IronPython 2.7, so no Python 3 syntax. It only lists names and reads simple values. It does
not set anything, start a scan, or open a shutter or the laser.
"""
from __future__ import print_function

import os
import re
import sys
import time

MAXLINES = 4000
INTERESTING = re.compile(
    r"laser|power|intens|aotf|track|channel|lamp|led|colibri|shutter|attenu|"
    r"wavelen|excit|scan|experiment|acqui|devices|version|bleach|live|continuous|"
    r"setting|hardware|line|source|mtb|core|component|device",
    re.I,
)
SIG = re.compile(r"laser|power|intens|aotf|attenu|shutter|line|set|apply|read|get", re.I)

lines = []


def say(msg=""):
    if len(lines) < MAXLINES:
        lines.append(str(msg))
    elif len(lines) == MAXLINES:
        lines.append("... output truncated at %d lines ..." % MAXLINES)
    try:
        print(msg)
    except Exception:
        pass


def names_of(obj):
    try:
        return sorted(n for n in dir(obj) if not n.startswith("_"))
    except Exception as e:
        return ["<dir failed: %s>" % e]


def first_doc_line(v):
    try:
        d = v.__doc__
        if d:
            return str(d).strip().splitlines()[0][:160]
    except Exception:
        pass
    return ""


def is_scalar(v):
    return isinstance(v, (int, long, float, bool, basestring))  # noqa: F821 - IronPython 2.7


def walk(obj, path, depth, maxdepth, seen, force):
    ind = "  " * depth
    # collections: show the first few items and descend into the first one
    try:
        if not is_scalar(obj) and hasattr(obj, "__iter__") and depth > 0:
            items = []
            for i, it in enumerate(obj):
                if i >= 12:
                    items.append("...")
                    break
                items.append(it if is_scalar(it) else "<%s>" % type(it).__name__)
            say("%scontents: %s" % (ind, items))
            if depth + 1 < maxdepth:
                for it in obj:
                    if not is_scalar(it):
                        say("%sfirst item (%s):" % (ind, type(it).__name__))
                        walk(it, path + "[0]", depth + 1, maxdepth, seen, force)
                    break
    except Exception as e:
        say("%s<cannot iterate: %s>" % (ind, str(e)[:60]))
    for n in names_of(obj):
        key = path + "." + n
        interesting = bool(INTERESTING.search(n))
        try:
            v = getattr(obj, n)
        except Exception as e:
            if interesting:
                say("%s%s  = <error reading: %s>" % (ind, n, str(e)[:60]))
            continue
        if callable(v):
            if interesting or (force and SIG.search(n)):
                say("%s%s()   %s" % (ind, n, first_doc_line(v)))
            continue
        if is_scalar(v):
            if interesting or depth == 0 or force:
                say("%s%s = %r" % (ind, n, v))
            continue
        if not (interesting or force or depth == 0):
            continue
        say("%s%s  -> %s" % (ind, n, type(v).__name__))
        if depth + 1 < maxdepth and key not in seen:
            seen.add(key)
            walk(v, key, depth + 1, maxdepth, seen, force)


def header(title):
    say("")
    say("---- %s ----" % title)


def survey(label, getter, maxdepth, force):
    header(label)
    try:
        obj = getter()
        if obj is None:
            say("(None - nothing there)")
            return
        say("type: %s" % type(obj).__name__)
        walk(obj, label, 0, maxdepth, set(), force)
    except Exception as e:
        say("not available: %s" % str(e)[:100])


def assemblies():
    header("Loaded .NET assemblies mentioning Zeiss/MTB/Laser")
    try:
        import clr  # noqa: F401
        from System import AppDomain

        for a in AppDomain.CurrentDomain.GetAssemblies():
            nm = a.GetName()
            s = "%s %s" % (nm.Name, nm.Version)
            if re.search(r"zeiss|mtb|laser|zen|lsm|hardware|microscop", s, re.I):
                say("  " + s)
    except Exception as e:
        say("  could not list assemblies: %s" % str(e)[:100])


def main():
    say("ZEN blue API survey v2   %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    say("python: %s" % sys.version.replace("\n", " "))
    try:
        Z = Zen  # noqa: F821 - predefined by the ZEN macro environment
    except NameError:
        say("The name 'Zen' is not defined: this must be run inside ZEN.")
        return
    header("Zen top level")
    say(", ".join(names_of(Z)))

    survey("Zen.Acquisition", lambda: Z.Acquisition, 2, False)
    survey("Zen.Acquisition.Experiments", lambda: Z.Acquisition.Experiments, 3, True)
    survey("Zen.Acquisition.Options", lambda: Z.Acquisition.Options, 2, True)
    survey("ActiveExperiment", lambda: Z.Acquisition.Experiments.ActiveExperiment, 4, True)
    survey("Zen.Devices.Core", lambda: Z.Devices.Core, 4, True)
    survey("Zen.Devices.HardwareSettings", lambda: Z.Devices.HardwareSettings, 3, True)
    survey("Zen.Application.HardwareSettings", lambda: Z.Application.HardwareSettings, 3, True)
    survey("Zen.Devices.Lamp", lambda: Z.Devices.Lamp, 2, True)
    header("Signatures of Zen.Devices Read/ApplyHardwareSetting")
    for n in ("ReadHardwareSetting", "ApplyHardwareSetting", "GetLampByName"):
        try:
            say("%s: %s" % (n, first_doc_line(getattr(Z.Devices, n))))
        except Exception as e:
            say("%s: %s" % (n, e))
    for n in ("Run", "Execute", "StartContinuous", "StartLive"):
        try:
            say("Acquisition.%s: %s" % (n, first_doc_line(getattr(Z.Acquisition, n))))
        except Exception as e:
            say("Acquisition.%s: %s" % (n, e))
    assemblies()

    node = os.environ.get("COMPUTERNAME", "pc")
    out = os.path.join(os.path.expanduser("~"), "Documents", "zen_blue_probe_%s.txt" % node)
    try:
        f = open(out, "w")
        f.write("\n".join(lines) + "\n")
        f.close()
        say("")
        say("Report written to %s" % out)
    except Exception as e:
        say("Could not write report file (%s); copy the macro output instead." % e)


main()
