# Parallel `ngspice` PVT & Monte Carlo Simulation Runner

A multi-process SPICE verification and statistical analysis runner for `ngspice` featuring interactive Tkinter GUIs for sweep and measurement configuration, reusable simulation profiles, real-time worker monitoring, live on-disk CSV inspection, and automated SVG report generation.

Built for analog and mixed-signal IC verification across single-library and multi-library PDKs (such as IHP SG13G2, SkyWater SKY130, and GF180MCU), the tool integrates directly into **Xschem** via launcher symbols, parses `**pvt_*` and `**results_plot_*` directives from SPICE netlists, distributes Monte Carlo and corner sweeps across CPU cores, and generates statistical and root-cause failure plots.

---

## Key Features

* **Multi-Library PVT & Parameter Sweeps:** Supports multiple `**pvt_process` lines (forming a Cartesian product across independent device model sections such as MOS, resistor, and capacitor corners), `**pvt_temp`, `**pvt_vdd`, and arbitrary `**pvt_param` variables.
* **Declarative Measurement & Failure Rules (`**results_plot_begin` ... `**results_plot_end`):** Define which output metrics to capture, their display units, and pass/fail threshold rules directly in netlist comments—or override them live in the UI.
* **Automatic `.control` Loop Injection:** Detects `echo results_save_begin` and `echo results_save_end` inside your `.control` block and wraps the simulation into a multi-run `ngspice` batch loop with per-batch random seeding.
* **Interactive Configuration & Profile UI (`PVTConfigEditor`):**
  * Initializes from `saved_configs/<netlist_name>.json` if present, or falls back to the parameters parsed from the netlist.
  * Lets you edit PVT corners, Monte Carlo run counts (`n_mc_runs`), worker counts (`n_workers`), and plot/filter parameters with a **Live Corner Preview**.
  * Includes **Reset to Netlist** to restore the original netlist directives at any time, plus **Save Profile** to store and reload named configurations (`Profile_1.json`, `Profile_2.json`, etc.).
* **Live Worker Monitor & Disk Inspector (`SimulationMonitorUI`):**
  * Displays overall progress alongside per-worker progress bars, failure/skip counts, status, and elapsed time.
  * Lets you stop individual worker tasks or the entire pool mid-run while preserving partial valid CSV results already flushed to disk.
  * Includes a 3-tab **Live Worker Output & Disk Data Inspector** that auto-refreshes every second from disk (`*_results.txt`, `*_ngspice_error.log`, and skip breakdowns).
* **Automated Statistical & Root-Cause SVG Reports:** Exports histograms, per-corner PVT comparisons, pass/fail status charts (`bar` or `pie`), and ranked failure root-cause analysis reports, with a `-s` flag to re-open the latest results without re-running simulations.
---

## Requirements

* **Python 3.10+** (uses standard library modules only: `tkinter`, `multiprocessing`, `subprocess`, `csv`, `json`, `pathlib`, `re`, `itertools`)
* **`ngspice`** installed and accessible in your system `PATH`

> **Linux Note:** On Fedora/Nobara or minimal Debian/Ubuntu installations where `tkinter` is packaged separately, install `python3-tkinter` (`sudo dnf install python3-tkinter` or `sudo apt install python3-tk`).



---

## How to Configure Your Netlist & Usage

You define sweep dimensions, target output metrics, and failure rules directly inside your SPICE netlist. Every setting parsed from the netlist serves as the baseline—you can override any parameter in the UI before running, save your setup as a profile, or click **Reset to Netlist** to revert back to the netlist values.

### 1. PVT & Sweep Parameters (`**pvt_*`)

Add `**pvt_*` comment lines to specify corners and swept variables. Repeating `**pvt_process` on multiple lines creates a Cartesian product across separate PDK model libraries:

```spice
**pvt_process = mos_tt_mismatch, mos_ff_mismatch, mos_ss_mismatch
**pvt_process = res_typ_mismatch, res_wc_mismatch
**pvt_temp    = -40, 27, 125
**pvt_vdd     = 1.1, 1.2, 1.3
**pvt_param cl    = 0.5p, 2.0p
**pvt_param ibias = 4u, 5u

```

### 2. Monte Carlo Runs & Workers (`n_mc_runs` & `n_workers`)

* **`n_mc_runs`:** Target number of valid Monte Carlo runs to collect per PVT corner.
* **`n_workers`:** Maximum number of parallel worker processes (automatically capped at `os.cpu_count()`).

Both values can be set in your initial configuration or adjusted directly in the **Number of Monte Carlo Runs & Workers** section of the UI.

### 3. Parameters to Plot & Failure Conditions (`**results_plot_begin` ... `**results_plot_end`)

List the measurements you want to save, plot, and validate between `**results_plot_begin` and `**results_plot_end`. Each line starts with `**` followed by the parameter name, an optional `[unit]`, and zero or more comma-separated failure conditions:

```spice
**results_plot_begin
**dc_gain
**dc_gain [dB]
**dc_gain,<8
**dc_gain [dB], <8
**dc_gain,<8 [dB]
**phase_margin [deg], <55, >80
**results_plot_end

```

#### Supported Failure Operators

A condition such as `<8` defines a **failure condition** (rows matching the condition are flagged or skipped according to your filter rules). Supported comparison operators (`FILTER_OPERATORS`) are:

```text
Operator | Python Equivalent | Example    | Meaning (Failure Condition)
---------+-------------------+------------+-----------------------------------------
<        | operator.lt       | <8         | Fails if value is less than 8
>        | operator.gt       | >1.3       | Fails if value is greater than 1.3
<=       | operator.le       | <=0        | Fails if value is less than or equal to 0
>=       | operator.ge       | >=100u     | Fails if value is greater than or equal to 100u
==       | operator.eq       | ==0        | Fails if value equals 0
!=       | operator.ne       | !=1        | Fails if value does not equal 1

```

### 4. Printing Measurements in `.control` (`echo results_save_begin` ... `echo results_save_end`)

Inside your `.control` block, wrap the printed `name = value` outputs between `echo results_save_begin` and `echo results_save_end`.

When the simulation runs:

1. The runner locates the `echo results_save_begin ... echo results_save_end` section in `.control` and places that measurement block inside an `ngspice` loop (`needed` runs per batch, updating the random seed each iteration).
2. After `ngspice` executes, the parser extracts every block emitted between `results_save_begin` and `results_save_end`.
3. Only the parameters configured in `**results_plot_begin ... **results_plot_end` (or updated via the UI) are evaluated against the failure rules and saved to disk.

```spice
.control
  * Analysis commands (op, ac, tran, etc.)
  ac dec 20 1 10G
  let gain=db(vout)
  let phase=180*cph(vout)/pi
  meas ac dc_gain_val find gain at=10
  meas ac phase_margin find phase when gain=0

  echo results_save_begin
  print dc_gain
  print phase_margin
  ## here you can also build the print format with echo:
  echo phase_margin = $&phase_margin
  echo results_save_end
.endc

---
### 5. Complete Netlist Example

```spice
* Op-Amp PVT & Monte Carlo Verification and IHP library (replce the ihp corners with the used pdk's one)
**pvt_process = mos_tt_mismatch, mos_ff_mismatch, mos_ss_mismatch
**pvt_process = res_typ_mismatch, res_wc_mismatch
**pvt_temp    = -40, 27, 125
**pvt_vdd     = 1.1, 1.2, 1.3
**pvt_param cl    = 0.5p, 2.0p
**pvt_param ibias = 4u, 5u

**results_plot_begin
**dc_gain [dB], <60
**ugbw [Hz], <100Meg
**phase_margin [deg], <45
**results_plot_end

.include "opamp_dut.spice"
Vdd vdd 0 1.2
Cl voutp voutn 0.5p

.control
  save all
  ac dec 25 10 10G
  let gain_db = db(vout)
  let phase_deg = 180 + cph(vout) * 180 / PI
  meas ac dc_gain_m find gain_db at=10
  meas ac ugbw when gain_db=0
  meas ac phase_margin find phase_deg when gain_db=0

  echo results_save_begin
  echo dc_gain = $&dc_gain_m
  print ugbw
  print phase_margin
  echo results_save_end
.endc
.end

```

---

## Command-Line Usage

Run the module from your project root (or set `PYTHONPATH=scripts` if the `pvt` package lives inside `scripts/`):

```bash
# 1. Run full simulation workflow (Config UI -> Parallel Monitor UI -> SVG Reports)
PYTHONPATH=scripts python3 -m pvt.ngspice_parallel_mc path/to/testbench

# 2. Review the latest saved results without re-running simulations (bar status plots)
PYTHONPATH=scripts python3 -m pvt.ngspice_parallel_mc path/to/testbench -s

# 3. Review the latest saved results with pie-chart pass/fail summaries
PYTHONPATH=scripts python3 -m pvt.ngspice_parallel_mc path/to/testbench -s --status-plot pie

```

### CLI Arguments

| Argument | Default | Description |
| --- | --- | --- |
| `netlist` | *(required)* | Path to the generated SPICE netlist (e.g., `$netlist_dir/opamp_tb`). |
| `-s` | `False` | **Show-only mode:** Skips netlist simulation and loads the most recent run folder in `$netlist_dir/results/<netlist_name>_<datetime>/` to regenerate/display the result plots. |
| `--status-plot {bar,pie}` | `bar` | Selects how pass/fail status summaries are plotted in `<netlist_name>_status.svg`: grouped per-corner bars (`bar`) or overall pass/fail percentages (`pie`). |

---

## Xschem Launcher Integration

You can trigger simulations and inspect previous runs directly from your Xschem schematic using `devices/launcher.sym` components (`spice_ignore=true`).
Update the `set module_root scripts` , replace scripts with the path to the parent folder of the `pvt` directory 

### 1. Run Parallel PVT & Monte Carlo Simulation (`SimulatePARALLEL`)

Exports the current schematic netlist (`xschem netlist`) and launches the configuration UI and parallel runner inside `$terminal`:

```tcl
name=h1
descr=SimulatePARALLEL
spice_ignore=true
tclcommand="
xschem netlist
set netlist_file $netlist_dir/[file rootname [file tail [xschem get current_name]]]
set module_root scripts
set cmd \"PYTHONPATH=\\\"$module_root\\\" python3 -m pvt.ngspice_parallel_mc \\\"$netlist_file\\\"\"
exec $terminal -x bash -c \"$cmd; echo 'Press Enter to close...'; read\" &
"

```

### 2. Review Latest Results — Bar Status Plots (`ViewResultsBar`)

Opens the most recent simulation plots without re-running `ngspice`:

```tcl
name=h2
descr=ViewResultsBar
spice_ignore=true
tclcommand="
set netlist_file $netlist_dir/[file rootname [file tail [xschem get current_name]]]
set module_root scripts
exec PYTHONPATH=\"$module_root\" python3 -m pvt.ngspice_parallel_mc \"$netlist_file\" -s --status-plot bar &
"

```

### 3. Review Latest Results — Pie Status Plots (`ViewResultsPie`)

Opens the most recent simulation plots with overall pass/fail pie charts:

```tcl
name=h3
descr=ViewResultsPie
spice_ignore=true
tclcommand="
set netlist_file $netlist_dir/[file rootname [file tail [xschem get current_name]]]
set module_root scripts
exec PYTHONPATH=\"$module_root\" python3 -m pvt.ngspice_parallel_mc \"$netlist_file\" -s --status-plot pie &
"

```
---

## Interactive Workflow (UI & Profiles)

1. **Launch & Initial Load (`PVTConfigEditor`):**
* Checks `saved_configs/<netlist_name>.json`. If a saved default config exists, it initializes the UI from it; otherwise, it loads the parameters parsed from the netlist.


2. **Edit Parameters & Save Profiles:**
* Modify corners, temperatures, supply voltages, extra swept parameters, `n_mc_runs`, `n_workers`, or the **Parameters to Plot & Filter** table (name, unit, and comma-separated failure conditions).
* Edits made while `Default` is selected auto-save to `saved_configs/<netlist_name>.json`.
* Click **Save Profile** to snapshot the current setup into `saved_configs/<netlist_name>/Profile_N.json` and switch between saved profiles at any time via the **Simulation Profile** dropdown.
* Click **Reset to Netlist** to discard UI modifications and reload the exact values from your SPICE netlist.


3. **Run & Monitor Live Progress (`SimulationMonitorUI`):**
* Click **Run Main Simulation** to open the monitor. The window paints first (`150 ms` startup delay) and lowers worker OS priority (`os.nice(10)` on POSIX) so `ngspice` CPU load does not freeze the UI.
* Click **View Data** on any task to inspect its live `*_results.txt` CSV table, `*_ngspice_error.log`, and skip breakdown as batches finish, or click **Stop** on an individual worker to terminate its `ngspice` process while keeping its completed runs.



---

## Output Artifacts & Generated Reports

Each simulation run creates a timestamped results directory at:

```text
$netlist_dir/results/<netlist_name>_<YYYYMMDD_HHMMSS>/

```

### Statistical & Diagnostic Plots (`.svg`)

| File | Description |
| --- | --- |
| `<netlist_name>_histograms.svg` | Pooled PVT + Monte Carlo distribution histograms for every plotted parameter (`n`, `mean`, `std`, `min`, `max`), overlaid with a green `Mean` marker and red dashed `±1σ`, `±2σ`, and `±3σ` lines. |
| `<netlist_name>_pvt_comparison.svg` | Corner-by-corner comparison across all PVT corners showing full `Min–Max` range lines, `Mean ± 1σ` thick bars, and `Mean` markers for each metric. |
| `<netlist_name>_status.svg` | Pass/fail breakdown for `row_status` and every constrained metric—rendered either as grouped `PASSED` / `FAILED` corner bar charts (`--status-plot bar`) or overall pass/fail percentage pie charts (`--status-plot pie`). |
| `<netlist_name>_failure_analysis.svg` | Root-cause analysis dashboard ranking which corner/parameter conditions account for the highest share of failures (with failure/pass counts and lift ratios) alongside a prioritized table of failing runs and exact threshold violations. |

### Raw Data & Logs

* **`<netlist_name>_failed_rows.csv`**: Full CSV export of all runs that violated one or more failure conditions, sorted by root-cause priority.
* **`<netlist_name>_<pvt_safe>_task_<id>_results.txt`**: Semicolon-delimited (`;`) CSV per worker containing corner metadata (`pvt_corner`, `process`, `temp`, `vdd`, plus any `**pvt_param` columns), measured parameters, and `row_status` / `failure_reason` columns. Atomically updated after every batch.
* **`<netlist_name>_<pvt_safe>_task_<id>_ngspice_error.log`**: Generated whenever a worker encounters warnings, skipped runs, parse errors, non-zero `ngspice` exit codes, or manual user termination. Includes skip reason counts, the last generated `.control` block, and full `ngspice` stdout/stderr.
