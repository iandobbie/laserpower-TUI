# laserpower

A text user interface (TUI, built with [Textual](https://textual.textualize.io/)) for measuring
laser power at a microscope with a USB power meter. It records short-term stability,
long-term stability and linearity runs and saves each run as a CSV
file. The app has been entirely coded by Claude.

## Supported meters

| Meter | Status |
|---|---|
| Coherent FieldMaxII | tested |
| Thorlabs PM100A (with S121C head) | tested |
| Thorlabs PM100D, PM100D2, PM100D3, PM100USB (any photodiode head, e.g. S170C) | not tested |

The Coherent and Thorlabs drivers are Windows only. A simulated meter lets you try the
program on any machine (see [Running without hardware](#running-without-hardware)).

## Installation

### 1. Manufacturer software

Each meter needs its driver installed, most easily by installing the manufacturer's software.
The versions used successfully so far:

| Meter | Software | Version |
|---|---|---|
| FieldMaxII | FieldMaxII PC software | 3.3.0.1 |
| Thorlabs | Optical Power Monitor | 7.0.5320.947 |

The Thorlabs software provides `TLPMX_64.dll` and the VISA drivers. The Coherent software
provides `FieldMax2Lib.dll`. These should be found automatically if
installed in the default locations, but if not found the install
locations may have to be provided with the --dll option.

### 2. Python

Install Python (64-bit) and create a virtual environment for these packages, e.g.

    python -m venv venv
    venv\Scripts\activate

### 3. Packages

Clone the laserpower-TUI repository, move to its root directory and install it:

    pip install -e .


For a **Coherent** meter you also need the Python wrapper for its DLL,
[pyFieldMaxII](https://github.com/jscman/pyFieldMaxII). Clone it and, in its main directory:

    pip install -e .

A Thorlabs meter needs no extra Python package, only the DLL from step 1.

## Running

Start the program with

    laserpower

(or `python -m laserpower`). It connects to the meter at start-up. If the meter is
disconnected later, press **Reconnect** (`Ctrl+R`).

### Coherent FieldMaxII (default)

    laserpower [--dll PATH_TO_FieldMax2Lib.dll] [--output-dir data] [--log-dir logs]

### Thorlabs

    laserpower --meter thorlabs [--dll PATH_TO_TLPMX_64.dll] [--resource VISA_NAME] [--output-dir data] [--log-dir logs]

Close the Thorlabs *Optical Power Monitor* application first: while it is running it holds
the meter and laserpower cannot open it.

### Command-line options

| Option | Applies to | Meaning |
|---|---|---|
| `--meter {fieldmax,thorlabs}` | all | Meter type. Default `fieldmax`. |
| `--dll PATH` | FieldMaxII, Thorlabs | Full path of the meter's DLL (`FieldMax2Lib.dll`, or `TLPMX_64.dll` with `--meter thorlabs`). Only needed if the DLL is not in the standard install location. The environment variables `FIELDMAX2LIB_DLL` and `TLPMX_DLL` can be used instead. |
| `--resource NAME` | Thorlabs | The meter's VISA address, e.g. `USB0::0x1313::0x8079::P1000558::INSTR`. Only needed if **several** Thorlabs meters are connected: by default the first one found is used. |
| `--output-dir DIR` | all | Folder for the CSV data files. Default `data`. It can also be changed in the program under *Output & run info*. |
| `--log-dir DIR` | all | Folder for the log file. Default `logs`. |
| `--config FILE` | all | Sequence config file. Default `sequences.toml` in the current folder; it is used only if it has a section for this computer (see *Sequence* below). It can be re-read while running with *Reload sequences*. |
| `--system NAME` | all | Use the config section called `NAME` instead of this computer's name, e.g. to try a sequence with `--simulate`. |
| `--simulate` | none | Use a simulated meter instead of hardware. |
| `--sim-speed N` | with `--simulate` | Run the simulation `N` times faster than real time. |

The log file, `logs/laserpower-YYYY-MM-DD.log`, has a time stamp on every line and records
connection attempts, errors, wavelength changes, zeroing and run starts and ends. Please
include it when reporting a problem.

### Running without hardware

    laserpower --simulate [--sim-speed X]

X is a multiplier for the speed, `--sim-speed 20` makes a 30 minute run take about 90 seconds. In this mode `Ctrl+U`
simulates unplugging and re-plugging the meter.

### Diagnosing a Thorlabs connection problem

    python -m laserpower.probe --dll "C:\Program Files\IVI Foundation\VISA\Win64\Bin\TLPMX_64.dll"

prints what each layer (driver, device discovery, opening the meter, commands) returns.

## Using the program

1. **Wavelength**: enter the detection wavelength in nm and press **Set** (or Enter). The valid
   range comes from the meter and sensor head; values outside it are changed by the meter and
   a warning is shown.
2. **Zero meter**: with the laser blocked, press
   **Zero meter** to remove the background/dark offset. It is disabled while a run is in progress.
3. **Note**: free text that is saved at the top of the data file (sample, objective, who is
   measuring...). It starts blank and keeps its text between runs.
4. Pick a mode tab (see below), edit the settings if needed and press **Start** (`Ctrl+S`).
   **Stop** (`Esc`) ends a run early. Edited settings apply to one run only: they return to the
   defaults when the run ends (**Reset defaults** does the same on demand).
5. During a run the plot and statistics update live, and the data file is written as the run
   goes, so nothing is lost if the run is stopped or the meter disconnects.

Keys: `Ctrl+R` reconnect, `Ctrl+S` start, `Esc` stop, `Ctrl+Q` quit.

Under *Output & run info* you can set the light-source name (default: the wavelength), the
power-meter name, the measuring location and the output folder; these are written to the data file.

## Modes

The meter delivers 10 readings per second. Each value written to the file (a "reading") is the
mean of the 10 Hz samples in a window of *Averaging per reading* seconds, taken once every
*Reading interval*.

| Mode | Default | What it records |
|---|---|---|
| Short-term stability | a reading every 1 s for 300 s (300 readings) | Power at a fixed laser setting. Each reading is a single 0.1 s sample. |
| Long-term stability | a reading every 30 s for 1800 s (60 readings) | As above, over a longer time. |
| Linearity | 10 %→100 % in 10 % steps, 30 s per level, 1 s averages (30 readings per level) | Power against laser intensity. For each level the program asks you to set the laser and press **Continue**, then records for 30 s. Live power is shown while you adjust. |
| Auto linearity | records 12 × 30 s + 10 s = 370 s | For microscopes whose macro steps the laser through 0 %, 10 % … 100 %, 0 % with no operator action. Start this mode, then start the macro. The power steps are found in the recorded data and each reading is tagged with its laser level. |

Settings:

| Setting | Modes | Meaning |
|---|---|---|
| Total duration (s) | stability | Length of the run. |
| Reading interval (s) | stability | Time between readings. |
| Averaging per reading (s) | all | Averaging window for each reading (must not exceed the interval). Default 0.1 s (a single sample) for stability, 1 s for linearity. |
| Laser set point (%) | stability | The laser setting, recorded in the file; it does not control the laser. |
| First level, Last level, Step (%) | linearity | The laser levels to measure. |
| Measure time per level (s) | linearity | How long to record at each level. |
| Pause for laser adjustment before each level | linearity | If ticked, waits for **Continue** before each level. |

**Auto linearity settings:** level step (10 %), time per level (30 s), whether the macro
starts and/or ends with a 0 % level, extra recording time (10 s of slack), time discarded
before and after each power change (2.5 s each: the power change is not instantaneous and the
laser can overshoot), and averaging per reading (1 s). The recording length is
(number of levels × time per level) + extra time, so you can start it and leave it. The program
does not need to know when the macro starts: it splits the trace into exactly as many flat
plateaus as there are levels, so the number and order of levels must match the macro. Warnings
are shown (and logged) if a step is unclear, a level lasts much longer or shorter than expected,
or a 0 % level reads more than 2 % of the maximum. The statistics panel also shows the start and
end 0 % readings and their difference, a check for drift or changed background light.
Two files are written: `autolinearity-raw-...csv` (every 1 s reading, `power_set_point` blank) and
`autolinearity-...csv` (trimmed and tagged readings). If the run is stopped early only the raw file
is written.

Times must be multiples of 0.1 s. The program shows the number of readings and total
recording time for the current settings and rejects invalid values.

The statistics panel shows mean, standard deviation (and as a % of the mean), min, max and
max-min. For runs of 10 minutes or longer it also shows the linear trend in %/hour. For
linearity it shows the mean and standard deviation at each level and a straight-line fit
(R² and the largest deviation as a % of the maximum).

### Sequence (several lasers, driven by a microscope macro)

If `sequences.toml` has a section named after this computer (the Windows computer name, any
case), an extra **Sequence** tab appears. Computers without a section are unaffected. A computer
can have several named sequences (for example a full one and a quick linearity check); you pick
one in the tab. Each lists the laser lines **in the order its macro runs them**:

```toml
[IIC-NIKON-ECL]                  # settings here are shared by all the sequences
dark_dwell_s = 10                # 0 % held before each line and at the end
slack_s = 10                     # timing tolerance
output_dir = "D:/laser power data"  # optional, like --output-dir; also allowed per sequence.
                                 # Used instead of the Output folder field for sequences

[IIC-NIKON-ECL.sequence.full]
description = "All lasers, 10 % steps of 30 s"
macro = "Laser power sequence - full"     # shown before Start; can differ per sequence

[[IIC-NIKON-ECL.sequence.full.laser]]
wavelength_nm = 405
type = "linearity"     # 10, 20 ... 100 %, each dwell_s (default 30 s); or "stability"

[IIC-NIKON-ECL.sequence.quick]
[[IIC-NIKON-ECL.sequence.quick.laser]]
wavelength_nm = 405
step_pct = 20
dwell_s = 15
```

A computer with only one sequence can list `[[NAME.laser]]` directly under its section.

**Reloading:** edit `sequences.toml` while laserpower is running, then press **Reload
sequences** (or Ctrl+L) on the Sequence tab. If the edited file has an error the previous
sequences are kept and the error is shown. It cannot be reloaded during a run.

The macro must hold 0 %, run one line's levels (10 … 100 %), then switch to the next line **at
0 %**, and finish with a last 0 %. Laserpower sets the meter to the first wavelength, and each
time the power drops from the top level to dark it sets the next wavelength. One tagged CSV
(`seq-linearity-…-<nm>nm-….csv`, with the 0 % lead-in included) is saved per line as soon as it
finishes. The live plot is labelled with the wavelength of each section.

To run: zero the meter (laser blocked), choose the **Sequence** tab and a sequence, press
**Start**, then start the matching macro. The sequence **stops** if anything does not match the
file (wrong number of levels, timing off by more than `slack_s`, no light, light after the last
line, a meter error): the meter and the macro are probably out of step, so later readings would
carry the wrong calibration. Lines finished before the problem are kept, and the unverified data
of the line in question is saved as `sequence-partial-…-partial.csv`.

## Output

One CSV file per run in the output folder, named

    <mode>-<computer>-<wavelength>nm-<timestamp>.csv

The header starts with `#computer_name` and `#notes` (the Note field), followed by the light
source, power meter and acquisition date/time, and then one row per reading:
`acquisition_datetime, light_source, power_meter, measuring_location, power_set_point,
power_mw, integration_time_seconds`. `power_set_point` is a fraction (0–1). The file is called
`*-INPROGRESS.csv` while the run is going, and `*-partial.csv` if the run was stopped or failed.

## Notes on the meters

- **FieldMaxII**: samples at 10 Hz; the program reads the meter's buffer every 0.4 s so no
  samples are missed, and empties the buffer at the start of each recording.
- **Thorlabs PM100D2/D3**: same behaviour, using the meter's own measurement queue.
- **Thorlabs PM100A, PM100D, PM100USB**: these have no queue, so the program reads the meter
  10 times a second, using an averaging count chosen at connection so that each reading takes
  about 80 ms. Auto-range is on and units are watts. If the log contains
  `reader fell behind the 10 Hz schedule`, readings were delayed.

## Tests

    pip install -e ".[dev]"
    pytest
