import pytest

from laserpower.acquisition import Acquisition
from laserpower.clock import VirtualClock
from laserpower.meter import MeterError
from laserpower.settings import StabilitySettings
from laserpower.thorlabs import ThorlabsMeter

from fake_scpi import FakePM100D2


def make(**kw):
    clock = VirtualClock()
    fake = FakePM100D2(clock, **kw)
    return clock, fake, ThorlabsMeter(transport_factory=lambda: fake)


def test_connect_identifies_and_configures():
    _, fake, m = make()
    m.connect()
    assert m.connected and m.name == "PM100D2" and m.sensor == "S170C"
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
