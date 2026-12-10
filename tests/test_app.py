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


async def test_zero_removes_background(tmp_path):
    app, m = make_app(tmp_path, speed=1)
    async with app.run_test(size=(140, 60)) as pilot:
        await wait_for(lambda: m.connected)
        m.set_level(0.0)
        await pilot.pause(0.5)
        m.drain(); await asyncio.sleep(0.5)
        assert max(m.read()) > 1e-5  # background visible
        await pilot.click("#zero")
        await wait_for(lambda: not app._zeroing and not app.query_one("#zero").disabled)
        await asyncio.sleep(0.5)
        assert abs(sum(m.read())) / 5 < 1e-5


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
