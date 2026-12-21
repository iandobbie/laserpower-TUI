"""Read-only survey of what can be used to control a Zeiss microscope from Python.

    python probe.py [--report FILE] [--no-com] [--depth N] [--port N]

Standalone: it uses only the standard library (plus pywin32 if you want the ZEN black COM
survey) and works on Python 3.6+, so the single file can be copied to old systems (e.g. Windows 7
with Python 3.8) without installing laserpower. It also runs as ``python -m laserpower.zeiss.probe``.

It NEVER changes anything on the microscope: it only lists processes, installed software, COM
registrations and interface member names, and reads simple property values. Start ZEN first (and
leave it idle) so the running program can be inspected. Send back the report file it writes
(default ``zeiss_probe_<computer>.txt``).

Sections:
  1. computer, Windows and Python
  2. running ZEN processes and installed Zeiss software (so we know the ZEN generation)
  3. ZEN blue: is the ZEN API port listening (needs ZEN >= 3.11), is the ``zen_api`` package present
  4. ZEN black (and anything else with COM): registered Zeiss/LSM COM classes; if ZEN is running
     and pywin32 is installed, attach to it and list the members that look laser/track related
For ZEN blue older than 3.11, also run ``zen_blue_probe_macro.py`` inside ZEN (see its docstring).
"""

import argparse
import os
import platform
import re
import socket
import subprocess
import sys
import time

IS_WINDOWS = sys.platform.startswith("win")
INTERESTING = re.compile(
    r"laser|power|intens|aotf|track|channel|lamp|led|colibri|shutter|attenu|line|"
    r"wavelen|excit|scan|record|hardware|application|version",
    re.I,
)
ZEN_API_DEFAULT_PORT = 50051  # port used by the ZEN API examples (check ZEN's API settings)

_out = []


def say(msg=""):
    print(msg)
    _out.append(str(msg))


def section(title):
    say("")
    say("=" * 72)
    say(title)
    say("=" * 72)


def guard(label, fn, *a, **k):
    """Run fn, print any exception instead of stopping, so later sections still run."""
    try:
        return fn(*a, **k)
    except Exception as e:  # noqa: BLE001 - a probe must survive anything
        say("  !! %s failed: %s: %s" % (label, type(e).__name__, e))
        return None


# ---------------------------------------------------------------- 1. system


def system_info():
    section("1. System")
    say("time        : %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    say("computer    : %s" % platform.node())
    say("OS          : %s" % platform.platform())
    say("python      : %s  (%s)" % (sys.version.split()[0], platform.architecture()[0]))
    say("executable  : %s" % sys.executable)
    if not IS_WINDOWS:
        say("NOTE: not Windows - the ZEN/COM checks below will find nothing. Run this on the microscope PC.")


# ---------------------------------------------------------------- 2. processes / installs


def _run(cmd):
    return subprocess.check_output(cmd, stderr=subprocess.STDOUT, universal_newlines=True, shell=False)


def zen_processes():
    section("2a. Running ZEN-related processes")
    if not IS_WINDOWS:
        say("  (skipped: not Windows)")
        return
    out = guard("tasklist", _run, ["tasklist", "/fo", "csv", "/nh"])
    if out is None:
        return
    pat = re.compile(r"zen|zeiss|lsm|axio|colibri|lattice|lls", re.I)
    found = False
    for line in out.splitlines():
        name = line.split('","')[0].strip('"')
        if pat.search(name):
            say("  " + name)
            found = True
    if not found:
        say("  none found - start ZEN (and leave it idle) before probing.")


def installed_software():
    section("2b. Installed Zeiss / ZEN software (Windows registry)")
    if not IS_WINDOWS:
        say("  (skipped: not Windows)")
        return
    import winreg

    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    pat = re.compile(r"zen|zeiss|lsm|axio|colibri", re.I)
    seen = set()
    for hive, path in roots:
        try:
            key = winreg.OpenKey(hive, path)
        except OSError:
            continue
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(key, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(key, sub) as sk:
                    name = winreg.QueryValueEx(sk, "DisplayName")[0]
                    try:
                        ver = winreg.QueryValueEx(sk, "DisplayVersion")[0]
                    except OSError:
                        ver = "?"
            except OSError:
                continue
            if pat.search(name) and (name, ver) not in seen:
                seen.add((name, ver))
                say("  %s   [%s]" % (name, ver))
    if not seen:
        say("  nothing matching zen/zeiss/lsm found.")
    for d in (r"C:\Program Files\Carl Zeiss", r"C:\Program Files (x86)\Carl Zeiss", r"C:\Program Files\Zeiss"):
        if os.path.isdir(d):
            say("  folder %s: %s" % (d, ", ".join(sorted(os.listdir(d))[:20])))


# ---------------------------------------------------------------- 3. ZEN blue API


def zen_blue_api(port):
    section("3. ZEN blue / core: ZEN API (gRPC, needs ZEN >= 3.11)")
    for host in ("127.0.0.1",):
        s = socket.socket()
        s.settimeout(1.0)
        try:
            s.connect((host, port))
            say("  %s:%d is LISTENING - ZEN API (or something else) is available here." % (host, port))
        except OSError as e:
            say("  %s:%d not reachable (%s)." % (host, port, e))
            say("  Normal for ZEN < 3.11 (e.g. 3.6), or if API mode is off. In ZEN 3.11+ switch on")
            say("  'ZEN API' in the ZEN options and check the port it reports (use --port).")
        finally:
            s.close()
    try:
        import zen_api  # noqa: F401

        say("  python package zen_api: installed (%s)" % getattr(zen_api, "__version__", "version unknown"))
    except ImportError:
        say("  python package zen_api: not installed (only needed for ZEN >= 3.11).")


# ---------------------------------------------------------------- 4. COM


def com_registrations():
    """Registered COM classes whose ProgID looks Zeiss/LSM related."""
    import winreg

    pat = re.compile(r"^(lsm|zeiss|zen|carlzeiss|axio|cz)", re.I)
    found = []
    i = 0
    while True:
        try:
            name = winreg.EnumKey(winreg.HKEY_CLASSES_ROOT, i)
        except OSError:
            break
        i += 1
        if pat.match(name) and not name.startswith(".") and "." in name:
            found.append(name)
    return sorted(found)


def _members(obj):
    """(name, kind, is_getter_noargs) for a COM object, from its type library (no calls made)."""
    import pythoncom

    ti = obj._oleobj_.GetTypeInfo()
    attr = ti.GetTypeAttr()
    res = []
    for i in range(attr.cFuncs):
        fd = ti.GetFuncDesc(i)
        memid, invkind, nargs = fd[0], fd[4], fd[6]
        try:
            name = ti.GetNames(memid)[0]
        except Exception:  # noqa: BLE001
            continue
        if invkind == pythoncom.INVOKE_PROPERTYGET:
            kind = "prop"
        elif invkind in (pythoncom.INVOKE_PROPERTYPUT, pythoncom.INVOKE_PROPERTYPUTREF):
            kind = "put"
        else:
            kind = "method"
        res.append((name, kind, nargs == 0))
    return res


def _walk(obj, path, depth, maxdepth, seen, lines):
    try:
        members = _members(obj)
    except Exception as e:  # noqa: BLE001
        lines.append("%s<no type info: %s>" % ("  " * depth, e))
        return
    names = {}
    for name, kind, noargs in members:
        names.setdefault(name, set()).add(kind)
    for name in sorted(names):
        kinds = "/".join(sorted(names[name]))
        interesting = bool(INTERESTING.search(name))
        value = ""
        child = None
        if "prop" in names[name] and any(n == name and k == "prop" and a for n, k, a in members):
            try:
                v = getattr(obj, name)
            except Exception as e:  # noqa: BLE001
                v = None
                value = "  = <error: %s>" % str(e)[:60]
            else:
                if hasattr(v, "_oleobj_"):
                    child = v
                    value = "  -> object"
                elif v is not None:
                    value = "  = %r" % (v if not isinstance(v, str) else v[:60])
        if interesting or child is not None and depth < 1:
            lines.append("%s%s [%s]%s" % ("  " * depth, name, kinds, value))
        elif depth == 0:
            lines.append("%s%s [%s]%s" % ("  " * depth, name, kinds, value))
        if child is not None and depth + 1 < maxdepth and (interesting or depth == 0):
            key = path + "." + name
            if key not in seen:
                seen.add(key)
                _walk(child, key, depth + 1, maxdepth, seen, lines)


def zen_black_com(depth, do_com):
    section("4. COM automation (ZEN black, e.g. LSM 700) - read only")
    if not IS_WINDOWS:
        say("  (skipped: not Windows)")
        return
    classes = guard("registry", com_registrations)
    if classes is not None:
        if classes:
            say("  Registered Zeiss/LSM-like COM ProgIDs:")
            for c in classes[:80]:
                say("    " + c)
        else:
            say("  No Zeiss/LSM-like COM ProgIDs registered.")
    if not do_com:
        say("  (--no-com: not attaching to a running program)")
        return
    try:
        import pythoncom  # noqa: F401
        import win32com.client as wc
    except ImportError:
        say("")
        say("  pywin32 not installed, so cannot attach to ZEN. Install it with:")
        say("      python -m pip install pywin32")
        say("  then run this probe again with ZEN black running.")
        return
    # Only attach to an already-running instance: never launch a new ZEN.
    candidates = ["Lsm5Vba.Application", "Lsm5.Application", "Zeiss.Zen.Application"]
    candidates += [c for c in (classes or []) if c not in candidates and "application" in c.lower()]
    attached = None
    for progid in candidates:
        try:
            obj = wc.GetActiveObject(progid)
        except Exception as e:  # noqa: BLE001
            say("  GetActiveObject(%s): no running instance (%s)" % (progid, str(e)[:70]))
            continue
        say("  GetActiveObject(%s): ATTACHED" % progid)
        attached = (progid, obj)
        break
    if attached is None:
        say("  Could not attach to a running ZEN via COM. Is ZEN black running? If it is, send this")
        say("  report anyway: the registered ProgIDs above tell me what to try.")
        return
    progid, obj = attached
    lines = []
    _walk(obj, progid, 0, depth, set(), lines)
    say("  Members of %s (laser/track/power/hardware-related, depth %d):" % (progid, depth))
    for ln in lines:
        say("    " + ln)
    say("")
    say("  Attempting a few well-known ZEN black entry points (read-only):")
    for expr in (
        "ExternalCpObject.pHardwareObjects",
        "Lsm5.Hardware",
        "Hardware",
        "Lsm5.DsRecording",
        "DsRecording",
    ):
        cur = obj
        try:
            for part in expr.split("."):
                cur = getattr(cur, part)
            say("    %-40s OK  (%s)" % (expr, type(cur).__name__))
            sub = []
            _walk(cur, expr, 0, 2, set(), sub)
            for ln in sub[:60]:
                say("        " + ln)
        except Exception as e:  # noqa: BLE001
            say("    %-40s not available (%s)" % (expr, str(e)[:50]))


# ---------------------------------------------------------------- main


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only survey of Zeiss control options.")
    ap.add_argument("--report", help="file to write the report to (default zeiss_probe_<computer>.txt)")
    ap.add_argument("--no-com", action="store_true", help="skip attaching to a running ZEN via COM")
    ap.add_argument("--depth", type=int, default=3, help="how deep to follow COM sub-objects (default 3)")
    ap.add_argument("--port", type=int, default=ZEN_API_DEFAULT_PORT, help="ZEN API port to check")
    args = ap.parse_args(argv)

    del _out[:]
    system_info()
    for step in (zen_processes, installed_software):
        guard(step.__name__, step)
    guard("zen_blue_api", zen_blue_api, args.port)
    guard("zen_black_com", zen_black_com, args.depth, not args.no_com)

    path = args.report or "zeiss_probe_%s.txt" % re.sub(r"[^\w.-]", "_", platform.node() or "pc")
    with open(path, "w") as f:
        f.write("\n".join(_out) + "\n")
    say("")
    say("Report written to %s - please send it back." % os.path.abspath(path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
