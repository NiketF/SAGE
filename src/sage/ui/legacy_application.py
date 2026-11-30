"""Tk compatibility view for historical developer tools."""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .. import __version__
from ..config import APP_NAME, APP_SUBTITLE, MIN_WINDOW_SIZE, WINDOW_SIZE
from ..services.evidence import format_bytes
from .application import SORT_MODES, SageController
from .assistant_panel import AssistantPanel
from .styles import ACCENT, SURFACE, TEXT, TEXT_SECONDARY, configure_styles
from .tree_panel import TreePanel


class SageApplication(SageController, tk.Tk):
    _messages = messagebox
    _folders = filedialog
    _input = simpledialog

    def __init__(self) -> None:
        super().__init__()
        self.title(f"{APP_NAME} {__version__} — {APP_SUBTITLE}")
        self.geometry(WINDOW_SIZE)
        self.minsize(*MIN_WINDOW_SIZE)
        configure_styles(ttk.Style(self))

        self._initialize_controller()
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _bring_to_front(self) -> None:
        """Make the post-UAC window visible instead of leaving it behind the caller."""
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()


    def _build_ui(self) -> None:
        header = ttk.Frame(self, style="Header.TFrame", padding=(18, 12))
        header.pack(fill="x")
        ttk.Label(header, text=APP_NAME, style="App.TLabel").pack(side="left")
        ttk.Label(header, text=APP_SUBTITLE, style="Subtitle.TLabel").pack(
            side="left", padx=(12, 0), pady=(4, 0)
        )
        self.scan_button = ttk.Button(header, text="Scan drive", style="Accent.TButton", command=self._start_scan)
        self.scan_button.pack(side="right")
        self.drive_var = tk.StringVar()
        self.drive_box = ttk.Combobox(
            header, textvariable=self.drive_var, state="readonly", width=26
        )
        self.drive_box.pack(side="right", padx=(8, 10))
        self.drive_box.bind("<<ComboboxSelected>>", self._on_drive_changed)
        ttk.Label(header, text="Drive", style="HeaderField.TLabel").pack(side="right")

        self._info_frame = ttk.Frame(self, style="Header.TFrame", padding=(18, 2, 18, 8))
        self._info_frame.pack(fill="x")
        self._info_frame.columnconfigure(0, weight=1)
        self._info_drive_var = tk.StringVar(value="Scan a drive to see its totals")
        metrics = ttk.Frame(self._info_frame, style="Header.TFrame")
        metrics.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        ttk.Label(metrics, textvariable=self._info_drive_var,
                  style="HeaderInfo.TLabel", anchor="center").grid(
            row=0, column=0, columnspan=5, sticky="ew", pady=(0, 6))
        self._metric_vars = {key: tk.StringVar(value='-') for key in
                             ("capacity", "used", "free", "logical", "allocated")}
        for column, (key, label) in enumerate((
            ("capacity", "Drive Capacity"), ("used", "Used on Drive"), ("free", "Free on Drive"),
            ("logical", "File Size (scan)"), ("allocated", "Space Used (scan)"),
        )):
            metrics.columnconfigure(column, weight=1, uniform="metrics")
            ttk.Label(metrics, text=label, style="HeaderInfo.TLabel", anchor="center").grid(
                row=1, column=column, sticky="ew")
            ttk.Label(metrics, textvariable=self._metric_vars[key],
                      style="HeaderField.TLabel", font=("Segoe UI Semibold", 18),
                      width=1, anchor="center").grid(
                row=2, column=column, sticky="ew", pady=(2, 0))
        charts = ttk.Frame(self._info_frame, style="Header.TFrame")
        charts.grid(row=0, column=1, sticky="nsew")
        ttk.Label(charts, text='Drives: blue = used | green = free',
                  style="HeaderInfo.TLabel").pack(anchor="center")
        self._space_canvas = tk.Canvas(charts, width=306, height=68,
                                       highlightthickness=0, background=SURFACE)
        self._space_canvas.pack(fill="x")
        self._space_scrollbar = ttk.Scrollbar(charts, orient="horizontal",
                                              command=self._space_canvas.xview)
        self._space_canvas.configure(xscrollcommand=self._space_scrollbar.set)
        self._space_canvas.bind("<Configure>", lambda event: self._render_drive_space())

        ttk.Separator(self, orient="horizontal").pack(fill="x")

        progress_row = ttk.Frame(self, padding=(18, 8, 18, 8))
        progress_row.pack(fill="x")
        self.progress_phase = tk.StringVar(value="Ready to scan")
        self.progress_detail = tk.StringVar(value="")
        ttk.Label(progress_row, textvariable=self.progress_phase, style="Muted.TLabel", width=26).pack(side="left")
        ttk.Label(progress_row, textvariable=self.progress_detail, style="Muted.TLabel", width=24, anchor="e").pack(side="right")
        self.progress_bar = ttk.Progressbar(progress_row, mode="determinate", maximum=100)
        self.progress_bar.pack(side="left", fill="x", expand=True, padx=(8, 12))

        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        left = ttk.Frame(panes, style="Card.TFrame", padding=1)
        right = ttk.Frame(panes, style="Card.TFrame", padding=1)
        panes.add(left, weight=3)
        panes.add(right, weight=2)
        left.rowconfigure(2, weight=1)
        left.columnconfigure(0, weight=1)
        left_header = ttk.Frame(left, style="Surface.TFrame")
        left_header.grid(row=0, column=0, sticky="ew")
        left_header.columnconfigure(0, weight=1)
        ttk.Label(left_header, text="Drive contents", style="Section.TLabel", padding=(16, 12, 16, 10)).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(left_header, text="Sort by", style="SurfaceMuted.TLabel").grid(
            row=0, column=1, padx=(0, 6))
        self._sort_var = tk.StringVar(value="Name: A to Z")
        self._sort_box = ttk.Combobox(
            left_header, textvariable=self._sort_var, state="readonly", width=25,
            values=list(SORT_MODES),
        )
        self._sort_box.grid(row=0, column=2, padx=(0, 8), pady=(4, 4))
        self._sort_box.bind("<<ComboboxSelected>>", self._on_sort_changed)
        ttk.Separator(left, orient="horizontal").grid(row=1, column=0, sticky="ew")
        self.tree_panel = TreePanel(left, on_sort=self._sync_sort)
        self.tree_panel.grid(row=2, column=0, sticky="nsew")
        self.tree_panel.tree.bind("<<TreeviewSelect>>", self._on_tree_selected)
        self.tree_panel.tree.bind("<Button-3>", self._show_tree_menu)
        self.tree_panel.tree.bind("<Double-1>", self._open_on_double_click)
        self.tree_panel.tree.bind("<Control-c>", self._copy_selection)
        self.tree_panel.tree.bind("<Control-x>", self._cut_selection)
        self.tree_panel.tree.bind("<Control-v>", self._paste_selection)
        self.tree_panel.tree.bind("<Delete>", self._recycle_selection)
        self.tree_panel.tree.bind("<F2>", self._rename_selection)
        self._tree_menu = tk.Menu(self, tearoff=False)
        self._changes_banner = ttk.Frame(left, padding=(12, 6))
        self._changes_var = tk.StringVar()
        ttk.Label(self._changes_banner, textvariable=self._changes_var, wraplength=650).pack(side="left", fill="x", expand=True)
        ttk.Button(self._changes_banner, text="Refresh analysis", command=self._start_scan).pack(side="right")
        self.assistant_panel = AssistantPanel(right, self._answer, on_cancel=self._cancel_answer, suggest=self._path_suggestions)
        self.assistant_panel.pack(fill="both", expand=True)

        self.status_var = tk.StringVar(value="Ready")
        footer = ttk.Frame(self)
        footer.pack(fill="x", padx=18, pady=(2, 6))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status_var, style="Status.TLabel").grid(
            row=0, column=0, sticky="ew"
        )


    def _show_tree_menu(self, event: tk.Event) -> None:
        iid = self.tree_panel.tree.identify_row(event.y)
        if not iid:
            return
        if iid not in self.tree_panel.tree.selection():
            self.tree_panel.tree.selection_set(iid)
        paths = self._selected_paths()
        selected = bool(paths) and not self._file_operation_running
        self._show_sage_menu(event, paths, selected)


    def _show_sage_menu(self, event, paths, selected):
        menu = self._tree_menu
        menu.delete(0, "end")
        menu.add_command(label="Ask SAGE", command=lambda: self._on_tree_ask_sage(paths[0]), state="normal" if len(paths) == 1 and selected else "disabled")
        menu.add_separator()
        menu.add_command(label="Open", command=self._open_selection, state="normal" if selected else "disabled")
        menu.add_command(label="Show in Explorer", command=self._reveal_selection, state="normal" if selected else "disabled")
        menu.add_command(label="Copy path", command=self._copy_path, state="normal" if selected else "disabled")
        menu.add_separator()
        menu.add_command(label="Copy", command=self._copy_selection, state="normal" if selected else "disabled")
        menu.add_command(label="Cut", command=self._cut_selection, state="normal" if selected else "disabled")
        menu.add_command(label="Paste", command=self._paste_selection,
                         state="normal" if self._clipboard_paths and not self._file_operation_running else "disabled")
        menu.add_command(label="Copy to…", command=self._copy_to, state="normal" if selected else "disabled")
        menu.add_command(label="Move to…", command=self._move_to, state="normal" if selected else "disabled")
        menu.add_separator()
        menu.add_command(label="Rename…", command=self._rename_selection,
                         state="normal" if len(paths) == 1 and selected else "disabled")
        menu.add_command(label="Send to Recycle Bin…", command=self._recycle_selection,
                         state="normal" if selected else "disabled")
        menu.add_separator()
        menu.add_command(label="Properties", command=self._properties_selection,
                         state="normal" if len(paths) == 1 and selected else "disabled")
        menu.add_separator()
        native_available = selected and len({os.path.normcase(os.path.dirname(p)) for p in paths}) == 1
        menu.add_command(label="More Windows options", command=lambda: self._show_native_menu(paths, event),
                         state="normal" if native_available else "disabled")
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()


    def _open_on_double_click(self, event: tk.Event) -> None:
        iid = self.tree_panel.tree.identify_row(event.y)
        result = self._result
        if not iid.startswith("frn:") or result is None:
            return
        record = result.records.get(int(iid.split(":", 1)[1]))
        if record and not record.is_directory:
            self.tree_panel.tree.selection_set(iid)
            self._open_selection()


    def _render_drive_space(self) -> None:
        """Draw read-only used/free pies using the existing background capacity data."""
        canvas = self._space_canvas
        canvas.delete("all")
        width = max(306, len(self._volumes) * 102)
        canvas.configure(scrollregion=(0, 0, width, 68))
        if width > canvas.winfo_width():
            self._space_scrollbar.pack(fill="x")
        else:
            self._space_scrollbar.pack_forget()
        if not self._volumes:
            canvas.create_text(153, 38, text="No fixed NTFS drives found", fill=TEXT_SECONDARY)
        for index, volume in enumerate(self._volumes.values()):
            x = index * 102 + 51
            capacity = self._drive_capacity.get(volume.drive)
            tag = f"drive:{volume.drive}"
            if capacity is None or capacity[0] <= 0:
                canvas.create_text(x, 10, text=volume.drive, fill=TEXT, tags=tag)
                canvas.create_oval(x - 36, 20, x + 36, 48, fill="#E0E0E0", outline="", tags=tag)
                canvas.create_text(x, 62, text="Unavailable", fill=TEXT_SECONDARY,
                                   font=("Segoe UI", 9), tags=tag)
                continue
            total, used, free = capacity
            fraction = max(0, min(1, free / total))
            canvas.create_text(x, 10, text=f"{volume.drive} | {fraction * 100:.1f}% free",
                               fill=TEXT, font=("Segoe UI", 8), tags=tag)
            # Two ellipse layers give a shallow 3D appearance without a plotting dependency.
            for offset, blue, green in ((6, "#084B86", "#176841"), (0, ACCENT, "#26945D")):
                box = (x - 36, 20 + offset, x + 36, 48 + offset)
                canvas.create_oval(*box, fill=blue, outline="", tags=(tag, "used"))
                if fraction == 1:
                    canvas.create_oval(*box, fill=green, outline="", tags=(tag, "free"))
                elif fraction > 0:
                    canvas.create_arc(*box, start=90, extent=fraction * 360, style="pieslice",
                                      fill=green, outline="", tags=(tag, "free"))
            canvas.create_text(x, 62, text=f"{format_bytes(free)} free", fill=TEXT_SECONDARY,
                               font=("Segoe UI Semibold", 9), tags=tag)
