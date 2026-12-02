import csv
import threading

import pytest

from laserpower.acquisition import Acquisition, linearity_stats, stability_stats
from laserpower.clock import VirtualClock
from laserpower.meter import MeterError, SimulatedMeter
from laserpower.settings import (LinearitySettings, LongStabilitySettings, StabilitySettings,
                                 parse_settings, plan_duration_s, plan_readings)
from laserpower.storage import CsvRecorder, RunInfo


def make(plan, **kw):
    clock = VirtualClock()
    m = SimulatedMeter(clock, seed=1, connect_delay_s=0)
    m.connect()
    return clock, m, Acquisition(m, plan, clock, **kw)


def test_defaults():
    s, l, n = StabilitySettings(), LongStabilitySettings(), LinearitySettings()
    assert (s.duration_s, s.interval_s) == (300, 1)
    assert (l.duration_s, l.interval_s) == (1800, 30)
    assert n.levels() == [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    assert n.dwell_s == 30
    assert plan_readings(s.to_plan()) == 300 and plan_readings(l.to_plan()) == 60
    assert plan_duration_s(n.to_plan()) == 300


def test_short_run_complete_and_gapfree():
    clock, m, acq = make(StabilitySettings().to_plan())
    res = acq.run()
    assert res.completed and res.error is None
    assert len(res.readings) == 300
    assert [r.t_s for r in res.readings][:3] == pytest.approx([0, 1, 2])
    assert res.overruns == 0  # 0.4 s polling never hits the 8-sample chunk limit
    assert clock.now() == pytest.approx(300, abs=1.0)


def test_long_run():
    _, _, acq = make(LongStabilitySettings().to_plan())
    res = acq.run()
    assert res.completed and len(res.readings) == 60
    assert res.readings[1].t_s == pytest.approx(30)


def test_slow_polling_is_detected():
    import laserpower.acquisition as a
    old = a.POLL_INTERVAL_S
    a.POLL_INTERVAL_S = 1.0  # > 0.8 s: queue overruns
    try:
        _, _, acq = make(StabilitySettings(duration_s=10).to_plan())
        assert acq.run().overruns > 0
    finally:
        a.POLL_INTERVAL_S = old


def test_linearity_prompts_and_levels():
    prompts = []
    holder = {}

    def on_prompt(i, n, seg):
        prompts.append(seg.label)
        holder["m"].set_level(seg.set_point)
        holder["acq"].proceed()

    plan = LinearitySettings().to_plan()
    clock = VirtualClock()
    m = SimulatedMeter(clock, seed=2, connect_delay_s=0)
    m.connect()
    acq = Acquisition(m, plan, clock, on_prompt=on_prompt)
    holder.update(m=m, acq=acq)
    res = acq.run()
    assert res.completed and len(res.readings) == 300
    assert prompts == [f"{p}%" for p in range(10, 101, 10)]
    st = linearity_stats(res.readings)
    assert [r[0] for r in st["rows"]] == list(range(10, 101, 10))
    assert st["r2"] > 0.99
    assert all(r[3] == 30 for r in st["rows"])
    # first reading of a level must reflect the new level, not stale buffer data
    assert res.readings[30].power_w > res.readings[0].power_w * 1.5


def test_cancel_during_prompt_and_run():
    plan = LinearitySettings().to_plan()
    clock = VirtualClock(); m = SimulatedMeter(clock, connect_delay_s=0); m.connect()
    acq = Acquisition(m, plan, clock, on_prompt=lambda *a: acq.stop())
    res = acq.run()
    assert not res.completed and res.error is None and res.readings == []

    holder = {}
    def on_reading(r):
        if len(holder["acq"].result.readings) == 5:
            holder["acq"].stop()
    clock, m, acq = make(StabilitySettings().to_plan(), on_reading=on_reading)
    holder["acq"] = acq
    res = acq.run()
    assert not res.completed and len(res.readings) == 5


def test_unplug_mid_run_keeps_partial_data():
    holder = {}
    def on_reading(r):
        if len(holder["acq"].result.readings) == 20:
            holder["m"].unplug()
    clock, m, acq = make(StabilitySettings().to_plan(), on_reading=on_reading)
    holder.update(acq=acq, m=m)
    res = acq.run()
    assert not res.completed and "not connected" in res.error.lower()
    assert len(res.readings) == 20
    assert not m.connected
    m.replug(); m.connect()  # reconnect works
    assert m.connected


def test_silent_meter_is_detected():
    clock, m, acq = make(StabilitySettings(duration_s=10).to_plan())
    m.read = lambda: []
    res = acq.run()
    assert res.error == "No data from meter"


@pytest.mark.parametrize("raw,msg", [
    ({"duration_s": "0", "interval_s": "1", "avg_s": "0.1", "set_point_pct": "100"}, "duration"),
    ({"duration_s": "10", "interval_s": "0.55", "avg_s": "0.1", "set_point_pct": "100"}, "multiple"),
    ({"duration_s": "10", "interval_s": "1", "avg_s": "2", "set_point_pct": "100"}, "exceed"),
    ({"duration_s": "x", "interval_s": "1", "avg_s": "0.1", "set_point_pct": "100"}, "not a number"),
])
def test_validation(raw, msg):
    with pytest.raises(ValueError, match=msg):
        parse_settings(StabilitySettings, raw)


def test_linearity_custom_levels():
    s = LinearitySettings(start_pct=25, stop_pct=100, step_pct=25)
    assert s.levels() == [25, 50, 75, 100]


def test_csv_roundtrip(tmp_path):
    _, _, acq = make(StabilitySettings(duration_s=5).to_plan())
    res = acq.run()
    rec = CsvRecorder(tmp_path, "shortterm", RunInfo("488", "FMII", "OBJECTIVE_FOCAL", 488, "LAB-PC 1", "ND filter 2, sample A"),
                      res.readings[0].epoch)
    assert rec.path.name.endswith("INPROGRESS.csv")
    for r in res.readings:
        rec.add(r)
    p = rec.close(True)
    assert p.name.startswith("shortterm-LAB-PC_1-488nm-") and "partial" not in p.name
    rows = list(csv.reader(open(p)))
    assert rows[:4] == [["#computer_name"], ["LAB-PC 1"], ["#notes"], ["ND filter 2, sample A"]] and rows[12][0] == "acquisition_datetime"
    assert len(rows) == 13 + 5
    assert float(rows[13][5]) == pytest.approx(res.readings[0].power_w * 1000, rel=1e-4)
    assert rows[13][3] == "OBJECTIVE_FOCAL" and rows[13][4] == "1"


def test_stats():
    _, _, acq = make(StabilitySettings(duration_s=60).to_plan())
    st = stability_stats(acq.run().readings)
    assert st["n"] == 60 and 0 < st["cv_pct"] < 2


def test_trend_only_for_long_runs():
    _, _, acq = make(StabilitySettings(duration_s=300).to_plan())
    assert stability_stats(acq.run().readings)["drift_pct_per_h"] != \
        stability_stats(acq.result.readings)["drift_pct_per_h"]  # nan
    _, _, acq = make(LongStabilitySettings().to_plan())
    assert abs(stability_stats(acq.run().readings)["drift_pct_per_h"]) < 5
