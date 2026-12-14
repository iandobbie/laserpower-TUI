import asyncio

import pytest

from laserpower.app import LaserPowerApp
from laserpower.clock import Clock
from laserpower.meter import SimulatedMeter


def make_app(tmp_path, speed=60):
    clock = Clock(speed)
    m = SimulatedMeter(clock, connect_delay_s=0.05)
    return LaserPowerApp(m, clock, tmp_path), m


async def wait_for(pred, timeout=20):
    for _ in range(int(timeout / 0.1)):
        if pred():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("timed out")


async def test_connect_reconnect_wavelength(tmp_path):
    app, m = make_app(tmp_path)
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        await pilot.pause(0.5)
        assert app.query_one("#wavelength").value == "488"
        app.query_one("#wavelength").value = "561"
        await pilot.click("#set-wl")
        await wait_for(lambda: m.get_wavelength().set_nm == 561)
        # unplug -> UI notices -> reconnect fails then succeeds after replug
        m.unplug()
        await wait_for(lambda: not m.connected)
        await pilot.press("ctrl+r")
        await pilot.pause(0.5)
        assert not m.connected
        m.replug()
        await pilot.press("ctrl+r")
        await wait_for(lambda: m.connected)


async def test_short_run_writes_csv(tmp_path):
    app, m = make_app(tmp_path, speed=100)
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        await pilot.pause(0.3)
        app.query_one("#short__duration_s").value = "20"
        app.query_one("#note").value = "hello note"
        await pilot.pause()
        await pilot.click("#start")
        await wait_for(lambda: not app._acquiring and app._readings, timeout=30)
        assert len(app._readings) == 20
        files = list(tmp_path.glob("shortterm-*-488nm-*.csv"))
        assert len(files) == 1 and "INPROGRESS" not in files[0].name
        assert "hello note" in files[0].read_text().splitlines()[3]
        assert app.query_one("#short__duration_s").value == "300"  # reset after run


async def test_linearity_prompts(tmp_path):
    app, m = make_app(tmp_path, speed=100)
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        await pilot.pause(0.3)
        app.query_one("#modes").active = "linearity"
        app.query_one("#linearity__start_pct").value = "50"
        app.query_one("#linearity__dwell_s").value = "5"
        app.query_one("#linearity__avg_s").value = "1"
        await pilot.pause()
        await pilot.click("#start")
        for k in range(6):  # 50..100 step 10
            await wait_for(lambda: app.query_one("#continue").styles.display == "block")
            await pilot.click("#continue")
            await wait_for(lambda: len(app._readings) >= (k + 1) * 5)
        await wait_for(lambda: not app._acquiring, timeout=30)
        assert len(app._readings) == 6 * 5
        assert list(tmp_path.glob("linearity-*.csv"))


async def test_bad_settings_blocked(tmp_path):
    app, m = make_app(tmp_path)
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        app.query_one("#short__interval_s").value = "0.55"
        await pilot.pause()
        await pilot.click("#start")
        await pilot.pause(0.3)
        assert not app._acquiring


async def collect(m, n=8):
    """Samples read directly from the meter (the app's idle monitor takes some of them too)."""
    got = []
    for _ in range(n * 10):
        got += m.read()
        if len(got) >= n:
            break
        await asyncio.sleep(0.1)
    return got


async def test_zero_removes_background(tmp_path):
    app, m = make_app(tmp_path, speed=1)
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        m.set_level(0.0)
        await pilot.pause(0.5)
        assert max(await collect(m)) > 1e-5  # background visible
        await pilot.click("#zero")
        await wait_for(lambda: not app._zeroing and not app.query_one("#zero").disabled)
        got = await collect(m)
        assert abs(sum(got)) / len(got) < 1e-5


async def test_unsent_wavelength_blocks_start(tmp_path):
    app, m = make_app(tmp_path, speed=100)
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        await pilot.pause(0.5)
        assert "sent" in str(app.query_one("#wl-state").render())
        app.query_one("#wavelength").value = "561"
        await pilot.pause()
        assert "NOT SENT" in str(app.query_one("#wl-state").render())
        assert app.query_one("#wavelength").has_class("pending")
        app.query_one("#short__duration_s").value = "5"
        await pilot.click("#start")
        await pilot.pause(0.3)
        assert not app._acquiring and not app._readings
        await pilot.click("#set-wl")
        await wait_for(lambda: not app.query_one("#wavelength").has_class("pending"))
        assert m.get_wavelength().set_nm == 561
        await pilot.click("#start")
        await wait_for(lambda: not app._acquiring and app._readings, timeout=30)


async def test_auto_linearity_run_writes_raw_and_tagged(tmp_path):
    app, m = make_app(tmp_path, speed=100)
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        await pilot.pause(0.3)
        app.query_one("#modes").active = "autolin"
        await pilot.pause()
        await pilot.click("#start")
        await wait_for(lambda: not app._acquiring and app._auto is not None, timeout=40)
        assert [p.level_pct for p in app._auto.plateaus][:3] == [0, 10, 20]
        raw = list(tmp_path.glob("autolinearity-raw-*nm-*.csv"))
        tagged = [f for f in tmp_path.glob("autolinearity-*nm-*.csv") if "-raw-" not in f.name]
        assert len(raw) == 1 and len(tagged) == 1 and "partial" not in tagged[0].name
        raw_rows = raw[0].read_text().splitlines()
        assert len(raw_rows) == 13 + 370 and raw_rows[13].split(",")[4] == ""  # untagged raw
        tag_rows = [r.split(",") for r in tagged[0].read_text().splitlines()[13:]]
        assert {float(r[4]) for r in tag_rows} >= {0.0, 0.5, 1.0}
        assert app.query_one("#autolin__dwell_s").value == "30"  # settings reset after run


async def test_sequence_tab_runs_and_labels_wavelengths(tmp_path):
    from laserpower.sequence import LaserStep, SequenceConfig
    cfg = SequenceConfig("T", (LaserStep(405, step_pct=25, dwell_s=12),
                               LaserStep(561, step_pct=25, dwell_s=12)), macro="M",
                         dark_dwell_s=10, slack_s=5, trim_before_s=2, trim_after_s=2)
    clock = Clock(100)
    m = SimulatedMeter(clock, connect_delay_s=0.05)
    app = LaserPowerApp(m, clock, tmp_path, sequences=[cfg])
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        await pilot.pause(0.3)
        app.query_one("#modes").active = "sequence"
        await pilot.pause(0.2)
        await pilot.press("ctrl+s")
        await wait_for(lambda: not app._acquiring and app._seq is None, timeout=60)
        assert len(list(tmp_path.glob("seq-linearity-*405nm*.csv"))) == 1
        assert len(list(tmp_path.glob("seq-linearity-*561nm*.csv"))) == 1
        assert [nm for _, nm in m.wl_log][:2] == [405, 561]
        assert [nm for _, nm in app._seq_sections] == [405, 561]
        assert "Sequence finished" in str(app.query_one("#status").render())
        open(tmp_path / "shot.svg", "w").write(app.export_screenshot())


async def test_multiple_sequences_and_reload(tmp_path):
    from laserpower.sequence import load_sequences
    f = tmp_path / "s.toml"
    f.write_text("""
[PC]
slack_s = 5
trim_before_s = 2
trim_after_s = 2
[PC.sequence.full]
description = "everything"
[[PC.sequence.full.laser]]
wavelength_nm = 405
step_pct = 25
dwell_s = 12
[[PC.sequence.full.laser]]
wavelength_nm = 561
step_pct = 25
dwell_s = 12
[PC.sequence.quick]
[[PC.sequence.quick.laser]]
wavelength_nm = 488
step_pct = 50
dwell_s = 12
""")
    clock = Clock(100)
    m = SimulatedMeter(clock, connect_delay_s=0.05)
    app = LaserPowerApp(m, clock, tmp_path / "out", sequences=load_sequences(f, "PC"),
                        config_path=f, system="PC")
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        await pilot.pause(0.3)
        assert [c.name for c in app.sequences] == ["full", "quick"]
        app.query_one("#modes").active = "sequence"
        await pilot.pause(0.2)
        app.query_one("#seq-select").value = "quick"
        await pilot.pause(0.2)
        assert app.sequence.name == "quick"
        # edit the file: 'quick' disappears, a new one appears; selection falls back
        f.write_text(f.read_text().replace("[PC.sequence.quick]", "[PC.sequence.tiny]")
                     .replace("PC.sequence.quick.laser", "PC.sequence.tiny.laser"))
        await pilot.click("#seq-reload")
        await pilot.pause(0.3)
        assert [c.name for c in app.sequences] == ["full", "tiny"]
        assert app.sequence.name == "full"
        # a broken file keeps the previous sequences
        f.write_text("[PC]\nbogus = 1\n")
        app.action_reload_sequences()
        await pilot.pause(0.2)
        assert [c.name for c in app.sequences] == ["full", "tiny"]
        # run the chosen one
        f.write_text("[PC]\n[PC.sequence.one]\n[[PC.sequence.one.laser]]\nwavelength_nm = 561\n"
                     "step_pct = 50\ndwell_s = 12\n")
        app.action_reload_sequences()
        await pilot.pause(0.2)
        await pilot.press("ctrl+s")
        await wait_for(lambda: not app._acquiring and app._seq is None, timeout=60)
        assert len(list((tmp_path / "out").glob("seq-linearity-*561nm*.csv"))) == 1
        # no section for this computer -> tab hidden
        f.write_text("[OTHER]\n[[OTHER.laser]]\nwavelength_nm = 488\n")
        app.action_reload_sequences()
        await pilot.pause(0.2)
        assert app.sequences == [] and app.query_one("#modes").active != "sequence"
