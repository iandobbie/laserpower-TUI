"""Step-by-step Thorlabs connection diagnostic.

    python -m laserpower.probe [--dll PATH_TO_TLPMX_64.dll] [--resource NAME]

Walks down the stack one layer at a time (DLL -> device discovery -> open -> SCPI commands) and
prints what each step returned, continuing past failures, so you can see exactly which layer is
the problem. Paste the whole output when asking for help.
"""

from __future__ import annotations

import argparse
import ctypes as c
import os
import time

from .thorlabs import DEFAULT_DLL_PATH


def _visa_lib(dll_dir: str | None):
    import glob
    cands = ["visa64.dll", "visa32.dll", "libvisa.so", "libvisa.dylib"]
    if dll_dir:
        cands += sorted(glob.glob(os.path.join(dll_dir, "*visa*.dll")))
        cands += sorted(glob.glob(os.path.join(dll_dir, "..", "*", "*visa*.dll")))
    tried = []
    for name in cands:
        try:
            lib = getattr(c, "WinDLL", c.CDLL)(name)
            lib.viOpenDefaultRM  # must be a VISA implementation
            print(f"    using {name}")
            return lib
        except (OSError, AttributeError) as e:
            tried.append(name)
    print(f"    no usable VISA library among: {tried}")
    return None


def raw_visa(dll_dir: str | None = None) -> None:
    """Ask VISA itself (not the Thorlabs DLL) what USB instruments it sees and try to open each."""
    print("[7] raw VISA enumeration (bypasses the Thorlabs DLL)")
    if dll_dir and os.path.isdir(dll_dir):
        files = sorted(f for f in os.listdir(dll_dir) if f.lower().endswith((".dll", ".exe")))
        print(f"    files in {dll_dir}: {files}")
    v = _visa_lib(dll_dir)
    if v is None:
        return
    u32, i32 = c.c_uint32, c.c_int32
    rm = u32(0)
    st = v.viOpenDefaultRM(c.byref(rm))
    print(f"    viOpenDefaultRM status=0x{st & 0xFFFFFFFF:08X}")
    if st < 0:
        return
    fl, cnt, desc = u32(0), u32(0), c.create_string_buffer(256)
    st = v.viFindRsrc(rm, b"USB?*INSTR", c.byref(fl), c.byref(cnt), desc)
    print(f"    viFindRsrc('USB?*INSTR') status=0x{st & 0xFFFFFFFF:08X} count={cnt.value}")
    names = []
    if st >= 0:
        names.append(desc.value.decode())
        for _ in range(cnt.value - 1):
            v.viFindNext(fl, desc)
            names.append(desc.value.decode())
    for n in names:
        print(f"    found: {n}")
    for n in names:
        vi = u32(0)
        st = v.viOpen(rm, n.encode(), 0, 3000, c.byref(vi))
        print(f"    viOpen({n}) status=0x{st & 0xFFFFFFFF:08X}")
        if st < 0:
            continue
        for cmd in (b"*IDN?", b"SYST:SENS:IDN?"):
            ret = u32(0)
            v.viWrite(vi, cmd, len(cmd), c.byref(ret))
            buf = c.create_string_buffer(512)
            st = v.viRead(vi, buf, 512, c.byref(ret))
            print(f"      {cmd.decode():<16} -> {buf.raw[:ret.value].decode(errors='replace').strip()!r}"
                  f" (status 0x{st & 0xFFFFFFFF:08X})")
        v.viClose(vi)
    v.viClose(rm)
    if names:
        print("    -> If a name above opened and answered *IDN?, pass exactly that name as "
              "--resource.")


def legacy_driver(tlpmx_path: str) -> None:
    """Older Thorlabs driver (TLPM_64.dll) in the same folder, which supports PM100A/D/USB."""
    legacy = os.path.join(os.path.dirname(tlpmx_path), "TLPM_64.dll")
    print(f"[8] legacy driver {legacy}")
    if not os.path.exists(legacy):
        print("    not present")
        return
    try:
        lib = c.cdll.LoadLibrary(legacy)
        u32 = c.c_uint32
        cnt = u32(0)
        st = lib.TLPM_findRsrc(0, c.byref(cnt))
        print(f"    TLPM_findRsrc status={st} count={cnt.value}")
        for i in range(cnt.value):
            b = c.create_string_buffer(256)
            lib.TLPM_getRsrcName(0, i, b)
            h = u32(0)
            st = lib.TLPM_init(b.value, 1, 0, c.byref(h))
            print(f"    [{i}] {b.value.decode()} init status={st}")
            if st >= 0:
                lib.TLPM_close(h)
    except Exception as e:  # diagnostics only
        print(f"    failed: {e}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--dll")
    ap.add_argument("--resource", help="open this VISA resource instead of the first one found")
    a = ap.parse_args()

    path = a.dll or os.environ.get("TLPMX_DLL") or DEFAULT_DLL_PATH
    print(f"[1] load driver: {path}")
    try:
        lib = c.cdll.LoadLibrary(path)
    except (OSError, AttributeError) as e:
        print(f"    FAILED: {e}\n    -> wrong path, 32/64-bit Python mismatch with the DLL, or not Windows.")
        return
    print(f"    ok (Python is {c.sizeof(c.c_void_p) * 8}-bit)")

    u32, i32 = c.c_uint32, c.c_int32
    for n, args in {"TLPMX_findRsrc": [u32, c.POINTER(u32)], "TLPMX_getRsrcName": [u32, u32, c.c_char_p],
                    "TLPMX_init": [c.c_char_p, c.c_uint16, c.c_uint16, c.POINTER(u32)],
                    "TLPMX_close": [u32], "TLPMX_writeRaw": [u32, c.c_char_p],
                    "TLPMX_readRaw": [u32, c.c_char_p, u32, c.POINTER(u32)],
                    "TLPMX_errorMessage": [u32, i32, c.c_char_p]}.items():
        f = getattr(lib, n)
        f.restype, f.argtypes = i32, args

    def msg(h, st):
        b = c.create_string_buffer(512)
        lib.TLPMX_errorMessage(h, st, b)
        return b.value.decode(errors="replace")

    print("[2] find devices (TLPMX_findRsrc)")
    cnt = u32(0)
    st = lib.TLPMX_findRsrc(0, c.byref(cnt))
    print(f"    status={st} count={cnt.value}")
    names = []
    for i in range(cnt.value):
        b = c.create_string_buffer(256)
        lib.TLPMX_getRsrcName(0, i, b)
        names.append(b.value.decode())
        print(f"    [{i}] {names[-1]}")
    if not names and not a.resource:
        print("    -> The driver sees no meters. USB works for Windows but not for THIS driver:\n"
              "       open Thorlabs' 'Driver Switcher' / Optical Power Monitor and make sure the\n"
              "       meter uses the Thorlabs VISA (TLVISA) driver, then re-plug it.")
        return
    res = (a.resource or names[0]).encode()

    h = u32(0)
    print(f"[3] open {res.decode()}")
    for idq in (1, 0):
        st = lib.TLPMX_init(res, idq, 0, c.byref(h))
        print(f"    init(IDQuery={idq}) status={st} {msg(h, st) if st < 0 else 'ok'}")
        if st >= 0:
            break
    else:
        print("    -> TLPMX could not open the name it listed. Continuing with lower-level checks.")
        print("       (A blank serial number in the name, '::::', is suspicious: see step [7].)")
        raw_visa(os.path.dirname(path))
        legacy_driver(path)
        return

    def q(cmd, expect_reply=True):
        st = lib.TLPMX_writeRaw(h, cmd.encode())
        if st < 0:
            return f"<write failed: {msg(h, st)}>"
        if not expect_reply:
            return "<sent>"
        b = c.create_string_buffer(4096)
        n = u32(0)
        st = lib.TLPMX_readRaw(h, b, 4096, c.byref(n))
        if st < 0:
            return f"<read failed: {msg(h, st)}>"
        return b.raw[: n.value].decode(errors="replace").strip()

    def errs():
        out = []
        for _ in range(10):
            r = q("SYST:ERR?")
            out.append(r)
            if r.lstrip("+").startswith("0") or r.startswith("<"):
                break
        return out

    def step(label, cmd, expect_reply=True):
        print(f"    {cmd:<34} -> {q(cmd, expect_reply)}")

    print("[4] identification")
    for cmd in ("*IDN?", "SYST:SENS:IDN?", "SYST:SENS1:IDN?", "SYST:SENS1:CONN?"):
        step("", cmd)
    print(f"    error queue: {errs()}")

    print("[5] settings / single reading (old-style commands)")
    for cmd in ("SENS:POW:UNIT W", ):
        step("", cmd, False)
    for cmd in ("SENS:CORR:WAV?", "SENS:CORR:WAV? MIN", "SENS:CORR:WAV? MAX", "SENS:AVER:COUN?",
                "SENS:AVER?", "SENS:POW:RANG:AUTO?", "SENS:CORR:COLL:ZERO:STAT?",
                "SENS:CORR:COLL:ZERO:MAGN?", "MEAS:POW?"):
        step("", cmd)
    print(f"    error queue: {errs()}")

    print("[6] queue streaming (what laserpower uses on a PM100D2)")
    for cmd in ("ABOR", "CONF:POW", "SENS:AVER 100", "INIT:CONT"):
        step("", cmd, False)
    time.sleep(0.6)
    step("", "FETC:ARR:TEXT? 0,8,0")
    step("", "FETC:ARR:LEN?")
    print(f"    error queue: {errs()}")
    q("ABOR", False)

    lib.TLPMX_close(h)
    raw_visa(os.path.dirname(path))
    print("done. Errors like -113 'Undefined header' mean the meter doesn't know that command.")


if __name__ == "__main__":
    main()
