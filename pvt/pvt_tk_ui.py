import itertools
import json
import os
import re
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk


class PVTConfigEditor:
    class SafeIntVar(tk.IntVar):
        def __init__(self, master=None, value=0, max_val=None, **kwargs):
            self.max_val = max_val
            super().__init__(master, value=value, **kwargs)

        def get(self):
            try:
                val = super().get()
                if self.max_val is not None and val > self.max_val:
                    self.set(self.max_val)
                    return self.max_val
                return val
            except tk.TclError:
                return 0

    PARAM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

    def __init__(
        self,
        initial_cfg: dict,
        defaults: dict,
        pvt_combos: tuple[list[dict], list[str], bool] | None = None,
        plot_params: list[dict] | None = None,
    ) -> None:
        netlist_name = Path(initial_cfg.get("netlist_name", "unknown_file_config")).stem
        self.profiles = ["Default"]
        self.initial_cfg = initial_cfg
        self.defaults = defaults
        self.pvt_combos = pvt_combos
        self.plot_params = plot_params or []
        self._loading = True

        config_folder = Path(__file__).resolve().parent / "saved_configs"
        config_folder.mkdir(parents=True, exist_ok=True)
        self.profile_folder = config_folder / netlist_name
        self.profile_folder.mkdir(parents=True, exist_ok=True)
        self.config_path = config_folder / f"{netlist_name}.json"
        self.result: tuple[list[dict], list[str], bool, dict] | None = None

        startup_cfg = self._load_saved_cfg(self.config_path) or self.initial_cfg

        self.root = tk.Tk()
        self.root.title(f"PVT Parameter Configuration — {netlist_name}")
        self.root.geometry("760x640")
        self.root.minsize(640, 500)
        self.root.protocol("WM_DELETE_WINDOW", self._on_cancel)

        self.process_rows: list[tuple[ttk.Frame, tk.StringVar]] = []
        self.extra_rows: list[tuple[ttk.Frame, tk.StringVar, tk.StringVar]] = []
        self.plot_params_rows: list[tuple[tuple[tk.Widget, ...], tk.StringVar, tk.StringVar, tk.StringVar]] = []

        self.temp_var = tk.StringVar()
        self.vdd_var = tk.StringVar()
        self.n_mc_runs_var = self.SafeIntVar(
            value=startup_cfg.get("n_mc_runs", initial_cfg.get("n_mc_runs", 1)),
            max_val=1000,
        )
        self.n_workers_var = self.SafeIntVar(
            value=startup_cfg.get("n_workers", initial_cfg.get("n_workers", os.cpu_count() or 1)),
            max_val=os.cpu_count() or 1,
        )
        self.profile_combobox_selected_var = tk.StringVar(value="Default")
        self._update_profiles()

        self._build_ui()
        self._apply_cfg_to_ui(startup_cfg, save=False)

    @staticmethod
    def _parse_csv_tokens(raw: str) -> list[str]:
        return [tok.strip() for tok in raw.split(",") if tok.strip()]

    def _save_cfg(self, raw_cfg: dict, save_path: Path | None = None) -> bool:
        config_path = save_path or self.config_path
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            with config_path.open("w", encoding="utf-8") as f:
                json.dump(raw_cfg, f, indent=2)
            return True
        except OSError as exc:
            messagebox.showerror("Save Error", f"Failed to save config to {config_path}:\n{exc}")
            return False

    def _load_saved_cfg(self, load_path: Path | None = None) -> dict | None:
        load_path = load_path or self.config_path
        if not load_path.is_file():
            return None
        try:
            with load_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return None
            return {
                "process_groups": [
                    [str(tok) for tok in grp]
                    for grp in data.get("process_groups", [])
                    if isinstance(grp, list)
                ],
                "temps": [str(t) for t in data.get("temps", [])],
                "vdds": [str(v) for v in data.get("vdds", [])],
                "extra_params": {
                    str(k): [str(v) for v in vals]
                    for k, vals in data.get("extra_params", {}).items()
                    if isinstance(vals, list)
                },
                "n_mc_runs": int(data.get("n_mc_runs", self.initial_cfg.get("n_mc_runs", 1))),
                "n_workers": int(
                    data.get("n_workers", self.initial_cfg.get("n_workers", os.cpu_count() or 1))
                ),
                "plot_params": [
                    {
                        "name": str(p.get("name", "")),
                        "unit": str(p.get("unit", "")),
                        "fail_condition": str(p.get("fail_condition", ""))
                    } for p in data.get("plot_params", [])
                ]
            }
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return None

    def _next_profile_name(self) -> str:
        idx = 1
        while (self.profile_folder / f"Profile_{idx}.json").exists():
            idx += 1
        return f"Profile_{idx}.json"

    def _build_combos(self, raw_cfg: dict) -> tuple[list[dict], list[str], bool]:
        process_groups = [g for g in raw_cfg.get("process_groups", []) if g]
        temps_list = raw_cfg.get("temps", [])
        vdds_list = raw_cfg.get("vdds", [])
        extra_params = {
            k: v for k, v in raw_cfg.get("extra_params", {}).items() if k and v
        }

        pvt_enabled = bool(process_groups or temps_list or vdds_list or extra_params)

        process_product = (
            list(itertools.product(*process_groups)) if process_groups else [None]
        )
        temps = temps_list if temps_list else [None]
        vdds = vdds_list if vdds_list else [None]

        default_proc = self.defaults["process"]
        default_temp = self.defaults["temp"]
        default_vdd = self.defaults["vdd"]

        extra_names = list(extra_params.keys())
        extra_product = (
            list(itertools.product(*(extra_params[k] for k in extra_names)))
            if extra_names
            else [()]
        )

        combos = []
        for proc_tuple, temp, vdd, extras in itertools.product(
            process_product, temps, vdds, extra_product
        ):
            extra_dict = dict(zip(extra_names, extras))
            proc_list = list(proc_tuple) if proc_tuple is not None else None
            proc_disp = "+".join(proc_list) if proc_list is not None else default_proc
            temp_disp = temp if temp is not None else default_temp
            vdd_disp = vdd if vdd is not None else default_vdd

            label_parts = [proc_disp, f"{temp_disp}C"]
            if vdd is not None or default_vdd != "nominal":
                label_parts.append(
                    f"{vdd_disp}V"
                    if not str(vdd_disp).lower().endswith("v")
                    else str(vdd_disp)
                )
            for k, v in extra_dict.items():
                label_parts.append(f"{k}={v}")

            label = "_".join(label_parts)
            safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", label)
            combos.append(
                {
                    "label": label,
                    "safe_id": safe_id,
                    "process": proc_list,
                    "process_disp": proc_disp,
                    "temp": temp,
                    "temp_disp": temp_disp,
                    "vdd": vdd,
                    "vdd_disp": vdd_disp,
                    "extra_params": extra_dict,
                }
            )

        return combos, extra_names, pvt_enabled

    def _build_ui(self) -> None:
        container = ttk.Frame(self.root)
        container.pack(fill="both", expand=True)

        canvas = tk.Canvas(container, highlightthickness=0)
        scrollbar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
        self.scroll_frame = ttk.Frame(canvas, padding=12)

        self.scroll_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas_window = canvas.create_window(
            (0, 0), window=self.scroll_frame, anchor="nw"
        )
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(canvas_window, width=e.width),
        )
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def _on_mousewheel(event):
            if event.num == 4:
                canvas.yview_scroll(-1, "units")
            elif event.num == 5:
                canvas.yview_scroll(1, "units")
            else:
                canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        canvas.bind_all("<MouseWheel>", _on_mousewheel)
        canvas.bind_all("<Button-4>", _on_mousewheel)
        canvas.bind_all("<Button-5>", _on_mousewheel)

        # --- Select Profile Section ---
        profile_sec = ttk.LabelFrame(
            self.scroll_frame,
            text="Saved Profiles",
            padding=10,
        )
        profile_sec.pack(fill="x", pady=(0, 10))
        profiles_combobox_frame = ttk.Frame(profile_sec)
        profiles_combobox_frame.pack(fill="x")
        ttk.Label(profiles_combobox_frame, text="Simulation Profile:").pack(
            side="left", padx=(0, 8)
        )
        self.profile_combobox = ttk.Combobox(
            profiles_combobox_frame,
            values=self.profiles,
            state="readonly",
            textvariable=self.profile_combobox_selected_var,
        )
        self.profile_combobox.pack(side="left", fill="x", expand=True)
        self.profile_combobox.bind("<<ComboboxSelected>>", self._on_profile_selected)

        # --- Number of Runs Section ---
        runs_sec = ttk.LabelFrame(
            self.scroll_frame,
            text="Number of Monte Carlo Runs & Workers",
            padding=10,
        )
        runs_sec.pack(fill="x", pady=(0, 10))
        runs_sec_frame = ttk.Frame(runs_sec)
        runs_sec_frame.pack(fill="x")
        runs_sec_frame.columnconfigure(1, weight=1)

        ttk.Label(runs_sec_frame, text="Number of Monte Carlo Runs:").grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=4
        )
        ttk.Entry(runs_sec_frame, textvariable=self.n_mc_runs_var).grid(
            row=0, column=1, sticky="ew", pady=4
        )

        ttk.Label(
            runs_sec_frame,
            text=f"Number of Workers (Max: {os.cpu_count() or 1}):",
        ).grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(runs_sec_frame, textvariable=self.n_workers_var).grid(
            row=1, column=1, sticky="ew", pady=4
        )

        # --- Process Groups Section ---
        proc_sec = ttk.LabelFrame(
            self.scroll_frame,
            text=f"Process Corners (**pvt_process) — default: {self.defaults['process']}",
            padding=10,
        )
        proc_sec.pack(fill="x", pady=(0, 10))

        self.proc_rows_frame = ttk.Frame(proc_sec)
        self.proc_rows_frame.pack(fill="x")

        ttk.Button(
            proc_sec,
            text="+ Add Process Group (multi-lib PDK)",
            command=lambda: self._add_process_row(""),
        ).pack(anchor="w", pady=(6, 0))

        # --- Temperature & VDD Section ---
        tv_sec = ttk.LabelFrame(
            self.scroll_frame, text="Temperature & Supply Voltage", padding=10
        )
        tv_sec.pack(fill="x", pady=(0, 10))
        tv_sec.columnconfigure(1, weight=1)

        ttk.Label(
            tv_sec,
            text=f"Temp (°C) [default: {self.defaults['temp']}]:",
        ).grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(tv_sec, textvariable=self.temp_var).grid(
            row=0, column=1, sticky="ew", pady=4
        )

        ttk.Label(
            tv_sec,
            text=f"VDD (V) [default: {self.defaults['vdd']}]:",
        ).grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(tv_sec, textvariable=self.vdd_var).grid(
            row=1, column=1, sticky="ew", pady=4
        )

        self.temp_var.trace_add("write", lambda *_: self._update_preview())
        self.vdd_var.trace_add("write", lambda *_: self._update_preview())
        self.n_mc_runs_var.trace_add("write", lambda *_: self._update_preview())
        self.n_workers_var.trace_add("write", lambda *_: self._update_preview())

        # --- Extra Parameters Section ---
        param_sec = ttk.LabelFrame(
            self.scroll_frame, text="Extra Sweep Parameters (**pvt_param)", padding=10
        )
        param_sec.pack(fill="x", pady=(0, 10))

        header = ttk.Frame(param_sec)
        header.pack(fill="x", pady=(0, 4))
        ttk.Label(header, text="Parameter Name", width=22).pack(side="left")
        ttk.Label(header, text="Values (comma-separated)").pack(side="left", padx=(8, 0))

        self.extra_rows_frame = ttk.Frame(param_sec)
        self.extra_rows_frame.pack(fill="x")

        ttk.Button(
            param_sec,
            text="+ Add Parameter",
            command=lambda: self._add_extra_row("", ""),
        ).pack(anchor="w", pady=(6, 0))

        # --- Parameters to plot & filter Section ---
        plot_sec = ttk.LabelFrame(
            self.scroll_frame,
            text="Parameters to Plot & Filter (**results_plot_begin)",
            padding=10,
        )
        plot_sec.pack(fill="x", pady=(0, 10))

        self.plot_params_frame = ttk.Frame(plot_sec)
        self.plot_params_frame.pack(fill="x")

        self.plot_params_frame.columnconfigure(0, minsize=160)
        self.plot_params_frame.columnconfigure(1, minsize=90)
        self.plot_params_frame.columnconfigure(2, weight=1)
        self.plot_params_frame.columnconfigure(3, minsize=75)

        ttk.Label(self.plot_params_frame, text="Parameter Name").grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 4)
        )
        ttk.Label(self.plot_params_frame, text="Unit").grid(
            row=0, column=1, sticky="w", padx=(0, 8), pady=(0, 4)
        )
        ttk.Label(self.plot_params_frame, text="Fail Condition (comma-separated)").grid(
            row=0, column=2, sticky="w", padx=(0, 8), pady=(0, 4)
        )

        ttk.Button(
            plot_sec,
            text="+ Add Parameter to Plot",
            command=lambda: self._add_plot_param_row("", "", ""),
        ).pack(anchor="w", pady=(6, 0))

        # --- Live Preview Section ---
        preview_sec = ttk.LabelFrame(
            self.scroll_frame, text="Live Corner Preview", padding=10
        )
        preview_sec.pack(fill="both", expand=True)

        self.summary_label = ttk.Label(
            preview_sec, text="", font=("TkDefaultFont", 9, "bold")
        )
        self.summary_label.pack(anchor="w", pady=(0, 6))

        self.preview_text = tk.Text(
            preview_sec, height=8, wrap="none", state="disabled", font=("Courier", 9)
        )
        self.preview_text.pack(fill="both", expand=True)

        # --- Pinned Footer Buttons ---
        footer = ttk.Frame(self.root, padding=10)
        footer.pack(fill="x", side="bottom")
        ttk.Separator(self.root, orient="horizontal").pack(fill="x", side="bottom")

        ttk.Button(footer, text="Reset to Netlist", command=self._reset).pack(
            side="left"
        )
        ttk.Button(footer, text="Save Profile", command=self._on_save_profile).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(footer, text="Cancel", command=self._on_cancel).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(footer, text="Run Main Simulation", command=self._on_run).pack(
            side="right"
        )

    def _update_profiles(self) -> None:
        updated_profiles = sorted(p.name for p in self.profile_folder.glob("*.json"))
        self.profiles = ["Default"] + updated_profiles

    def _on_save_profile(self) -> None:
        raw_cfg = self._collect_raw_cfg(strict=True)
        if raw_cfg is None:
            return

        selected_profile = self.profile_combobox_selected_var.get()
        if selected_profile == "Default":
            selected_profile = self._next_profile_name()

        profile_path = self.profile_folder / selected_profile
        if not self._save_cfg(raw_cfg, save_path=profile_path):
            return

        self._update_profiles()
        self.profile_combobox.configure(values=self.profiles)
        self.profile_combobox_selected_var.set(selected_profile)
        messagebox.showinfo("Profile Saved", f"Saved profile '{selected_profile}'.")

    def _on_profile_selected(self, _event=None) -> None:
        selected_profile = self.profile_combobox_selected_var.get()
        if selected_profile == "Default":
            cfg = self._load_saved_cfg(self.config_path) or self.initial_cfg
        else:
            profile_path = self.profile_folder / selected_profile
            cfg = self._load_saved_cfg(load_path=profile_path)
            if cfg is None:
                messagebox.showwarning(
                    "Profile Load Failed",
                    f"Could not load '{selected_profile}'. Falling back to Default config.",
                )
                self.profile_combobox_selected_var.set("Default")
                cfg = self._load_saved_cfg(self.config_path) or self.initial_cfg

        self._apply_cfg_to_ui(cfg, save=False)

    def _apply_cfg_to_ui(self, cfg: dict, save: bool = False) -> None:
        """Clear dynamic rows and populate all UI fields from cfg without clobbering files."""
        self._loading = True
        try:
            for rf, _ in list(self.process_rows):
                rf.destroy()
            for rf, _, _ in list(self.extra_rows):
                rf.destroy()
            for widgets, _, _, _ in list(self.plot_params_rows):
                for widget in widgets:
                    widget.destroy()
            self.process_rows.clear()
            self.extra_rows.clear()
            self.plot_params_rows.clear()

            self.temp_var.set(", ".join(cfg.get("temps", [])))
            self.vdd_var.set(", ".join(cfg.get("vdds", [])))
            self.n_mc_runs_var.set(cfg.get("n_mc_runs", self.initial_cfg.get("n_mc_runs", 1)))
            self.n_workers_var.set(
                cfg.get("n_workers", self.initial_cfg.get("n_workers", os.cpu_count() or 1))
            )

            process_groups = cfg.get("process_groups", [])
            if process_groups:
                for group in process_groups:
                    self._add_process_row(", ".join(group))
            else:
                self._add_process_row("")

            for name, vals in cfg.get("extra_params", {}).items():
                self._add_extra_row(name, ", ".join(vals))
            
            for plot_param in cfg.get("plot_params", []):
                name = plot_param.get("name", "")
                unit = plot_param.get("unit", "")
                fail_condition = plot_param.get("fail_condition", "")
                self._add_plot_param_row(name, fail_condition, unit)
        finally:
            self._loading = False

        self._update_preview(save=save)

    def _add_process_row(self, value: str) -> None:
        row_frame = ttk.Frame(self.proc_rows_frame)
        row_frame.pack(fill="x", pady=3)

        var = tk.StringVar(value=value)
        var.trace_add("write", lambda *_: self._update_preview())

        ttk.Label(row_frame, text=f"Group {len(self.process_rows) + 1}:", width=10).pack(
            side="left"
        )
        ttk.Entry(row_frame, textvariable=var).pack(
            side="left", fill="x", expand=True, padx=(0, 6)
        )
        ttk.Button(
            row_frame,
            text="Remove",
            width=8,
            command=lambda rf=row_frame: self._remove_process_row(rf),
        ).pack(side="right")

        self.process_rows.append((row_frame, var))
        self._update_preview()

    def _remove_process_row(self, row_frame: ttk.Frame) -> None:
        self.process_rows = [(rf, v) for rf, v in self.process_rows if rf != row_frame]
        row_frame.destroy()
        for idx, (rf, _) in enumerate(self.process_rows, start=1):
            rf.winfo_children()[0].configure(text=f"Group {idx}:")
        self._update_preview()

    def _add_plot_param_row(self, name: str, fail_condition: str, unit: str = "") -> None:
        row_idx = self.plot_params_frame.grid_size()[1]

        name_var = tk.StringVar(value=name)
        unit_var = tk.StringVar(value=unit)
        fail_conditions_var = tk.StringVar(value=fail_condition)

        name_var.trace_add("write", lambda *_: self._update_preview())
        unit_var.trace_add("write", lambda *_: self._update_preview())
        fail_conditions_var.trace_add("write", lambda *_: self._update_preview())

        name_entry = ttk.Entry(self.plot_params_frame, textvariable=name_var, width=22)
        unit_entry = ttk.Entry(self.plot_params_frame, textvariable=unit_var, width=12)
        vals_entry = ttk.Entry(self.plot_params_frame, textvariable=fail_conditions_var)
        remove_btn = ttk.Button(self.plot_params_frame, text="Remove", width=8)

        widgets = (name_entry, unit_entry, vals_entry, remove_btn)
        remove_btn.configure(command=lambda w=widgets: self._remove_plot_param_row(w))

        name_entry.grid(row=row_idx, column=0, sticky="ew", padx=(0, 8), pady=3)
        unit_entry.grid(row=row_idx, column=1, sticky="ew", padx=(0, 8), pady=3)
        vals_entry.grid(row=row_idx, column=2, sticky="ew", padx=(0, 8), pady=3)
        remove_btn.grid(row=row_idx, column=3, sticky="e", pady=3)

        self.plot_params_rows.append((widgets, name_var, unit_var, fail_conditions_var))
        self._update_preview()

    def _remove_plot_param_row(self, widgets: tuple[tk.Widget, ...]) -> None:
        self.plot_params_rows = [
            row for row in self.plot_params_rows if row[0] != widgets
        ]
        for widget in widgets:
            widget.destroy()
        self._update_preview()

    def _add_extra_row(self, name: str, values: str) -> None:
        row_frame = ttk.Frame(self.extra_rows_frame)
        row_frame.pack(fill="x", pady=3)

        name_var = tk.StringVar(value=name)
        vals_var = tk.StringVar(value=values)
        name_var.trace_add("write", lambda *_: self._update_preview())
        vals_var.trace_add("write", lambda *_: self._update_preview())

        ttk.Entry(row_frame, textvariable=name_var, width=22).pack(
            side="left", padx=(0, 8)
        )
        ttk.Entry(row_frame, textvariable=vals_var).pack(
            side="left", fill="x", expand=True, padx=(0, 6)
        )
        ttk.Button(
            row_frame,
            text="Remove",
            width=8,
            command=lambda rf=row_frame: self._remove_extra_row(rf),
        ).pack(side="right")

        self.extra_rows.append((row_frame, name_var, vals_var))
        self._update_preview()

    def _remove_extra_row(self, row_frame: ttk.Frame) -> None:
        self.extra_rows = [
            (rf, n, v) for rf, n, v in self.extra_rows if rf != row_frame
        ]
        row_frame.destroy()
        self._update_preview()

    def _collect_raw_cfg(self, strict: bool = False) -> dict | None:
        process_groups = []
        for _, var in self.process_rows:
            tokens = self._parse_csv_tokens(var.get())
            if tokens:
                process_groups.append(tokens)

        temps = self._parse_csv_tokens(self.temp_var.get())
        vdds = self._parse_csv_tokens(self.vdd_var.get())

        extra_params: dict[str, list[str]] = {}
        for _, name_var, vals_var in self.extra_rows:
            name = name_var.get().strip()
            vals = self._parse_csv_tokens(vals_var.get())
            if not name and not vals:
                continue
            if strict:
                if not self.PARAM_NAME_RE.match(name):
                    messagebox.showerror(
                        "Invalid Parameter Name",
                        f"'{name}' is not a valid identifier (must match [A-Za-z_][A-Za-z0-9_]*).",
                    )
                    return None
                if not vals:
                    messagebox.showerror(
                        "Missing Values",
                        f"Parameter '{name}' needs at least one comma-separated value.",
                    )
                    return None
                if name in extra_params:
                    messagebox.showerror(
                        "Duplicate Parameter",
                        f"Parameter '{name}' is defined more than once.",
                    )
                    return None
            if name and vals:
                extra_params[name] = vals

        n_mc_runs = self.n_mc_runs_var.get()
        n_workers = min(self.n_workers_var.get(), os.cpu_count() or 1)

        plot_params = []
        for _, name_var, unit_var, fail_conditions_var in self.plot_params_rows:
            name = name_var.get().strip()
            unit = unit_var.get().strip()
            fail_condition = fail_conditions_var.get().strip()
            if not name:
                continue

            plot_params.append({
                "name": name,
                "unit": unit,
                "fail_condition": fail_condition,
            })
        
        return {
            "process_groups": process_groups,
            "temps": temps,
            "vdds": vdds,
            "extra_params": extra_params,
            "n_mc_runs": n_mc_runs,
            "n_workers": n_workers,
            "plot_params": plot_params,
        }

    def _update_preview(self, save: bool = True) -> None:
        if self._loading:
            return
        raw_cfg = self._collect_raw_cfg(strict=False)
        if raw_cfg is None:
            return

        # Only auto-save to the Default config file when Default is active
        if save and self.profile_combobox_selected_var.get() == "Default":
            self._save_cfg(raw_cfg, save_path=self.config_path)

        self.pvt_combos = self._build_combos(raw_cfg)
        combos, extra_names, pvt_enabled = self.pvt_combos

        self.summary_label.configure(
            text=f"PVT Enabled: {'Yes' if pvt_enabled else 'No (nominal only)'}   |   "
            f"Total Runs: {len(combos)}   |   Extra Params: {', '.join(extra_names) or 'None'}"
        )

        max_show = 50
        lines = [f"{i + 1:>3}. {c['label']}" for i, c in enumerate(combos[:max_show])]
        if len(combos) > max_show:
            lines.append(f"... and {len(combos) - max_show} more corners")

        self.preview_text.configure(state="normal")
        self.preview_text.delete("1.0", "end")
        self.preview_text.insert("1.0", "\n".join(lines))
        self.preview_text.configure(state="disabled")

    def _reset(self) -> None:
        self.profile_combobox_selected_var.set("Default")
        self._apply_cfg_to_ui(self.initial_cfg, save=True)

    def _on_run(self) -> None:
        raw_cfg = self._collect_raw_cfg(strict=True)
        if raw_cfg is None:
            return
        if self.profile_combobox_selected_var.get() == "Default":
            self._save_cfg(raw_cfg, save_path=self.config_path)
        self.pvt_combos = self._build_combos(raw_cfg)
        combos, extra_names, pvt_enabled = self.pvt_combos
        self.result = (combos, extra_names, pvt_enabled, raw_cfg)
        self.root.destroy()

    def _on_cancel(self) -> None:
        self.result = None
        self.root.destroy()

    def show(self) -> tuple[list[dict], list[str], bool, dict] | None:
        self.root.mainloop()
        return self.result