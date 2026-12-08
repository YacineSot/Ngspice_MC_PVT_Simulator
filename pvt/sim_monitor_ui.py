import csv
import multiprocessing as mp
import os
import platform
import queue
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk


def _monitored_worker_entry(packed_args):
    """Top-level picklable wrapper for multiprocessing.Pool."""
    worker_fn, raw_args, progress_queue, stop_event = packed_args
    return worker_fn(raw_args, progress_queue=progress_queue, stop_event=stop_event)


class SimulationMonitorUI:
    STATUS_COLORS = {
        "Queued": "#6b7280",
        "Running": "#2563eb",
        "Done": "#16a34a",
        "Stopped": "#d97706",
        "Error": "#dc2626",
    }

    def __init__(
        self,
        worker_inputs: list[tuple],
        worker_fn,
        pool_size: int,
        title: str = "Parallel Simulation Monitor",
        auto_close: bool = False,
    ) -> None:
        self.worker_inputs = worker_inputs
        self.worker_fn = worker_fn
        self.pool_size = max(1, min(pool_size, len(worker_inputs))) if worker_inputs else 1
        self.auto_close_default = auto_close

        self.worker_outputs: list | None = None
        self._pool_done = False
        self._pool_error: Exception | None = None
        self._after_id: str | None = None
        self._last_auto_refresh = 0.0
        self._start_time = time.time()

        # Multiprocessing shared queue & per-task stop events
        self._manager = mp.Manager()
        self._progress_queue = self._manager.Queue()
        self._stop_events: dict[int, threading.Event] = {}

        # Per-task UI & state tracking
        self.tasks: dict[int, dict] = {}
        self.selected_task_id: int | None = None

        for item in worker_inputs:
            task_id = item[0]
            target_runs = item[1]
            netlist_name = item[4]
            run_results_dir = item[5]
            pvt_cfg = item[6]
            pvt_label = pvt_cfg["label"]
            pvt_safe = pvt_cfg["safe_id"]

            self._stop_events[task_id] = self._manager.Event()
            self.tasks[task_id] = {
                "task_id": task_id,
                "pvt_label": pvt_label,
                "valid": 0,
                "target": target_runs,
                "fails": 0,
                "batch": 0,
                "status": "Queued",
                "start_ts": None,
                "end_ts": None,
                "skip_reasons": {},
                "result_file": os.path.join(
                    run_results_dir, f"{netlist_name}_{pvt_safe}_task_{task_id}_results.txt"
                ),
                "debug_file": os.path.join(
                    run_results_dir, f"{netlist_name}_{pvt_safe}_task_{task_id}_ngspice_error.log"
                ),
                "widgets": {},
            }

        if self.tasks:
            self.selected_task_id = next(iter(self.tasks))

        self.root = tk.Tk()
        self.root.title(title)
        self.root.geometry("980x720")
        self.root.minsize(780, 560)
        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)

        self.auto_close_var = tk.BooleanVar(value=self.auto_close_default)
        self.auto_refresh_var = tk.BooleanVar(value=True)
        self.overall_progress_var = tk.DoubleVar(value=0.0)

        self._build_ui()
        if self.selected_task_id is not None:
            self._select_task(self.selected_task_id)

    def _build_ui(self) -> None:
        # --- Top Overall Summary Frame ---
        top_frame = ttk.LabelFrame(self.root, text="Overall Simulation Progress", padding=10)
        top_frame.pack(fill="x", padx=12, pady=(10, 6))

        stats_row = ttk.Frame(top_frame)
        stats_row.pack(fill="x", pady=(0, 6))

        self.overall_label = ttk.Label(
            stats_row,
            text="Preparing workers...",
            font=("TkDefaultFont", 10, "bold"),
        )
        self.overall_label.pack(side="left")

        self.elapsed_label = ttk.Label(stats_row, text="Elapsed: 0.0s")
        self.elapsed_label.pack(side="right")

        self.overall_bar = ttk.Progressbar(
            top_frame,
            variable=self.overall_progress_var,
            maximum=max(1, sum(t["target"] for t in self.tasks.values())),
            mode="determinate",
        )
        self.overall_bar.pack(fill="x")

        # --- Resizable Split Pane: Top = Workers, Bottom = Disk Output Inspector ---
        paned = ttk.PanedWindow(self.root, orient="vertical")
        paned.pack(fill="both", expand=True, padx=12, pady=6)

        # 1) Workers List Section
        workers_sec = ttk.LabelFrame(
            paned,
            text=f"Worker Tasks ({len(self.tasks)} tasks across {self.pool_size} pool workers)",
            padding=8,
        )
        paned.add(workers_sec, weight=3)

        # Column headers
        hdr = ttk.Frame(workers_sec)
        hdr.pack(fill="x", padx=(4, 20), pady=(0, 4))
        ttk.Label(hdr, text="Task", width=7, font=("TkDefaultFont", 9, "bold")).pack(side="left")
        ttk.Label(hdr, text="PVT Corner", width=34, font=("TkDefaultFont", 9, "bold")).pack(side="left")
        ttk.Label(hdr, text="Progress", width=24, font=("TkDefaultFont", 9, "bold")).pack(side="left", padx=(6, 0))
        ttk.Label(hdr, text="Fails", width=7, font=("TkDefaultFont", 9, "bold")).pack(side="left")
        ttk.Label(hdr, text="Status", width=10, font=("TkDefaultFont", 9, "bold")).pack(side="left")
        ttk.Label(hdr, text="Time", width=8, font=("TkDefaultFont", 9, "bold")).pack(side="left")
        ttk.Label(hdr, text="Actions", font=("TkDefaultFont", 9, "bold")).pack(side="right")

        list_container = ttk.Frame(workers_sec)
        list_container.pack(fill="both", expand=True)

        canvas = tk.Canvas(list_container, highlightthickness=0)
        scrollbar = ttk.Scrollbar(list_container, orient="vertical", command=canvas.yview)
        self.rows_frame = ttk.Frame(canvas)

        self.rows_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas_win = canvas.create_window((0, 0), window=self.rows_frame, anchor="nw")
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(canvas_win, width=e.width),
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

        canvas.bind("<MouseWheel>", _on_mousewheel)
        canvas.bind("<Button-4>", _on_mousewheel)
        canvas.bind("<Button-5>", _on_mousewheel)

        for task_id, tinfo in self.tasks.items():
            self._create_task_row(task_id, tinfo)

        # 2) Live Worker Output / Data Inspector Section
        inspector_sec = ttk.LabelFrame(
            paned, text="Live Worker Output & Disk Data Inspector", padding=8
        )
        paned.add(inspector_sec, weight=2)

        insp_bar = ttk.Frame(inspector_sec)
        insp_bar.pack(fill="x", pady=(0, 6))

        self.inspector_title = ttk.Label(
            insp_bar, text="Selected Task: None", font=("TkDefaultFont", 9, "bold")
        )
        self.inspector_title.pack(side="left")

        ttk.Button(
            insp_bar, text="Open Folder", command=self._open_selected_folder
        ).pack(side="right", padx=(6, 0))
        ttk.Button(
            insp_bar, text="Refresh Now", command=self._refresh_inspector
        ).pack(side="right", padx=(6, 0))
        ttk.Checkbutton(
            insp_bar,
            text="Auto-refresh (1s)",
            variable=self.auto_refresh_var,
        ).pack(side="right")

        self.notebook = ttk.Notebook(inspector_sec)
        self.notebook.pack(fill="both", expand=True)

        # Tab 1: CSV Results Table
        csv_tab = ttk.Frame(self.notebook)
        self.notebook.add(csv_tab, text="Saved Results CSV (*_results.txt)")

        self.csv_info_label = ttk.Label(csv_tab, text="No results written to disk yet.")
        self.csv_info_label.pack(anchor="w", padx=4, pady=(4, 2))

        tree_frame = ttk.Frame(csv_tab)
        tree_frame.pack(fill="both", expand=True)

        self.csv_tree = ttk.Treeview(tree_frame, show="headings")
        csv_vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.csv_tree.yview)
        csv_hsb = ttk.Scrollbar(tree_frame, orient="horizontal", command=self.csv_tree.xview)
        self.csv_tree.configure(yscrollcommand=csv_vsb.set, xscrollcommand=csv_hsb.set)

        self.csv_tree.grid(row=0, column=0, sticky="nsew")
        csv_vsb.grid(row=0, column=1, sticky="ns")
        csv_hsb.grid(row=1, column=0, sticky="ew")
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)

        # Tab 2: Error / Debug Log
        log_tab = ttk.Frame(self.notebook)
        self.notebook.add(log_tab, text="ngspice Debug / Error Log")

        self.log_text = tk.Text(log_tab, wrap="none", state="disabled", font=("Courier", 9))
        log_vsb = ttk.Scrollbar(log_tab, orient="vertical", command=self.log_text.yview)
        log_hsb = ttk.Scrollbar(log_tab, orient="horizontal", command=self.log_text.xview)
        self.log_text.configure(yscrollcommand=log_vsb.set, xscrollcommand=log_hsb.set)

        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_vsb.grid(row=0, column=1, sticky="ns")
        log_hsb.grid(row=1, column=0, sticky="ew")
        log_tab.rowconfigure(0, weight=1)
        log_tab.columnconfigure(0, weight=1)

        # Tab 3: Task Details & Skip Breakdown
        meta_tab = ttk.Frame(self.notebook)
        self.notebook.add(meta_tab, text="Task Info & Skip Reasons")

        self.meta_text = tk.Text(meta_tab, wrap="word", state="disabled", font=("Courier", 9))
        self.meta_text.pack(fill="both", expand=True)

        # --- Footer Controls ---
        ttk.Separator(self.root, orient="horizontal").pack(fill="x")
        footer = ttk.Frame(self.root, padding=10)
        footer.pack(fill="x")

        self.stop_all_btn = ttk.Button(
            footer, text="Stop All Workers", command=self._stop_all_workers
        )
        self.stop_all_btn.pack(side="left")

        ttk.Checkbutton(
            footer,
            text="Auto-close when all tasks finish",
            variable=self.auto_close_var,
        ).pack(side="left", padx=(14, 0))

        self.continue_btn = ttk.Button(
            footer,
            text="Running...",
            state="disabled",
            command=self._finish_and_close,
        )
        self.continue_btn.pack(side="right")

    def _create_task_row(self, task_id: int, tinfo: dict) -> None:
        row = ttk.Frame(self.rows_frame, padding=(4, 3))
        row.pack(fill="x", pady=1)

        ttk.Label(row, text=f"#{task_id}", width=7).pack(side="left")

        corner_lbl = ttk.Label(row, text=tinfo["pvt_label"], width=34, anchor="w")
        corner_lbl.pack(side="left")

        prog_wrap = ttk.Frame(row, width=185)
        prog_wrap.pack(side="left", padx=(6, 6))

        pbar_var = tk.DoubleVar(value=0.0)
        pbar = ttk.Progressbar(
            prog_wrap,
            variable=pbar_var,
            maximum=max(1, tinfo["target"]),
            length=125,
            mode="determinate",
        )
        pbar.pack(side="left")

        count_lbl = ttk.Label(prog_wrap, text=f"0/{tinfo['target']}", width=8, anchor="e")
        count_lbl.pack(side="left", padx=(4, 0))

        fails_lbl = ttk.Label(row, text="0", width=7, anchor="w")
        fails_lbl.pack(side="left")

        status_lbl = tk.Label(
            row,
            text="Queued",
            width=10,
            anchor="w",
            fg=self.STATUS_COLORS["Queued"],
            font=("TkDefaultFont", 9, "bold"),
        )
        status_lbl.pack(side="left")

        time_lbl = ttk.Label(row, text="-", width=8, anchor="w")
        time_lbl.pack(side="left")

        btn_box = ttk.Frame(row)
        btn_box.pack(side="right")

        inspect_btn = ttk.Button(
            btn_box,
            text="View Data",
            width=10,
            command=lambda tid=task_id: self._select_task(tid),
        )
        inspect_btn.pack(side="left", padx=(0, 4))

        stop_btn = ttk.Button(
            btn_box,
            text="Stop",
            width=7,
            command=lambda tid=task_id: self._stop_single_worker(tid),
        )
        stop_btn.pack(side="left")

        tinfo["widgets"] = {
            "row": row,
            "pbar_var": pbar_var,
            "count_lbl": count_lbl,
            "fails_lbl": fails_lbl,
            "status_lbl": status_lbl,
            "time_lbl": time_lbl,
            "stop_btn": stop_btn,
        }

    def _stop_single_worker(self, task_id: int) -> None:
        ev = self._stop_events.get(task_id)
        if ev is not None:
            ev.set()
        tinfo = self.tasks.get(task_id)
        if tinfo and tinfo["status"] in ("Queued", "Running"):
            tinfo["widgets"]["stop_btn"].configure(state="disabled", text="Stopping")
            tinfo["widgets"]["status_lbl"].configure(text="Stopping...", fg="#d97706")

    def _stop_all_workers(self) -> None:
        self.stop_all_btn.configure(state="disabled")
        for tid in self.tasks:
            self._stop_single_worker(tid)

    def _select_task(self, task_id: int) -> None:
        self.selected_task_id = task_id
        self._refresh_inspector()

    def _open_selected_folder(self) -> None:
        if self.selected_task_id is None:
            return
        tinfo = self.tasks[self.selected_task_id]
        folder = str(Path(tinfo["result_file"]).resolve().parent)
        try:
            sys_name = platform.system()
            if sys_name == "Windows":
                os.startfile(folder)
            elif sys_name == "Darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception as exc:
            messagebox.showerror("Open Folder Failed", str(exc))

    def _refresh_inspector(self) -> None:
        if self.selected_task_id is None:
            return
        tinfo = self.tasks[self.selected_task_id]
        self.inspector_title.configure(
            text=f"Inspecting Task #{tinfo['task_id']} — {tinfo['pvt_label']} [{tinfo['status']}]"
        )

        # 1) Refresh CSV Results Table
        res_path = Path(tinfo["result_file"])
        if res_path.is_file():
            try:
                with res_path.open("r", encoding="utf-8", newline="") as f:
                    reader = csv.reader(f, delimiter=";")
                    rows = list(reader)
                if rows:
                    headers = rows[0]
                    data_rows = rows[1:]
                    self.csv_info_label.configure(
                        text=f"File: {res_path.name}  |  Saved valid rows: {len(data_rows)}"
                    )
                    if list(self.csv_tree["columns"]) != headers:
                        self.csv_tree["columns"] = headers
                        for col in headers:
                            self.csv_tree.heading(col, text=col)
                            self.csv_tree.column(col, width=115, minwidth=70, stretch=False)
                    self.csv_tree.delete(*self.csv_tree.get_children())
                    # Show most recent 200 rows to keep UI responsive
                    for r in data_rows[-200:]:
                        self.csv_tree.insert("", "end", values=r)
                    children = self.csv_tree.get_children()
                    if children:
                        self.csv_tree.see(children[-1])
                else:
                    self.csv_info_label.configure(text=f"File {res_path.name} is empty.")
            except Exception as exc:
                self.csv_info_label.configure(text=f"Reading CSV: {exc}")
        else:
            self.csv_tree.delete(*self.csv_tree.get_children())
            self.csv_info_label.configure(
                text=f"Waiting for first completed batch ({res_path.name} not created yet)..."
            )

        # 2) Refresh Debug / Error Log
        dbg_path = Path(tinfo["debug_file"])
        if dbg_path.is_file():
            try:
                content = dbg_path.read_text(encoding="utf-8", errors="replace")
            except Exception as exc:
                content = f"Could not read debug log: {exc}"
        else:
            content = "No error/debug log generated for this task."

        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", content)
        self.log_text.configure(state="disabled")

        # 3) Refresh Metadata & Skip Reasons
        skip_lines = (
            "\n".join(f"  - {k}: {v}" for k, v in tinfo["skip_reasons"].items())
            if tinfo["skip_reasons"]
            else "  None"
        )
        meta_content = (
            f"Task ID      : {tinfo['task_id']}\n"
            f"PVT Corner   : {tinfo['pvt_label']}\n"
            f"Status       : {tinfo['status']}\n"
            f"Valid Runs   : {tinfo['valid']} / {tinfo['target']}\n"
            f"Failures     : {tinfo['fails']}\n"
            f"Batches Run  : {tinfo['batch']}\n"
            f"Results File : {tinfo['result_file']}\n"
            f"Debug File   : {tinfo['debug_file']}\n\n"
            f"Skip Breakdown:\n{skip_lines}\n"
        )
        self.meta_text.configure(state="normal")
        self.meta_text.delete("1.0", "end")
        self.meta_text.insert("1.0", meta_content)
        self.meta_text.configure(state="disabled")

    def _poll_updates(self) -> None:
        now = time.time()
        inspector_dirty = False

        # Drain all pending worker status messages
        while True:
            try:
                msg = self._progress_queue.get_nowait()
            except queue.Empty:
                break

            tid = msg.get("task_id")
            if tid not in self.tasks:
                continue

            tinfo = self.tasks[tid]
            w = tinfo["widgets"]

            if "status" in msg:
                new_status = msg["status"]
                if new_status == "Running" and tinfo["start_ts"] is None:
                    tinfo["start_ts"] = now
                if new_status in ("Done", "Stopped", "Error"):
                    if tinfo["start_ts"] is None:
                        tinfo["start_ts"] = now
                    tinfo["end_ts"] = now
                    w["stop_btn"].configure(state="disabled")
                tinfo["status"] = new_status
                w["status_lbl"].configure(
                    text=new_status,
                    fg=self.STATUS_COLORS.get(new_status, "#111827"),
                )

            if "valid" in msg:
                tinfo["valid"] = msg["valid"]
            if "fails" in msg:
                tinfo["fails"] = msg["fails"]
            if "batch" in msg:
                tinfo["batch"] = msg["batch"]
            if "skip_reasons" in msg:
                tinfo["skip_reasons"] = msg["skip_reasons"]
            if "result_file" in msg:
                tinfo["result_file"] = msg["result_file"]
            if "debug_file" in msg:
                tinfo["debug_file"] = msg["debug_file"]

            w["pbar_var"].set(tinfo["valid"])
            w["count_lbl"].configure(text=f"{tinfo['valid']}/{tinfo['target']}")
            w["fails_lbl"].configure(text=str(tinfo["fails"]))

            if tid == self.selected_task_id:
                inspector_dirty = True

        # Update elapsed timers & overall progress bar
        total_valid = 0
        total_target = 0
        total_fails = 0
        active_cnt = 0
        finished_cnt = 0

        for tinfo in self.tasks.values():
            total_valid += tinfo["valid"]
            total_target += tinfo["target"]
            total_fails += tinfo["fails"]
            if tinfo["status"] == "Running":
                active_cnt += 1
            elif tinfo["status"] in ("Done", "Stopped", "Error"):
                finished_cnt += 1

            if tinfo["start_ts"] is not None:
                end_t = tinfo["end_ts"] if tinfo["end_ts"] is not None else now
                tinfo["widgets"]["time_lbl"].configure(text=f"{end_t - tinfo['start_ts']:.1f}s")

        self.overall_progress_var.set(total_valid)
        self.overall_label.configure(
            text=(
                f"Valid Runs: {total_valid}/{total_target}   |   "
                f"Tasks: {finished_cnt}/{len(self.tasks)} finished ({active_cnt} active)   |   "
                f"Failures/Skips: {total_fails}"
            )
        )
        self.elapsed_label.configure(text=f"Elapsed: {now - self._start_time:.1f}s")

        if inspector_dirty or (
            self.auto_refresh_var.get() and (now - self._last_auto_refresh) >= 1.0
        ):
            self._last_auto_refresh = now
            self._refresh_inspector()

        if self._pool_done:
            self.stop_all_btn.configure(state="disabled")
            self.continue_btn.configure(state="normal", text="Continue to Results")
            self._refresh_inspector()
            if self._pool_error is not None:
                messagebox.showerror("Worker Pool Error", str(self._pool_error))
                self._finish_and_close()
                return
            if self.auto_close_var.get():
                self._finish_and_close()
                return
        else:
            self._after_id = self.root.after(120, self._poll_updates)

    def _run_pool_thread(self) -> None:
        packed_inputs = [
            (
                self.worker_fn,
                item,
                self._progress_queue,
                self._stop_events[item[0]],
            )
            for item in self.worker_inputs
        ]
        try:
            with mp.Pool(self.pool_size) as pool:
                self.worker_outputs = pool.map(_monitored_worker_entry, packed_inputs)
        except Exception as exc:
            self._pool_error = exc
        finally:
            self._pool_done = True

    def _on_window_close(self) -> None:
        if not self._pool_done:
            if not messagebox.askyesno(
                "Simulations Still Running",
                "Stop all running workers and return partial results?",
            ):
                return
            self._stop_all_workers()
            # Wait briefly for workers to terminate ngspice and flush partial CSVs
            deadline = time.time() + 5.0
            while not self._pool_done and time.time() < deadline:
                self.root.update()
                time.sleep(0.05)

        self._finish_and_close()

    def _finish_and_close(self) -> None:
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        try:
            self._manager.shutdown()
        except Exception:
            pass

    def run(self) -> list:
        if not self.worker_inputs:
            self._manager.shutdown()
            return []

        worker_thread = threading.Thread(target=self._run_pool_thread, daemon=True)
        worker_thread.start()

        self._after_id = self.root.after(100, self._poll_updates)
        self.root.mainloop()
        worker_thread.join(timeout=2.0)
        return self.worker_outputs or []