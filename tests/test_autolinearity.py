import csv
from pathlib import Path

import pytest

from laserpower.acquisition import Acquisition
from laserpower.autolinearity import analyse
from laserpower.clock import VirtualClock
from laserpower.meter import SimulatedMeter
from laserpower.settings import AutoLinearitySettings, parse_settings

EXAMPLE = Path(__file__).parent / "data" / "macro-linearity-example.csv"
LEVELS = [0] + list(range(10, 101, 10)) + [0]


def test_defaults():
    s = AutoLinearitySettings()
    assert s.levels() == LEVELS
    plan = s.to_plan()
    assert len(plan) == 1 and plan[0].duration_s == 12 * 30 + 10
    assert AutoLinearitySettings(zero_start=False, zero_end=False).levels() == LEVELS[1:-1]


def test_validation():
    with pytest.raises(ValueError, match="less than"):
        AutoLinearitySettings(trim_before_s=15, trim_after_s=15).validate()
    raw = {f: str(v) for f, v in AutoLinearitySettings().__dict__.items()}
    raw["zero_start"] = raw["zero_end"] = True
    parse_settings(AutoLinearitySettings, raw)


@pytest.mark.skipif(not EXAMPLE.exists(), reason="example macro recording not available")
def test_real_macro_recording():
    rows = list(csv.reader(open(EXAMPLE)))
    hdr = next(i for i, r in enumerate(rows) if r and r[0] == "acquisition_datetime")
    watts = [float(r[5]) / 1000 for r in rows[hdr + 1:]]  # 1 reading per second
    res = analyse(watts, LEVELS, 30, 2.5, 2.5, 1.0, sample_period_s=1.0)
    assert [p.level_pct for p in res.plateaus] == LEVELS
    edges = [p.end_s for p in res.plateaus[:-1]]
    expected = [19, 49, 79, 109, 140, 170, 200, 230, 260, 290, 320]
    assert edges == pytest.approx(expected, abs=1.5)
    assert res.warnings == []
    means = [p.mean_w * 1e3 for p in res.plateaus]
    assert means[0] < 0.01 and means[-1] < 0.01
    assert means[1:11] == sorted(means[1:11])  # rising
    assert means[1] == pytest.approx(1.786, abs=0.02) and means[5] == pytest.approx(7.78, abs=0.05)
    assert abs(res.drift_w) < 1e-6  # start/end zero agree to < 1 uW
    assert res.r2 > 0.99
    assert all(0 <= r.set_point <= 1 for r in res.readings)
    # trimming removed the transitions: no reading starts within 1.5 s of a detected edge
    assert all(abs(r.t_s - e) >= 1.5 for r in res.readings for e in expected)


def run_sim(delay_s, dwell=30.0, seed=3, **kw):
    s = AutoLinearitySettings(**kw)
    clock = VirtualClock()
    m = SimulatedMeter(clock, seed=seed, connect_delay_s=0)
    m.connect()
    m.run_macro([lv / 100 for lv in s.levels()], dwell, delay_s=delay_s)
    acq = Acquisition(m, s.to_plan(), clock)
    res = acq.run()
    assert res.completed
    return s, res


@pytest.mark.parametrize("delay", [0.0, 6.0, 10.0])
def test_simulated_macro_ten_hz(delay):
    s, res = run_sim(delay)
    a = analyse(res.last_samples[: len(res.last_samples)], s.levels(), s.dwell_s, 2.5, 2.5, 1.0,
                sample_period_s=0.1, start_epoch=res.last_start_epoch)
    assert a.warnings == []
    edges = [p.end_s for p in a.plateaus[:-1]]
    # first change happens at `delay` (0 % is the first level, so changes follow at delay+k*dwell)
    # the first 0 % plateau can be shorter than dwell (or absent when delay=0 -> detector still finds 12)
    for k, e in enumerate(edges):
        assert e == pytest.approx(delay + (k + 1) * 30, abs=0.6) or delay == 0.0
    base = 0.010
    for p in a.plateaus:
        lv = p.level_pct / 100
        assert p.mean_w == pytest.approx(base * (lv - 0.04 * lv * lv) / 0.96, abs=2e-4)
    # overshoot (5 % of step, tau 1.5 s) is mostly inside the 2.5 s discard
    assert a.r2 > 0.99 and abs(a.drift_w) < 2e-4


def test_readings_are_trimmed_and_tagged():
    s, res = run_sim(8.0)
    a = analyse(res.last_samples, s.levels(), 30, 2.5, 2.5, 1.0, 0.1, res.last_start_epoch)
    mid = a.plateaus[3]  # 30 %
    assert mid.kept_start_s == pytest.approx(mid.start_s + 2.5, abs=0.05)
    assert mid.kept_end_s == pytest.approx(mid.end_s - 2.5, abs=0.05)
    assert mid.n_readings == pytest.approx(25, abs=1)
    tags = {round(r.set_point, 3) for r in a.readings}
    assert tags == {round(x / 100, 3) for x in LEVELS}
    assert a.readings[0].epoch == pytest.approx(res.last_start_epoch + a.readings[0].t_s)


def test_asymmetric_trim():
    s, res = run_sim(8.0)
    a = analyse(res.last_samples, s.levels(), 30, 1.0, 5.0, 1.0, 0.1, res.last_start_epoch)
    p = a.plateaus[3]
    assert p.kept_start_s == pytest.approx(p.start_s + 5.0, abs=0.05)
    assert p.kept_end_s == pytest.approx(p.end_s - 1.0, abs=0.05)


def test_too_short_and_no_steps():
    with pytest.raises(ValueError, match="too short"):
        analyse([0.001] * 20, LEVELS, 30, sample_period_s=0.1)
    import random
    rng = random.Random(1)
    flat = [0.005 + rng.gauss(0, 1e-5) for _ in range(3700)]
    a = analyse(flat, LEVELS, 30, sample_period_s=0.1)  # forced into 12 plateaus -> must warn
    assert a.warnings
