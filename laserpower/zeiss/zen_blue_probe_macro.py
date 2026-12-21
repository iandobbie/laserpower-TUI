# -*- coding: utf-8 -*-
"""ZEN blue macro: read-only survey of the scripting API available inside ZEN.

HOW TO RUN (ZEN blue, e.g. LSM 980 with ZEN 3.6, or LLS):
  1. In ZEN open  Macro > Macro Editor (or the Macro tab) and create a new macro.
  2. Paste this whole file into it and press Run.
  3. Send back the text file it writes (shown in the macro output as "Report written to ...").
     It is written to your Documents folder as zen_blue_probe_<computer>.txt.

It is IronPython 2.7 (that is what ZEN blue macros run), so it avoids Python 3 syntax.
It only lists names and reads simple values. It does not change any setting, start a scan or
open a shutter. Have an experiment (with the laser tracks you normally use) loaded and selected
first, so the experiment members can be listed too.
"""
from __future__ import print_function

import os
import re
import sys
import time

MAXDEPTH = 3
INTERESTING = re.compile(
    r"laser|power|intens|aotf|track|channel|lamp|led|colibri|shutter|attenu|"
    r"wavelen|excit|scan|experiment|acqui|devices|version|bleach|live|continuous",
    re.I,
)

lines = []


def say(msg=""):
    try:
        print(msg)
    except Exception:
        pass
    lines.append(str(msg))


def names_of(obj):
    try:
        return sorted(n for n in dir(obj) if not n.startswith("_"))
    except Exception as e:
        return ["<dir failed: %s>" % e]


def walk(obj, path, depth, seen):
    for n in names_of(obj):
        key = path + "." + n
        try:
            v = getattr(obj, n)
        except Exception as e:
            if INTERESTING.search(n):
                say("%s%s  = <error reading: %s>" % ("  " * depth, n, str(e)[:60]))
            continue
        is_callable = callable(v)
        scalar = isinstance(v, (int, float, bool, basestring))  # noqa: F821 - IronPython 2.7
        if is_callable:
            if INTERESTING.search(n):
                say("%s%s()" % ("  " * depth, n))
            continue
        if scalar:
            if INTERESTING.search(n) or depth == 0:
                say("%s%s = %r" % ("  " * depth, n, v))
            continue
        # a sub-object (or collection)
        say("%s%s  -> %s" % ("  " * depth, n, type(v).__name__))
        if depth + 1 < MAXDEPTH and key not in seen and (INTERESTING.search(n) or depth == 0):
            seen.add(key)
            walk(v, key, depth + 1, seen)


def main():
    say("ZEN blue API survey   %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    say("python: %s" % sys.version.replace("\n", " "))
    try:
        Zen_obj = Zen  # noqa: F821 - predefined by the ZEN macro environment
    except NameError:
        say("The name 'Zen' is not defined: this must be run inside ZEN's macro editor.")
        return
    say("")
    say("---- Zen (top level) ----")
    walk(Zen_obj, "Zen", 0, set())
    say("")
    say("---- Active experiment (read-only) ----")
    try:
        exp = Zen_obj.Acquisition.Experiments.ActiveExperiment
        say("ActiveExperiment type: %s" % type(exp).__name__)
        walk(exp, "ActiveExperiment", 0, set())
    except Exception as e:
        say("No active experiment accessible: %s" % e)
    say("")
    say("---- Hints for lasers / lamps ----")
    for path in ("Zen.Devices", "Zen.Acquisition", "Zen.Application", "Zen.Hardware"):
        try:
            obj = eval(path, {"Zen": Zen_obj})
            say("%s: %s" % (path, ", ".join(names_of(obj))))
        except Exception as e:
            say("%s: not available (%s)" % (path, str(e)[:60]))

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
