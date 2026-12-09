# laserpower

Textual TUI for measuring laser power with a Coherent FieldMaxII meter.

## Run

Windows (hardware): install the vendor wrapper, then this package:

    pip install -e C:\path\to\pyFieldMaxII
    pip install -e .
    laserpower [--dll PATH_TO_FieldMax2Lib.dll] [--output-dir data]

Thorlabs PM100-series consoles (PM100D2, PM100A, ...) with photodiode heads (S170C, S121C, ...): install the Thorlabs Optical Power Monitor software (provides
`TLPMX_64.dll` and the VISA drivers), then

    laserpower --meter thorlabs [--dll PATH_TO_TLPMX_64.dll] [--resource USB0::...::INSTR]

Newer consoles (PM100D2/D3) run at 10 Hz from the meter queue; the PM100A/PM100D/PM100USB have no queue, so a background thread polls `MEAS:POW?` at 10 Hz (averaging count auto-tuned at connect). Auto-range is on, W units, and is
read through its measurement queue in the same way as the FieldMaxII. Zeroing needs the sensor
fully covered. The detection wavelength range shown comes from the sensor head (S170C: 350-1100 nm).

Anywhere (no hardware, e.g. Mac): `laserpower --simulate [--sim-speed 20]`
(`--sim-speed` compresses time so a 30 min run takes ~90 s; `Ctrl+U` simulates unplug/replug).

Zero the meter (background light offset) with the **Zero meter** button next to the wavelength; block the laser first. It is disabled during runs.

Keys: `Ctrl+R` reconnect, `Ctrl+S` start, `Esc` stop, `Ctrl+Q` quit.

## Modes (defaults editable per run, restored after each run)

| Mode | Default |
|---|---|
| Short-term stability | a reading every 1 s for 300 s |
| Long-term stability | a reading every 30 s for 1800 s |
| Linearity | 10 %→100 % in 10 % steps, 30 s per level, 1 s averages; pauses for you to set the laser |

## Output

One CSV per run in `data/` named `<mode>-<computer>-<wavelength>nm-<timestamp>.csv`. The header starts with `#computer_name` and `#notes` (the Note field), then the same layout as the dev notebook (`power_mw`, `power_set_point` as a
0–1 fraction, `integration_time_seconds`). Rows are written as they arrive; aborted or failed runs
are kept as `*-partial.csv`.

## Tests

    pip install -e ".[dev]" && pytest
