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
        print("    -> could not open. If IDQuery=1 fails but 0 works the driver doesn't recognise "
              "this model.")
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
            if r.startswith("0") or r.startswith("<"):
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
                "SENS:AVER?", "SENS:POW:RANG:AUTO?", "MEAS:POW?"):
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
    print("done. Errors like -113 'Undefined header' mean the meter doesn't know that command.")


if __name__ == "__main__":
    main()
