import csv
import textwrap

import pytest

from laserpower.clock import VirtualClock
from laserpower.meter import SimulatedMeter
from laserpower.sequence import (ConfigError, LaserStep, SequenceConfig, SequenceRun,
                                 load_sequences)
from laserpower.storage import RunInfo


def make_cfg(nms=(405, 488, 561), **kw):
    lasers = tuple(LaserStep(nm, step_pct=25.0, dwell_s=12.0) for nm in nms)
    return SequenceConfig("TEST", lasers, dark_dwell_s=10, slack_s=5, trim_before_s=2,
                          trim_after_s=2, **kw)


def script(cfg, drop_level=None, levels=None):
    """Macro script for ``cfg``; ``levels`` overrides the levels each laser really runs."""
    steps = []
    for lz in cfg.lasers:
        steps.append((0.0, cfg.dark_dwell_s))
        steps += [(p / 100, lz.dwell_s) for p in (levels or lz.levels_pct())]
    steps.append((0.0, cfg.dark_dwell_s))
    return steps


def run(cfg, tmp_path, steps, delay=8.0, stopper=None):
    clock = VirtualClock()
    m = SimulatedMeter(clock, seed=3, connect_delay_s=0)
    m.connect()
    m._background = 0.0
    m.run_script(steps, delay_s=delay)
    info = lambda lz: RunInfo(str(lz.wavelength_nm), "SIM", "LOC", lz.wavelength_nm, "HOST", "")
    r = SequenceRun(m, cfg, clock, tmp_path, info)
    return m, r.run()


def test_good_sequence_switches_wavelength_and_saves_each_line(tmp_path):
    cfg = make_cfg()
    m, res = run(cfg, tmp_path, script(cfg))
    assert res.error is None and res.completed
    assert [nm for _, nm in m.wl_log] == [405, 488, 561]
    # switching happens at the drop after each line, not before the next light
    t_drop1 = 8 + 10 + 4 * 12  # delay + dark + 4 levels
    assert m.wl_log[1][0] == pytest.approx(t_drop1, abs=1.5)
    assert len(res.blocks) == 3 and all(b.path and b.path.exists() for b in res.blocks)
    rows = list(csv.reader(open(res.blocks[0].path)))
    data = rows[13:]
    sps = sorted({float(r[4]) for r in data})
    assert sps == [0.0, 0.25, 0.5, 0.75, 1.0]
    assert "405" in res.blocks[0].path.name
    # last line also has the closing 0 %
    assert res.blocks[2].auto.zero_end_w is not None
    assert res.baseline_w is not None and res.final_zero_w is not None  # opening 0 % kept
    assert res.drift_w == pytest.approx(res.final_zero_w - res.baseline_w)
    rows0 = list(csv.reader(open(res.blocks[0].path)))[13:]
    assert float(rows0[0][4]) == 0.0 and len(rows0) >= 10  # baseline rows are in the first file


def test_wrong_number_of_levels_stops_and_keeps_earlier_lines(tmp_path):
    cfg = make_cfg()
    steps = script(cfg)
    # second laser runs 5 levels instead of 4
    k = 1 + 4 + 1  # leading dark + 4 levels of laser 1, then dark of laser 2
    steps[k + 1:k + 1] = [(1.0, 12.0)]
    _m, res = run(cfg, tmp_path, steps)
    assert not res.completed and res.out_of_step
    assert "488" in res.error and "mismatch" in res.error
    assert len(list(tmp_path.glob("seq-linearity-*.csv"))) == 1  # only the good first line
    assert list(tmp_path.glob("sequence-partial-*-partial.csv"))  # rejected data kept raw


def test_too_few_levels_detected(tmp_path):
    cfg = make_cfg()
    steps = script(cfg)
    del steps[1]  # first laser misses a level
    _m, res = run(cfg, tmp_path, steps)
    assert res.out_of_step and "405" in res.error


def test_macro_never_starts(tmp_path):
    cfg = SequenceConfig("T", (LaserStep(405, step_pct=50, dwell_s=12),), dark_dwell_s=10,
                         slack_s=5, start_timeout_s=30, trim_before_s=2, trim_after_s=2)
    _m, res = run(cfg, tmp_path, [(0.0, 1000.0)])
    assert res.out_of_step and "No laser light" in res.error


def test_extra_light_after_last_line(tmp_path):
    cfg = make_cfg(nms=(405,))
    steps = script(cfg)[:-1] + [(0.0, 10.0), (0.5, 30.0)]  # macro goes on to another line
    steps = script(cfg)[:-1] + [(0.0, 10.0), (0.5, 30.0)]
    _m, res = run(cfg, tmp_path, steps)
    assert res.out_of_step and "more steps" in res.error


def test_config_file_single_layout(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text(textwrap.dedent("""
        [My-PC]
        macro = "m"
        [[My-PC.laser]]
        wavelength_nm = 488
        [[My-PC.laser]]
        wavelength_nm = 561
        type = "stability"
        duration_s = 120
    """))
    (cfg,) = load_sequences(f, "my-pc")
    assert [l.wavelength_nm for l in cfg.lasers] == [488, 561]
    assert cfg.lasers[1].kind == "stability" and cfg.lasers[0].levels_pct()[-1] == 100
    assert load_sequences(f, "other") == []
    f.write_text("[My-PC]\nbogus = 1\n")
    with pytest.raises(ConfigError, match="unknown"):
        load_sequences(f, "My-PC")


def test_config_file_named_sequences_share_and_override_settings(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text(textwrap.dedent("""
        [PC]
        macro = "shared"
        dark_dwell_s = 12
        [PC.sequence.full]
        description = "all"
        [[PC.sequence.full.laser]]
        wavelength_nm = 405
        [[PC.sequence.full.laser]]
        wavelength_nm = 488
        [PC.sequence.quick]
        macro = "quick macro"
        [[PC.sequence.quick.laser]]
        wavelength_nm = 405
        step_pct = 25
        dwell_s = 15
    """))
    full, quick = load_sequences(f, "PC")
    assert (full.name, quick.name) == ("full", "quick")
    assert full.macro == "shared" and quick.macro == "quick macro"
    assert full.dark_dwell_s == quick.dark_dwell_s == 12
    assert full.description == "all" and len(full.lasers) == 2
    assert quick.expected_total_s == pytest.approx(12 + 4 * 15 + 12)
    f.write_text(f.read_text() + "\n[[PC.laser]]\nwavelength_nm = 1\n")
    with pytest.raises(ConfigError, match="not both"):
        load_sequences(f, "PC")


def test_dark_noise_bursts_are_not_mistaken_for_light(tmp_path):
    """Short spikes in the dark (well above the threshold) must not start a line or stop the run."""
    cfg = make_cfg(nms=(405, 488))
    clock = VirtualClock()
    m = SimulatedMeter(clock, seed=3, connect_delay_s=0)
    m.connect()
    m._background = 0.0
    m.run_script(script(cfg), delay_s=8.0)
    orig = m._sample

    def noisy(idx):
        v = orig(idx)
        t = idx / 10.0
        # 0.5 s bursts of +40 uW during the dark waits (before the first light and between lines)
        if t < 8 + 10 and int(t * 2) % 7 == 3:
            v += 40e-6
        if 8 + 10 + 4 * 12 + 2 < t < 8 + 10 + 4 * 12 + 10 and int(t * 2) % 5 == 1:
            v += 40e-6
        return v

    m._sample = noisy
    info = lambda lz: RunInfo(str(lz.wavelength_nm), "SIM", "LOC", lz.wavelength_nm, "HOST", "")
    res = SequenceRun(m, cfg, clock, tmp_path, info).run()
    assert res.error is None and res.completed
    assert len(res.blocks) == 2


def test_noise_during_initial_dark_period_is_ignored(tmp_path):
    """A burst of 'light' while the macro's opening 0 % is still running must not count."""
    cfg = SequenceConfig("T", (LaserStep(405, step_pct=25, dwell_s=12),), dark_dwell_s=30,
                         slack_s=5, trim_before_s=2, trim_after_s=2)
    clock = VirtualClock()
    m = SimulatedMeter(clock, seed=3, connect_delay_s=0)
    m.connect()
    m._background = 0.0
    m.run_script(script(cfg), delay_s=5.0)
    orig = m._sample
    m._sample = lambda idx: orig(idx) + (60e-6 if 100 <= idx < 160 else 0.0)  # 6 s burst at 10 s
    info = lambda lz: RunInfo(str(lz.wavelength_nm), "SIM", "LOC", lz.wavelength_nm, "HOST", "")
    res = SequenceRun(m, cfg, clock, tmp_path, info).run()
    assert res.error is None and res.completed


def test_output_dir_setting_shared_and_overridable(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text(textwrap.dedent("""
        [PC]
        output_dir = "~/data/all"
        [PC.sequence.a]
        [[PC.sequence.a.laser]]
        wavelength_nm = 405
        [PC.sequence.b]
        output_dir = "D:/other"
        [[PC.sequence.b.laser]]
        wavelength_nm = 405
    """))
    a, b = load_sequences(f, "pc")
    assert a.output_dir == "~/data/all" and b.output_dir == "D:/other"
