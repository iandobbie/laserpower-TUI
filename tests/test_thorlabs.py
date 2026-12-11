from pathlib import Path

import pytest

from laserpower.acquisition import Acquisition
from laserpower.clock import VirtualClock
from laserpower.meter import MeterError
from laserpower.settings import StabilitySettings
from laserpower.thorlabs import ThorlabsMeter

from fake_scpi import FakePM100A, FakePM100D2


def make(**kw):
    clock = VirtualClock()
    fake = FakePM100D2(clock, **kw)
    return clock, fake, ThorlabsMeter(transport_factory=lambda: fake)


def test_connect_identifies_and_configures():
    _, fake, m = make()
    m.connect()
    assert m.connected and not m.polled and m.name == "PM100D2" and m.sensor == "S170C"
    assert "S170C" in m.describe() and "P0000001" in m.describe()
    assert fake.avg == 100 and fake.streaming
    assert "SENS:POW:UNIT W" in fake.log and fake.errors == []


def test_no_sensor_head():
    _, fake, m = make(sensor_connected=False)
    with pytest.raises(MeterError, match="no sensor"):
        m.connect()
    assert not m.connected and fake.closed


def test_wavelength_range_and_coercion():
    _, _, m = make()
    m.connect()
    info = m.get_wavelength()
    assert (info.set_nm, info.min_nm, info.max_nm) == (488, 350, 1100)
    assert m.set_wavelength(561).set_nm == 561
    assert m.set_wavelength(1500).set_nm == 1100


def test_read_chunking_and_drain():
    clock, fake, m = make()
    m.connect()
    clock._t += 0.45  # 4 samples at 10 Hz
    assert len(m.read()) == 4
    clock._t += 5  # queue overfills -> capped at 10, reads return <= 8
    first = m.read()
    assert len(first) == 8
    m.drain()
    assert m.read() == []
    clock._t += 0.2  # 5.45 s -> 5.65 s: 2 new samples
    assert len(m.read()) == 2


def test_engine_run_over_thorlabs():
    clock, _, m = make()
    m.connect()
    res = Acquisition(m, StabilitySettings(duration_s=60).to_plan(), clock).run()
    assert res.completed and len(res.readings) == 60 and res.overruns == 0
    assert res.readings[0].power_w == pytest.approx(0.005 + 2e-5)


def test_zero_removes_background_and_restarts_stream():
    clock, fake, m = make()
    m.connect()
    m.zero()
    clock._t += 0.3
    vals = m.read()
    assert vals and all(v == pytest.approx(0.005) for v in vals)
    assert fake.streaming


def test_zero_failure_reports_device_error():
    _, fake, m = make(); fake.fail_zero = True
    m.connect()
    with pytest.raises(MeterError, match="Settings conflict"):
        m.zero()
    assert fake.streaming  # stream restarted even on failure


def test_unplug_marks_disconnected():
    _, fake, m = make()
    m.connect()
    fake.alive = False
    with pytest.raises(MeterError):
        m.read()
    assert not m.connected
    with pytest.raises(MeterError, match="not connected"):
        m.read()


def test_log_file_is_written_and_dated(tmp_path):
    import logging, re
    from laserpower.logs import setup_logging
    path = setup_logging(tmp_path)
    logging.getLogger("laserpower.test").error("something %s", "bad")
    for h in logging.getLogger("laserpower").handlers:
        h.flush()
    assert re.fullmatch(r"laserpower-\d{4}-\d{2}-\d{2}\.log", path.name)
    text = path.read_text()
    assert re.search(r"^\d{4}-\d{2}-\d{2} \d\d:\d\d:\d\d\.\d{3} ERROR   laserpower.test: something bad$",
                     text, re.M)
    assert "laserpower started" in text


# ---- PM100A (polled mode) -------------------------------------------------------
import time

import laserpower.thorlabs as tl


def make_a(**kw):
    clock = VirtualClock()
    fake = FakePM100A(clock, **kw)
    return fake, ThorlabsMeter(transport_factory=lambda: fake)


def test_pm100a_connects_without_queue_commands():
    fake, m = make_a()
    m.connect()
    try:
        assert m.connected and m.polled and m.name == "PM100A" and m.sensor == "S170C"
        assert not any(c.startswith(("FETC", "INIT", "ABOR")) for c in fake.log)
        assert "SENS:AVER:COUN" in " ".join(fake.log)
    finally:
        m.disconnect()


def test_pm100a_polls_at_10hz_and_drains():
    _, m = make_a()
    m.connect()
    try:
        time.sleep(0.75)
        vals = m.read()
        assert 5 <= len(vals) <= 8
        assert vals[0] == pytest.approx(0.005 + 2e-5)
        m.drain()
        assert m.read() == []
        time.sleep(0.45)
        assert 3 <= len(m.read()) <= 5
    finally:
        m.disconnect()


def test_pm100a_engine_run_real_time():
    from laserpower.clock import Clock
    _, m = make_a()
    m.connect()
    try:
        res = Acquisition(m, StabilitySettings(duration_s=3).to_plan(), Clock()).run()
        assert res.completed and len(res.readings) == 3 and res.overruns == 0
    finally:
        m.disconnect()


def test_pm100a_zero_falls_back_to_fixed_wait(monkeypatch):
    monkeypatch.setattr(tl, "LEGACY_ZERO_WAIT_S", 0.1)
    fake, m = make_a()
    m.connect()
    try:
        m.zero()
        time.sleep(0.35)
        vals = m.read()
        assert vals and all(v == pytest.approx(0.005) for v in vals)
    finally:
        m.disconnect()


def test_pm100a_link_loss_reported():
    fake, m = make_a()
    m.connect()
    time.sleep(0.25)
    fake.alive = False
    time.sleep(0.4)
    with pytest.raises(MeterError):
        m.read()
    assert not m.connected


# ---- FieldMax DLL discovery --------------------------------------------------------------
def _touch(p):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"")
    return str(p)


@pytest.mark.parametrize("rel", [("Win10", "x64"), ("Win10", "FieldMax2Lib", "x64"), ("Win10",)])
def test_fieldmax_dll_found_in_known_layouts(tmp_path, rel):
    from laserpower.meter import find_fieldmax_dll
    want = _touch(tmp_path / "Coherent" / "FieldMaxII PC" / "Drivers" / Path(*rel) / "FieldMax2Lib.dll")
    assert find_fieldmax_dll(roots=[str(tmp_path)]) == want


def test_fieldmax_dll_search_and_errors(tmp_path, monkeypatch):
    from laserpower.meter import find_fieldmax_dll
    monkeypatch.delenv("FIELDMAX2LIB_DLL", raising=False)
    base = tmp_path / "Coherent" / "FieldMaxII PC" / "Drivers"
    _touch(base / "Other" / "x86" / "FieldMax2Lib.dll")
    want = _touch(base / "Other" / "x64" / "FieldMax2Lib.dll")
    assert find_fieldmax_dll(roots=[str(tmp_path)]) == want  # prefers the 64-bit build
    with pytest.raises(MeterError, match="--dll"):
        find_fieldmax_dll(roots=[str(tmp_path / "nothing")])
    with pytest.raises(MeterError, match="not found at"):
        find_fieldmax_dll(str(tmp_path / "missing.dll"))
    explicit = _touch(tmp_path / "mine.dll")
    assert find_fieldmax_dll(explicit) == explicit
    monkeypatch.setenv("FIELDMAX2LIB_DLL", explicit)
    assert find_fieldmax_dll() == explicit
