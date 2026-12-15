"""Textual user interface."""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import fields
from pathlib import Path

from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import (Button, Checkbox, Collapsible, Footer, Header, Input, Label,
                             ProgressBar, Select, Static, TabbedContent, TabPane)
from textual_plotext import PlotextPlot

from .autolinearity import AutoResult, analyse
from .acquisition import (POLL_INTERVAL_S, STALL_TIMEOUT_S, Acquisition, Reading,
                          linearity_stats, stability_stats)
from .clock import Clock
from .meter import MeterError, PowerMeter, SimulatedMeter
from .sequence import BlockResult, ConfigError, SequenceConfig, SequenceRun, load_sequences
from .settings import MODES, parse_settings, plan_duration_s, plan_readings
from .storage import CsvRecorder, RunInfo, computer_name

log = logging.getLogger("laserpower.app")

# Edited settings apply to a single run; afterwards the fields go back to the defaults.
RESET_AFTER_RUN = True


def format_power(w: float) -> str:
    a = abs(w)
    if a >= 1:
        return f"{w:.4f} W"
    if a >= 1e-3:
        return f"{w * 1e3:.4f} mW"
    if a >= 1e-6:
        return f"{w * 1e6:.3f} µW"
    return f"{w * 1e9:.1f} nW"


def format_hms(s: float) -> str:
    s = int(round(max(0, s)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _wid(mode: str, name: str) -> str:
    return f"{mode}__{name}"


class LaserPowerApp(App):
    TITLE = "Laser power meter"
    CSS = """
    #main { padding: 0 1; }
    .row { height: auto; margin-bottom: 1; align-vertical: middle; }
    Input { height: 1; border: none; padding: 0 1; }
    Button { height: 1; min-width: 10; border: none; }
    #conn { width: 1fr; }
    #live { width: 28; text-style: bold; color: $accent; content-align: right middle; }
    #wl-label, #note-label { width: 28; }
    #note { width: 1fr; }
    #live { height: 1; }
    #conn { height: 1; }
    #conn-detail { display: none; height: auto; color: $error; margin-bottom: 1; }
    #wavelength { width: 12; }
    #wl-range { margin-left: 2; color: $text-muted; }
    #wl-state { margin-left: 2; width: auto; }
    #wavelength.pending { background: $warning 40%; }
    Button { margin-right: 1; }
    .frow { height: 1; margin-bottom: 0; }
    .flabel { width: 46; height: 1; }
    .finput { width: 14; }
    .funit { width: 6; margin-left: 1; height: 1; }
    .estimate { margin: 0 0 1 0; color: $text-muted; }
    #modes TabPane { padding: 1 1 0 1; }
    #modes Tab { border-left: solid grey; padding: 0 2; }
    #modes Tab:first-child { border-left: none; }
    #config { height: auto; }
    #seq-select { width: 40; margin-right: 1; }
    Collapsible { margin-bottom: 1; }
    Checkbox { height: 1; border: none; padding: 0; }
    ProgressBar { width: 1fr; }
    Bar { width: 1fr; }
    .estimate.bad { color: $error; }
    #banner { height: auto; padding: 0 1; margin-bottom: 1; }
    #banner.prompt { background: $warning; color: $text; text-style: bold; padding: 1; }
    #status { margin-bottom: 1; }
    #results { height: 20; }
    #plot { width: 2fr; min-width: 40; }
    #stats { width: 1fr; min-width: 36; padding-left: 2; }
    #continue { display: none; }
    """

    BINDINGS = [
        Binding("ctrl+r", "reconnect", "Reconnect"),
        Binding("ctrl+s", "start", "Start"),
        Binding("escape", "stop", "Stop"),
        Binding("ctrl+l", "reload_sequences", "Reload sequences"),
        Binding("ctrl+u", "sim_unplug", "Sim: unplug/replug"),
    ]

    def __init__(self, meter: PowerMeter, clock: Clock | None = None,
                 output_dir: str | Path = "data", log_path: Path | None = None,
                 sequences: list[SequenceConfig] | None = None,
                 sequence_error: str | None = None,
                 config_path: str | Path | None = None, system: str | None = None) -> None:
        super().__init__()
        self.log_path = log_path
        self.sequences: list[SequenceConfig] = list(sequences or [])
        self.sequence_error = sequence_error
        self.config_path = config_path  # re-read by "Reload sequences"
        self.system_name = system or computer_name()
        self._seq_name = self.sequences[0].name if self.sequences else ""
        self._seq: SequenceRun | None = None
        self._seq_blocks: list[BlockResult] = []
        self._seq_sections: list[tuple[float, int]] = []
        self._seq_current = -1
        self._meter_name_default = meter.name.split(" ")[0]
        self.meter = meter
        self.clock = clock or Clock()
        self.output_dir = str(output_dir)
        self._quit = threading.Event()
        self._connecting = False
        self._zeroing = False
        self._acquiring = False
        self._acq: Acquisition | None = None
        self._readings: list[Reading] = []
        self._run_mode = "short"
        self._auto: AutoResult | None = None
        self._wavelength: int | None = None

    @property
    def sequence(self) -> SequenceConfig | None:
        """The sequence chosen in the Sequence tab."""
        return next((c for c in self.sequences if c.name == self._seq_name),
                    self.sequences[0] if self.sequences else None)

    def _seq_options(self) -> list[tuple[str, str]]:
        return [(f"{c.name or 'Sequence'}  ·  {len(c.lasers)} lasers, "
                 f"{format_hms(c.expected_total_s)}", c.name) for c in self.sequences
                ] or [("(none)", "")]

    # ---------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="main"):
            with Horizontal(classes="row"):
                yield Static("", id="conn")
                yield Button("Reconnect", id="reconnect", variant="warning")
                yield Static("— ", id="live")
            yield Static("", id="conn-detail")
            with Vertical(id="config"):
                with Horizontal(classes="row"):
                    yield Label("Detection wavelength (nm)", id="wl-label")
                    yield Input("", id="wavelength", type="integer")
                    yield Button("Set", id="set-wl")
                    yield Button("Zero meter", id="zero", variant="primary")
                    yield Static("", id="wl-state")
                    yield Static("", id="wl-range")
                with Horizontal(classes="row"):
                    yield Label("Note (saved in file header)", id="note-label")
                    yield Input("", id="note", placeholder="e.g. sample, objective, who is measuring")
                with TabbedContent(id="modes"):
                    for key, spec in MODES.items():
                        with TabPane(spec.title, id=key):
                            yield Static(spec.description, classes="estimate")
                            defaults = spec.settings_cls()
                            for f in fields(defaults):
                                md = f.metadata
                                if md["kind"] == "bool":
                                    yield Checkbox(md["label"], getattr(defaults, f.name),
                                                   id=_wid(key, f.name))
                                else:
                                    with Horizontal(classes="frow"):
                                        yield Label(md["label"], classes="flabel")
                                        yield Input(f"{getattr(defaults, f.name):g}",
                                                    type="number", id=_wid(key, f.name),
                                                    classes="finput")
                                        yield Label(md["unit"], classes="funit")
                            yield Static("", id=f"{key}__estimate", classes="estimate")
                    if self.config_path or self.sequences:
                        with TabPane("Sequence", id="sequence"):
                            with Horizontal(classes="frow"):
                                yield Label("Sequence", classes="flabel")
                                yield Select(self._seq_options(), allow_blank=False,
                                             value=self._seq_name, id="seq-select", compact=True)
                                yield Button("Reload sequences", id="seq-reload")
                            yield Static(self._sequence_text(), id="sequence__info",
                                         classes="estimate")
                with Collapsible(title="Output & run info", collapsed=True):
                    with Horizontal(classes="frow"):
                        yield Label("Light source name (blank = wavelength)", classes="flabel")
                        yield Input("", id="light-source", classes="finput")
                    with Horizontal(classes="frow"):
                        yield Label("Power meter name", classes="flabel")
                        yield Input(self.meter.name.split(" ")[0], id="meter-name",
                                    classes="finput")
                    with Horizontal(classes="frow"):
                        yield Label("Measuring location", classes="flabel")
                        yield Input("OBJECTIVE_FOCAL", id="location", classes="finput")
                    with Horizontal(classes="frow"):
                        yield Label("Output folder", classes="flabel")
                        yield Input(self.output_dir, id="out-dir", classes="finput")
            with Horizontal(classes="row"):
                yield Button("Start", id="start", variant="success")
                yield Button("Stop", id="stop", variant="error", disabled=True)
                yield Button("Continue ▶", id="continue", variant="primary")
                yield Button("Reset defaults", id="reset")
            yield Static("", id="banner")
            yield Static("Idle", id="status")
            yield ProgressBar(total=100, show_eta=False, id="progress")
            with Horizontal(id="results"):
                yield PlotextPlot(id="plot")
                yield Static("", id="stats")
        yield Footer()

    # ----------------------------------------------------------------- start
    def _sequence_text(self) -> Text:
        cfg = self.sequence
        if cfg is None:
            return Text("No sequences for this computer in the config file.")
        t = Text()
        if cfg.description:
            t.append(cfg.description + "\n\n")
        t.append("Runs a macro-driven list of lasers. ", style="")
        t.append("Zero the meter first (laser blocked), press Start, then start the "
                 f"macro{f' “{cfg.macro}”' if cfg.macro else ''}.\n"
                 "The meter wavelength is switched at each drop to 0 %. If the macro and this list "
                 "get out of step the sequence stops.\n\n")
        for n, lz in enumerate(cfg.lasers, 1):
            what = (f"linearity {lz.step_pct:g} % steps × {lz.dwell_s:g} s" if lz.kind == "linearity"
                    else f"stability {lz.set_point_pct:g} % for {lz.duration_s:g} s")
            t.append(f"  {n}. {lz.wavelength_nm} nm  {what}\n")
        t.append(f"\n{len(cfg.lasers)} lasers · about {format_hms(cfg.expected_total_s)} "
                 f"(0 % lead-in {cfg.dark_dwell_s:g} s per laser)", style="dim")
        if cfg.output_dir:
            t.append(f"\nFiles go to {cfg.output_dir} (set in the config file; the Output folder "
                     "field is not used for sequences)", style="dim")
        return t

    def _refresh_sequence_ui(self) -> None:
        """Bring the Sequence tab in line with ``self.sequences`` (shown only if there are any)."""
        if not (self.config_path or self.sequences):
            return
        if self.sequences and not any(c.name == self._seq_name for c in self.sequences):
            self._seq_name = self.sequences[0].name
        sel = self.query_one("#seq-select", Select)
        sel.set_options(self._seq_options())
        sel.value = self._seq_name if self.sequences else ""
        self.query_one("#sequence__info", Static).update(self._sequence_text())
        tabs = self.query_one("#modes", TabbedContent)
        if self.sequences:
            tabs.show_tab("sequence")
        else:
            if tabs.active == "sequence":
                tabs.active = "short"
            tabs.hide_tab("sequence")

    def on_select_changed(self, ev: Select.Changed) -> None:
        if ev.select.id == "seq-select" and isinstance(ev.value, str):
            self._seq_name = ev.value
            self.query_one("#sequence__info", Static).update(self._sequence_text())

    def action_reload_sequences(self) -> None:
        if self._acquiring:
            self.notify("Stop the run before reloading the sequences", severity="warning")
            return
        if not self.config_path:
            self.notify("No sequence config file", severity="error")
            return
        try:
            seqs = load_sequences(self.config_path, self.system_name)
        except ConfigError as e:
            log.error("sequence reload failed: %s", e)
            self.notify(f"Sequences NOT reloaded (keeping the previous ones): {e}",
                        severity="error", timeout=30)
            return
        self.sequences = seqs
        self.sequence_error = None
        log.info("sequences reloaded from %s: %s", self.config_path, [c.name for c in seqs])
        self._refresh_sequence_ui()
        if seqs:
            self.notify(f"Reloaded {len(seqs)} sequence(s) from {self.config_path}")
        else:
            self.notify(f"{self.config_path} has no section for '{self.system_name}'",
                        severity="warning")

    def on_mount(self) -> None:
        self._refresh_sequence_ui()
        if self.sequence_error:
            log.error("sequence config: %s", self.sequence_error)
            self.notify(f"Sequence config ignored: {self.sequence_error}", severity="error",
                        timeout=30)
        self.sub_title = computer_name() + (
            " · simulated meter" if isinstance(self.meter, SimulatedMeter) else "")
        self.run_worker(self._monitor_loop, thread=True, group="monitor", exclusive=True)
        for key in MODES:
            self._update_estimate(key)
        self._draw_plot()
        self.action_reconnect()

    def on_unmount(self) -> None:
        log.info("laserpower exiting")
        self._quit.set()
        if self._acq:
            self._acq.stop()
        if self._seq:
            self._seq.stop()

    def _handle_exception(self, error: Exception) -> None:
        log.critical("unhandled exception in app", exc_info=error)
        super()._handle_exception(error)

    def _ui(self, fn, *args) -> None:
        """Run ``fn`` on the UI thread from a worker thread."""
        def guarded() -> None:
            try:
                fn(*args)
            except NoMatches:  # widgets already torn down at shutdown
                if not self._quit.is_set() and self.is_running:
                    raise

        try:
            self.call_from_thread(guarded)
        except RuntimeError:  # app is shutting down
            pass

    # ------------------------------------------------------------ connection
    def _set_conn(self, state: str, detail: str = "") -> None:
        conn = self.query_one("#conn", Static)
        det = self.query_one("#conn-detail", Static)
        det.styles.display = "none"
        if state == "connected":
            conn.update(Text.assemble(("● ", "green"), f"Connected  {self.meter.describe()}"))
        elif state == "connecting":
            conn.update(Text.assemble(("● ", "yellow"), "Connecting…"))
        else:
            conn.update(Text.assemble(("● ", "red"), "Disconnected"))
            if detail:  # full, wrapped message on its own line (the status line would truncate it)
                where = f"\n(Log file: {self.log_path})" if self.log_path else ""
                det.update(detail + where)
                det.styles.display = "block"
            self.query_one("#live", Static).update("— ")
        self.refresh_bindings()
        self._refresh_wl_state()

    def action_reconnect(self) -> None:
        if self._acquiring:
            self.notify("Stop the run before reconnecting", severity="warning")
        elif not self._connecting:
            self._connect_worker()

    @work(thread=True, group="connect", exclusive=True)
    def _connect_worker(self) -> None:
        self._connecting = True
        self._ui(self._set_conn, "connecting")
        try:
            self.meter.disconnect()
            self.meter.connect()
            info = self.meter.get_wavelength()
        except Exception as e:  # MeterError, or anything unexpected from a driver
            self._connecting = False
            if isinstance(e, MeterError):
                log.error("connect failed: %s", e)
            else:
                log.exception("connect failed (unexpected error)")
            self._ui(self._set_conn, "disconnected", str(e) or type(e).__name__)
            return
        self._connecting = False
        self._ui(self._on_connected, info)

    def _on_connected(self, info) -> None:
        self._set_conn("connected")
        name_in = self.query_one("#meter-name", Input)
        new_name = self.meter.name.split(" ")[0]
        if name_in.value == self._meter_name_default:  # user hasn't edited it
            name_in.value = self._meter_name_default = new_name
        log.info("connected: %s; wavelength %d nm (range %d-%d)", self.meter.describe(),
                 info.set_nm, info.min_nm, info.max_nm)
        self._wavelength = info.set_nm
        self.query_one("#wavelength", Input).value = str(info.set_nm)
        self.query_one("#wl-range", Static).update(
            f"(range {info.min_nm}–{info.max_nm} nm)")
        self._refresh_wl_state()
        self.notify(f"Connected to {self.meter.describe()}")

    def _connection_lost(self, why: str) -> None:
        log.error("connection lost: %s", why)
        self.meter.mark_lost()
        self._set_conn("disconnected", why + " — press Reconnect (Ctrl+R)")

    def _monitor_loop(self) -> None:
        """Idle-time live reading; also notices a meter that stopped producing data."""
        last_data: float | None = None
        while not self._quit.wait(POLL_INTERVAL_S):
            if (self._acquiring or self._connecting or self._zeroing
                    or not self.meter.connected):
                last_data = None
                continue
            try:
                samples = self.meter.read()
            except MeterError as e:
                last_data = None
                self._ui(self._connection_lost, str(e))
                continue
            now = time.monotonic()
            last_data = now if last_data is None or samples else last_data
            if samples:
                self._ui(self._show_live, samples[-1])
            elif now - last_data > STALL_TIMEOUT_S:
                last_data = None
                self._ui(self._connection_lost, "No data from meter")

    def _show_live(self, w: float) -> None:
        self.query_one("#live", Static).update(format_power(w))

    # ------------------------------------------------------------ wavelength
    def _wavelength_pending(self) -> bool:
        """True if the box holds a value that has not been sent to the meter."""
        if not self.meter.connected or self._wavelength is None:
            return False
        try:
            return int(self.query_one("#wavelength", Input).value) != self._wavelength
        except ValueError:
            return True

    def _refresh_wl_state(self) -> None:
        inp = self.query_one("#wavelength", Input)
        st = self.query_one("#wl-state", Static)
        pending = self._wavelength_pending()
        inp.set_class(pending, "pending")
        if not self.meter.connected or self._wavelength is None:
            st.update("")
        elif pending:
            st.update(Text("⚠ NOT SENT: press Set", style="bold yellow"))
        else:
            st.update(Text(f"✓ {self._wavelength} nm sent", style="green"))

    @work(thread=True, group="wavelength", exclusive=True)
    def _set_wavelength_worker(self, nm: int) -> None:
        try:
            info = self.meter.set_wavelength(nm)
        except MeterError as e:
            log.error("could not set wavelength: %s", e)
            self._ui(self.notify, f"Could not set wavelength: {e}", "error")
            return
        self._ui(self._wavelength_set, nm, info)

    def _wavelength_set(self, requested: int, info) -> None:
        log.info("wavelength set: requested %d nm, meter now %d nm", requested, info.set_nm)
        self._wavelength = info.set_nm
        self.query_one("#wavelength", Input).value = str(info.set_nm)
        self._refresh_wl_state()
        if info.set_nm != requested:
            self.notify(f"{requested} nm is outside the sensor range "
                        f"({info.min_nm}–{info.max_nm}); meter set to {info.set_nm} nm",
                        severity="warning")
        else:
            self.notify(f"Wavelength set to {info.set_nm} nm")

    # ------------------------------------------------------------- settings
    def _mode(self) -> str:
        return self.query_one("#modes", TabbedContent).active or "short"

    def _read_settings(self, mode: str):
        cls = MODES[mode].settings_cls
        raw = {}
        for f in fields(cls):
            w = self.query_one(f"#{_wid(mode, f.name)}")
            raw[f.name] = w.value
        return parse_settings(cls, raw)

    def _update_estimate(self, mode: str) -> None:
        est = self.query_one(f"#{mode}__estimate", Static)
        try:
            plan = self._read_settings(mode).to_plan()
        except ValueError as e:
            est.update(str(e))
            est.add_class("bad")
            return
        est.remove_class("bad")
        extra = f"  ·  {len(plan)} levels" if len(plan) > 1 else ""
        est.update(f"{plan_readings(plan)} readings  ·  {format_hms(plan_duration_s(plan))} "
                   f"recording time{extra}")

    def on_input_changed(self, ev: Input.Changed) -> None:
        if ev.input.id == "wavelength":
            self._refresh_wl_state()
        if ev.input.id and "__" in ev.input.id:
            self._update_estimate(ev.input.id.split("__")[0])

    def on_checkbox_changed(self, ev: Checkbox.Changed) -> None:
        if ev.checkbox.id and "__" in ev.checkbox.id:
            self._update_estimate(ev.checkbox.id.split("__")[0])

    def _reset_defaults(self, mode: str) -> None:
        if mode not in MODES:
            return
        d = MODES[mode].settings_cls()
        for f in fields(d):
            w = self.query_one(f"#{_wid(mode, f.name)}")
            v = getattr(d, f.name)
            if f.metadata["kind"] == "bool":
                w.value = v
            else:
                w.value = f"{v:g}"

    # -------------------------------------------------------------- buttons
    def on_button_pressed(self, ev: Button.Pressed) -> None:
        bid = ev.button.id
        if bid == "reconnect":
            self.action_reconnect()
        elif bid == "zero":
            self._zero_meter()
        elif bid == "set-wl":
            self._apply_wavelength()
        elif bid == "start":
            self.action_start()
        elif bid == "stop":
            self.action_stop()
        elif bid == "continue":
            if self._acq:
                self._acq.proceed()
            ev.button.styles.display = "none"
            self._set_banner("")
        elif bid == "seq-reload":
            self.action_reload_sequences()
        elif bid == "reset":
            self._reset_defaults(self._mode())

    def on_input_submitted(self, ev: Input.Submitted) -> None:
        if ev.input.id == "wavelength":
            self._apply_wavelength()

    def _zero_meter(self) -> None:
        if not self.meter.connected or self._acquiring or self._zeroing:
            self.notify("Meter must be connected and idle to zero", severity="error")
            return
        self.query_one("#zero", Button).disabled = True
        self.query_one("#status", Static).update(
            "Zeroing meter… keep the laser blocked / off")
        self._zero_worker()

    @work(thread=True, group="zero", exclusive=True)
    def _zero_worker(self) -> None:
        self._zeroing = True
        try:
            self.meter.zero()
            err = None
        except MeterError as e:
            err = str(e)
        finally:
            self._zeroing = False
        self._ui(self._zero_done, err)

    def _zero_done(self, err: str | None) -> None:
        log.info("zero meter: %s", f"FAILED: {err}" if err else "ok")
        self.query_one("#zero", Button).disabled = self._acquiring
        st = self.query_one("#status", Static)
        if err:
            st.update(f"Zeroing failed: {err}")
            self.notify(err, severity="error")
            if not self.meter.connected:
                self._connection_lost(err)
        else:
            st.update("Meter zeroed")
            self.notify("Meter zeroed")

    def _apply_wavelength(self) -> None:
        if not self.meter.connected:
            self.notify("Meter is not connected", severity="error")
            return
        try:
            nm = int(self.query_one("#wavelength", Input).value)
            if nm <= 0:
                raise ValueError
        except ValueError:
            self.notify("Enter a wavelength in nm", severity="error")
            return
        self._set_wavelength_worker(nm)

    def check_action(self, action: str, parameters) -> bool | None:
        if action == "sim_unplug":
            return isinstance(self.meter, SimulatedMeter)
        if action == "reload_sequences":
            has_file = bool(self.config_path) and Path(self.config_path).exists()
            return (bool(self.sequences) or has_file) and not self._acquiring
        if action == "start":
            return not self._acquiring
        if action == "stop":
            return self._acquiring
        return True

    def action_sim_unplug(self) -> None:
        if isinstance(self.meter, SimulatedMeter):
            if self.meter.plugged:
                self.meter.unplug()
                self.notify("Simulated meter unplugged")
            else:
                self.meter.replug()
                self.notify("Simulated meter replugged — press Reconnect")

    # ------------------------------------------------------------------ run
    def _set_banner(self, text: str, prompt: bool = False) -> None:
        b = self.query_one("#banner", Static)
        b.update(text)
        b.set_class(prompt, "prompt")

    def _set_running(self, running: bool) -> None:
        self._acquiring = running
        self.query_one("#config").disabled = running
        self.query_one("#reset").disabled = running
        self.query_one("#reconnect").disabled = running
        self.query_one("#zero").disabled = running
        self.query_one("#start").disabled = running
        self.query_one("#stop").disabled = not running
        self.refresh_bindings()

    def action_start(self) -> None:
        if self._acquiring:
            return
        if not self.meter.connected:
            self.notify("Meter is not connected — press Reconnect (Ctrl+R)", severity="error")
            return
        mode = self._mode()
        if mode == "sequence":
            self._start_sequence()
            return
        if self._wavelength_pending():
            self.notify("The wavelength in the box has not been sent to the meter. "
                        "Press Set (or Enter in the box) first.", severity="error", timeout=10)
            self.query_one("#set-wl", Button).focus()
            return
        try:
            settings = self._read_settings(mode)
            plan = settings.to_plan()
        except ValueError as e:
            self.notify(str(e), severity="error")
            return
        light = self.query_one("#wavelength", Input).value.strip() or str(self._wavelength)
        info = RunInfo(light, self.query_one("#meter-name", Input).value.strip() or self.meter.name.split(" ")[0],
                       self.query_one("#location", Input).value.strip() or "OBJECTIVE_FOCAL",
                       int(self._wavelength or 0), computer_name(),
                       self.query_one("#note", Input).value.strip())
        out_dir = self.query_one("#out-dir", Input).value.strip() or "data"
        log.info("run start: mode=%s settings=%s info=%s out_dir=%s", mode, settings, info, out_dir)
        self._run_mode = mode
        self._run_settings = settings
        self._readings = []
        self._auto = None
        self._acq = Acquisition(
            self.meter, plan, self.clock,
            on_live=lambda w: self._ui(self._show_live, w),
            on_reading=self._on_reading_thread,
            on_progress=lambda d, t: self._ui(self._progress, d, t),
            on_prompt=lambda i, n, seg: self._ui(self._prompt, i, n, seg),
            on_segment_start=lambda i, n, seg: self._ui(self._segment_started, i, n, seg),
        )
        self._recorder: CsvRecorder | None = None
        self._set_running(True)
        self.query_one("#progress", ProgressBar).update(progress=0)
        self._set_banner("")
        self.query_one("#status", Static).update(f"Starting {MODES[mode].title}…")
        self._draw_plot()
        self.query_one("#stats", Static).update("")
        self._run_worker(mode, info, Path(out_dir), settings)

    @work(thread=True, group="acq", exclusive=True)
    def _run_worker(self, mode: str, info: RunInfo, out_dir: Path, settings=None) -> None:
        acq = self._acq
        assert acq is not None
        try:
            self._recorder = CsvRecorder(out_dir, MODES[mode].file_prefix, info,
                                         self.clock.epoch())
        except OSError as e:
            self._ui(self._run_finished, None, None, f"Cannot write to {out_dir}: {e}")
            return
        result = acq.run()
        path = None
        try:
            path = self._recorder.close(result.completed)
        except OSError:
            pass
        auto = tagged_path = auto_err = None
        if MODES[mode].post_analysis:
            if not result.completed:
                auto_err = "Run did not complete: levels not tagged (raw data kept)"
            else:
                try:
                    auto = analyse(result.last_samples, settings.levels(), settings.dwell_s,
                                   settings.trim_before_s, settings.trim_after_s, settings.avg_s,
                                   start_epoch=result.last_start_epoch)
                    rec = CsvRecorder(out_dir, "autolinearity", info, result.last_start_epoch)
                    for r in auto.readings:
                        rec.add(r)
                    tagged_path = rec.close(True)
                except (ValueError, OSError) as e:
                    log.error("auto linearity analysis failed: %s", e)
                    auto_err = f"Could not tag levels: {e} (raw data kept)"
        self._ui(self._run_finished, result, path, None, auto, tagged_path, auto_err)

    # --- sequence runs
    def _start_sequence(self) -> None:
        cfg = self.sequence
        if cfg is None:
            self.notify("No sequence selected", severity="error")
            return
        meter_name = (self.query_one("#meter-name", Input).value.strip()
                      or self.meter.name.split(" ")[0])
        location = self.query_one("#location", Input).value.strip() or "OBJECTIVE_FOCAL"
        note = self.query_one("#note", Input).value.strip()
        out_dir = Path(os.path.expanduser(cfg.output_dir) if cfg.output_dir
                       else self.query_one("#out-dir", Input).value.strip() or "data")
        comp = computer_name()

        def info_for(lz) -> RunInfo:
            return RunInfo(str(lz.wavelength_nm), meter_name, location, lz.wavelength_nm, comp, note)

        log.info("sequence start: %s lasers=%s out_dir=%s", cfg.label,
                 [lz.wavelength_nm for lz in cfg.lasers], out_dir)
        self._run_mode = "sequence"
        self._readings, self._auto = [], None
        self._seq_blocks, self._seq_sections, self._seq_current = [], [], 0
        self._seq = SequenceRun(
            self.meter, cfg, self.clock, out_dir, info_for,
            on_live=lambda w: self._ui(self._show_live, w),
            on_reading=lambda r: self._ui(self._reading, r),
            on_progress=lambda d, t: self._ui(self._progress, d, t),
            on_status=lambda text: self._ui(self._seq_status, text),
            on_block=lambda b: self._ui(self._seq_block_done, b),
            on_wavelength=lambda nm: self._ui(self._wavelength_from_run, nm),
            on_section=lambda t, nm: self._ui(self._seq_section, t, nm),
        )
        self._set_running(True)
        self.query_one("#progress", ProgressBar).update(progress=0)
        self._set_banner("")
        self.query_one("#status", Static).update("Starting sequence…")
        self._draw_plot()
        self._draw_stats()
        if isinstance(self.meter, SimulatedMeter):  # stand in for the microscope macro
            steps = []
            for lz in cfg.lasers:
                steps.append((0.0, cfg.dark_dwell_s))
                steps += [(p / 100, lz.dwell_s if lz.kind == "linearity" else lz.duration_s)
                          for p in lz.levels_pct()]
            steps.append((0.0, cfg.dark_dwell_s))
            self.meter.run_script(steps, delay_s=5.0)
        self._sequence_worker()

    @work(thread=True, group="acq", exclusive=True)
    def _sequence_worker(self) -> None:
        run = self._seq
        assert run is not None
        try:
            result = run.run()
        except Exception as e:  # keep the UI usable whatever happens
            log.exception("sequence crashed")
            result = run.result
            result.error, result.completed = f"Internal error: {e}", False
        self._ui(self._sequence_finished, result)

    def _seq_status(self, text: str) -> None:
        self.query_one("#status", Static).update(f"Sequence: {text}")
        for k, lz in enumerate(self.sequence.lasers):  # type: ignore[union-attr]
            if text.startswith(lz.title):
                self._seq_current = k
        self._draw_stats()

    def _seq_section(self, t_s: float, nm: int) -> None:
        self._seq_sections.append((t_s, nm))
        self._draw_plot()

    def _wavelength_from_run(self, nm: int) -> None:
        self._wavelength = nm
        self.query_one("#wavelength", Input).value = str(nm)
        self._refresh_wl_state()

    def _seq_block_done(self, blk: BlockResult) -> None:
        self._seq_blocks = [b for b in self._seq_blocks if b.index != blk.index] + [blk]
        self._draw_stats()

    def _sequence_finished(self, res) -> None:
        log.info("sequence end: completed=%s error=%s lasers saved=%d", res.completed, res.error,
                 sum(1 for b in res.blocks if b.path))
        self._set_running(False)
        self._seq_blocks = list(res.blocks)
        saved = [b for b in res.blocks if b.path]
        where = f"{len(saved)} file(s) saved" + (f" in {saved[0].path.parent}" if saved else "")
        st = self.query_one("#status", Static)
        bar = self.query_one("#progress", ProgressBar)
        if res.completed:
            bar.update(progress=100)
            st.update(f"Sequence finished: {where}.")
            self._set_banner("")
            self.notify(f"Sequence complete. {where}.", timeout=15)
            for b in res.blocks:
                for w in (b.auto.warnings if b.auto else []):
                    self.notify(f"{b.laser.title}: {w}", severity="warning", timeout=20)
        elif res.out_of_step:
            msg = (f"SEQUENCE STOPPED: {res.error}\nThe meter and the macro are probably out "
                   f"of step; readings after this point would be wrong. {where}.")
            self._set_banner(msg, prompt=True)
            st.update("Sequence stopped: macro and meter out of step")
            self.notify(msg, severity="error", timeout=60)
        elif res.error:
            st.update(f"Meter error: {res.error}. {where}.")
            self.notify(f"Meter error: {res.error}", severity="error", timeout=30)
            self._connection_lost(res.error)
        else:
            st.update(f"Sequence stopped by user. {where}.")
            self.notify(f"Sequence stopped. {where}.", severity="warning")
        if res.overruns:
            self.notify(f"Meter queue overran {res.overruns}× — some samples may be missing",
                        severity="warning", timeout=15)
        self._seq = None
        self._seq_current = -1
        self._draw_stats()

    def _on_reading_thread(self, r: Reading) -> None:
        if self._recorder:
            self._recorder.add(r)
        self._ui(self._reading, r)

    def action_stop(self) -> None:
        if self._seq and self._acquiring:
            self._seq.stop()
            self.query_one("#status", Static).update("Stopping…")
        elif self._acq and self._acquiring:
            self._acq.stop()
            self.query_one("#status", Static).update("Stopping…")

    # --- UI-thread callbacks from the run
    def _segment_started(self, i: int, n: int, seg) -> None:
        self._set_banner("")
        self.query_one("#continue", Button).styles.display = "none"
        label = f"level {seg.label} ({i + 1}/{n})" if n > 1 else "recording"
        self.query_one("#status", Static).update(f"Running {MODES[self._run_mode].title}: {label}")
        if isinstance(self.meter, SimulatedMeter) and seg.set_point == seg.set_point:
            self.meter.set_level(seg.set_point)
        elif isinstance(self.meter, SimulatedMeter) and MODES[self._run_mode].post_analysis:
            s = self._run_settings
            self.meter.run_macro([lv / 100 for lv in s.levels()], s.dwell_s, delay_s=5.0)

    def _prompt(self, i: int, n: int, seg) -> None:
        self._set_banner(f"Set the laser to {seg.label}  (level {i + 1}/{n}), "
                         f"then press Continue", prompt=True)
        self.query_one("#status", Static).update("Waiting for operator…")
        btn = self.query_one("#continue", Button)
        btn.styles.display = "block"
        btn.focus()
        if isinstance(self.meter, SimulatedMeter):
            self.meter.set_level(seg.set_point)

    def _progress(self, done: float, total: float) -> None:
        self.query_one("#progress", ProgressBar).update(progress=100 * done / total if total else 0)
        st = self.query_one("#status", Static)
        base = str(st.render()).split("  ·")[0]
        st.update(f"{base}  ·  {format_hms(done)} / {format_hms(total)}")

    def _reading(self, r: Reading) -> None:
        self._readings.append(r)
        self._draw_plot()
        self._draw_stats()

    def _draw_plot(self) -> None:
        plot = self.query_one("#plot", PlotextPlot)
        plt = plot.plt
        plt.clear_figure()
        plt.theme("dark")
        rs = self._readings
        if self._run_mode == "autolin" and self._auto:
            plt.title("Auto linearity (tagged)")
            plt.xlabel("Laser level (%)")
            plt.ylabel("Mean power (mW)")
            plt.plot([p.level_pct for p in self._auto.plateaus if p.n_readings],
                     [p.mean_w * 1e3 for p in self._auto.plateaus if p.n_readings], marker="dot")
        elif self._run_mode == "sequence":
            plt.title("Sequence: power vs time (labels = meter wavelength)")
            plt.xlabel("Time (s)")
            plt.ylabel("Power (mW)")
            if rs:
                ys = [r.power_w * 1e3 for r in rs]
                plt.plot([r.t_s for r in rs], ys, marker="braille")
                top = max(ys)
                for t_s, nm in self._seq_sections:
                    plt.vline(t_s, "gray")
                    plt.text(f" {nm}", t_s, top, color="yellow", alignment="left")
        elif self._run_mode == "linearity":
            st = linearity_stats(rs)
            plt.title("Linearity")
            plt.xlabel("Laser level (%)")
            plt.ylabel("Mean power (mW)")
            if st:
                plt.plot([r[0] for r in st["rows"]], [r[1] * 1e3 for r in st["rows"]],
                         marker="dot")
        else:
            plt.title(MODES[self._run_mode].title)
            plt.xlabel("Time (s)")
            plt.ylabel("Power (mW)")
            if rs:
                plt.plot([r.t_s for r in rs], [r.power_w * 1e3 for r in rs], marker="braille")
        plot.refresh()

    def _stats_table(self):
        rs = self._readings
        if self._run_mode == "sequence" and self.sequence:
            t = Table(box=None, pad_edge=False, show_header=True)
            for c in ("nm", "", "Result", "Dark µW"):
                t.add_column(c, justify="right" if c != "" else "left")
            by_idx = {b.index: b for b in self._seq_blocks}
            for k, lz in enumerate(self.sequence.lasers):
                b = by_idx.get(k)
                if b and b.error:
                    mark, res, dark = "✗", "rejected", ""
                elif b and b.auto:
                    a = b.auto
                    mark = "✓"
                    dark = f"{a.plateaus[0].mean_w * 1e6:.2f}" if a.plateaus[0].n_readings else ""
                    if lz.kind == "linearity":
                        res = f"R² {a.r2:.4f}" if a.r2 == a.r2 else "–"
                    else:
                        p = a.plateaus[1]
                        res = (f"{format_power(p.mean_w)} ±{100 * p.sd_w / p.mean_w:.2f}%"
                               if p.n_readings and p.mean_w else "–")
                elif k == self._seq_current and self._acquiring:
                    mark, res, dark = "▶", "running", ""
                else:
                    mark, res, dark = "·", "", ""
                t.add_row(str(lz.wavelength_nm), mark, res, dark)
            blocks = sorted(self._seq_blocks, key=lambda b: b.index)
            z0 = blocks[0].auto.zero_start_w if blocks and blocks[0].auto else None
            z1 = (blocks[-1].auto.zero_end_w if blocks and blocks[-1].auto
                  and blocks[-1].index == len(self.sequence.lasers) - 1 else None)
            lines = []
            if z0 is not None:
                lines.append(f"\n0 % baseline at start {format_power(z0)}")
            if z0 is not None and z1 is not None:
                lines.append(f"0 % at end {format_power(z1)}\nChange {format_power(z1 - z0)}")
            return (t, Text("\n".join(lines)))
        if self._run_mode == "autolin":
            a = self._auto
            if not a:
                return ""
            t = Table(box=None, pad_edge=False, show_header=True)
            for c in ("Level %", "Mean mW", "SD %", "n"):
                t.add_column(c, justify="right")
            for p in a.plateaus:
                t.add_row(f"{p.level_pct:g}", f"{p.mean_w * 1e3:.4f}",
                          f"{100 * p.sd_w / p.mean_w:.2f}" if p.mean_w > 1e-4 else "–",
                          str(p.n_readings))
            lines = []
            top = max((p.mean_w for p in a.plateaus if p.n_readings), default=0.0)
            if a.drift_w is not None:
                lines.append(f"\n0 % start {format_power(a.zero_start_w)}, end "
                             f"{format_power(a.zero_end_w)}\nChange {format_power(a.drift_w)}"
                             + (f" ({100 * a.drift_w / top:+.3f} % of max)" if top else ""))
            if a.r2 == a.r2:
                lines.append(f"Linear fit R² = {a.r2:.5f}\nMax deviation = "
                             f"{a.max_dev_pct:.2f} % of max")
            if a.warnings:
                lines.append(f"⚠ {len(a.warnings)} warning(s)")
            return (t, Text("\n".join(lines)))
        if self._run_mode == "linearity":
            st = linearity_stats(rs)
            if not st:
                return ""
            t = Table(box=None, pad_edge=False, show_header=True)
            for c in ("Level %", "Mean mW", "SD %", "n"):
                t.add_column(c, justify="right")
            for lv, m, sd, n in st["rows"]:
                t.add_row(f"{lv:g}", f"{m * 1e3:.4f}", f"{100 * sd / m:.2f}" if m else "–", str(n))
            fit = ""
            if st["r2"] == st["r2"]:
                fit = f"\nLinear fit R² = {st['r2']:.5f}\nMax deviation = {st['max_dev_pct']:.2f} % of max"
            return Text.assemble("Per-level summary\n", ""), t, Text(fit)
        st = stability_stats(rs)
        if not st:
            return ""
        t = Table(box=None, pad_edge=False, show_header=False)
        t.add_column(); t.add_column(justify="right")
        t.add_row("Readings", str(st["n"]))
        t.add_row("Mean", format_power(st["mean_w"]))
        t.add_row("Std dev", f"{format_power(st['sd_w'])} ({st['cv_pct']:.3f} %)")
        t.add_row("Min", format_power(st["min_w"]))
        t.add_row("Max", format_power(st["max_w"]))
        t.add_row("Max − min", f"{format_power(st['max_w'] - st['min_w'])} "
                            f"({st['range_pct']:.2f} % of mean)")
        if st["drift_pct_per_h"] == st["drift_pct_per_h"]:
            t.add_row("Trend (fit)", f"{st['drift_pct_per_h']:+.2f} %/h")
        return (t,)

    def _draw_stats(self) -> None:
        from rich.console import Group
        content = self._stats_table()
        self.query_one("#stats", Static).update(Group(*content) if content else "")

    def _run_finished(self, result, path, error: str | None, auto=None, tagged_path=None,
                      auto_err: str | None = None) -> None:
        if error:
            log.error("run failed to start: %s", error)
        else:
            log.info("run end: completed=%s readings=%d error=%s overruns=%d file=%s",
                     result.completed, len(result.readings), result.error, result.overruns, path)
        self._set_running(False)
        self._set_banner("")
        self.query_one("#continue", Button).styles.display = "none"
        st = self.query_one("#status", Static)
        bar = self.query_one("#progress", ProgressBar)
        if error:
            st.update(error)
            self.notify(error, severity="error")
        else:
            n = len(result.readings)
            where = f" Saved {path}" if path else " (could not save file!)"
            if result.completed:
                bar.update(progress=100)
                st.update(f"Finished: {n} readings.{where}")
                self.notify(f"Run complete.{where}")
            elif result.error:
                st.update(f"Meter error: {result.error}. {n} readings kept.{where}")
                self.notify(f"Meter error: {result.error}. Partial data saved.",
                            severity="error", timeout=15)
                self._connection_lost(result.error)
            else:
                st.update(f"Stopped: {n} readings.{where}")
                self.notify(f"Run stopped.{where}", severity="warning")
            if result.overruns:
                self.notify(f"Meter queue overran {result.overruns}× — some samples may be "
                            f"missing", severity="warning", timeout=15)
        if auto:
            self._auto, self._readings = auto, auto.readings
            log.info("auto linearity: %d plateaus, %d readings, zero start/end %s/%s W, "
                     "warnings=%s, file=%s", len(auto.plateaus), len(auto.readings),
                     auto.zero_start_w, auto.zero_end_w, auto.warnings, tagged_path)
            st.update(f"Finished: {len(auto.readings)} tagged readings. Saved {tagged_path} "
                      f"(raw: {path})")
            self.notify(f"Levels tagged.\nSaved {tagged_path}")
            for w in auto.warnings:
                self.notify(w, severity="warning", timeout=20)
            self._draw_plot()
            self._draw_stats()
        elif auto_err:
            self.notify(auto_err, severity="warning", timeout=20)
        if RESET_AFTER_RUN:
            self._reset_defaults(self._run_mode)
        self._acq = None
