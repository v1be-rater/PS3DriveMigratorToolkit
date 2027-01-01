#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""PS3 Drive Migrator — Windows GUI launcher.

A Tkinter/ttk utility for PS3 internal HDD -> larger SSD migration with a PC-side
PS3 UFS2 formatter, pre-boot filesystem audit and raw/decrypted disk backups.

Run via run_gui.cmd (uses pythonw, self-elevates with one UAC prompt) or gui.pyw.
All destructive disk work is delegated to ps3_drive_migrator.py / preboot_audit.py.
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

HERE = Path(__file__).resolve().parent
TOOL = HERE / "ps3_drive_migrator.py"
AUDIT = HERE / "preboot_audit.py"
SETTINGS = HERE / "gui_settings.json"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import gui_core as C

FONT = "Segoe UI"
MONO = "Cascadia Mono"

# Windows DPI awareness (before Tk creates any window) so text is crisp on 125%/150%.
if C.IS_WIN:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


THEMES = {
    "light": {
        "bg": "#f3f5f8", "surface": "#ffffff", "surface_alt": "#f8fafc",
        "border": "#d8dee7", "text": "#16202c", "muted": "#5b6b7d",
        "accent": "#0b63ce", "accent_hover": "#0a55b2", "accent_fg": "#ffffff",
        "danger": "#c52626", "danger_hover": "#a71d1d", "warn_bg": "#fff6e5",
        "warn_fg": "#8a5300", "warn_border": "#f0cb84",
        "ok": "#147a46", "ok_bg": "#e9f7ef", "err": "#c52626", "err_bg": "#fdecec",
        "log_bg": "#ffffff", "log_fg": "#1f2933", "sel": "#d6e7ff",
        "check": "#0b63ce", "check_bg": "#ffffff",
    },
    "dark": {
        "bg": "#161b22", "surface": "#1e252e", "surface_alt": "#232c37",
        "border": "#354252", "text": "#e6edf3", "muted": "#9aa9ba",
        "accent": "#4493f8", "accent_hover": "#5aa2fb", "accent_fg": "#0d1117",
        "danger": "#f06a6a", "danger_hover": "#d95353", "warn_bg": "#3b2d18",
        "warn_fg": "#ffce7a", "warn_border": "#6b5126",
        "ok": "#56d364", "ok_bg": "#163423", "err": "#f06a6a", "err_bg": "#3d1e20",
        "log_bg": "#10151b", "log_fg": "#d6e2ee", "sel": "#26416b",
        "check": "#4493f8", "check_bg": "#1e252e",
    },
}


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate_if_needed() -> bool:
    """Return True if admin. Otherwise relaunch elevated and return False."""
    if is_admin():
        return True
    # Don't show a second error if the UAC prompt was cancelled — the GUI already did.
    if getattr(sys, "frozen", False) or "--elevated-attempt" in sys.argv:
        return False
    exe = sys.executable
    pw = Path(exe).with_name("pythonw.exe")
    if pw.exists() and Path(exe).name.lower() != "pythonw.exe":
        exe = str(pw)
    try:
        params = subprocess.list2cmdline([str(Path(__file__).resolve()), "--elevated-attempt"] + sys.argv[1:])
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, str(HERE), 1)
        if rc <= 32:
            return False
    except Exception:
        return False
    return False


class ToolTip:
    """Simple hover tooltip for ttk widgets."""

    def __init__(self, widget, text: str, delay: int = 450):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.tip = None
        self._after = None
        widget.bind("<Enter>", self._enter, add="+")
        widget.bind("<Leave>", self._leave, add="+")
        widget.bind("<ButtonPress>", self._leave, add="+")

    def _enter(self, _ev=None):
        self._leave()
        self._after = self.widget.after(self.delay, self._show)

    def _leave(self, _ev=None):
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except Exception:
                pass
            self._after = None
        if self.tip is not None:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None

    def _show(self):
        try:
            x = self.widget.winfo_rootx() + 20
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_geometry(f"+{x}+{y}")
            t = THEMES[getattr(self.widget, "_app_theme", "light")]
            tk.Label(self.tip, text=self.text, justify="left", wraplength=360,
                     font=(FONT, 9), bg=t["warn_bg"], fg=t["text"],
                     relief="solid", borderwidth=1, padx=8, pady=5).pack()
        except Exception:
            self.tip = None


class Card(ttk.Frame):
    """A bordered surface with a title and subtitle."""

    def __init__(self, master, title: str, subtitle: str = "", **kw):
        super().__init__(master, style="Card.TFrame", **kw)
        self.columnconfigure(0, weight=1)
        hdr = ttk.Frame(self, style="Card.TFrame")
        hdr.grid(row=0, column=0, sticky="ew", padx=14, pady=(11, 0))
        ttk.Label(hdr, text=title, style="CardTitle.TLabel").pack(side="left")
        if subtitle:
            ttk.Label(hdr, text="   " + subtitle, style="Muted.TLabel").pack(side="left")
        self.body = ttk.Frame(self, style="Card.TFrame")
        self.body.grid(row=1, column=0, sticky="ew", padx=14, pady=(8, 12))
        self.body.columnconfigure(0, weight=1)


class MigratorGUI(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"{C.APP_NAME} v{C.APP_VERSION}")
        # Fill the monitor (near full-screen, taskbar kept visible) with
        # larger, accessible spacing/text.
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        w = max(1080, sw - 16)
        h = max(900, sh - 52)
        self.geometry(f"{w}x{h}+8+0")
        self.minsize(1000, 820)
        try:
            self.tk.call("tk", "scaling", 1.25)
        except Exception:
            pass

        C.HERE = HERE
        defaults = C.default_paths(HERE)
        self.cfg = C.normalize_settings(C.load_settings(SETTINGS), defaults)
        self._app_theme = self.cfg["theme"]

        self.disk_rows: list[dict] = []
        self.disk_map: dict[str, dict] = {}
        self.bkp_map: dict[str, dict] = {}
        self.disk_flags: dict = {}
        self.running = False
        self.last_session: Path | None = None
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self._worker_proc: subprocess.Popen | None = None
        self._worker_lock = threading.Lock()
        self._cancel_flag: Path | None = None
        self._cancel_kind: str = ""  # graceful | terminate
        self._progress_tracker = None
        self._progress_text = None
        self._buttons: list[ttk.Button] = []
        self._action_buttons: list[ttk.Button] = []
        self._modal: tk.Toplevel | None = None
        self._disk_refresh_inflight = False
        self._disk_thread: threading.Thread | None = None
        self._env_report = C.environment_report(HERE)

        self._build_vars()
        self._setup_styles()
        self._build_ui()
        self._apply_theme(self._app_theme)
        self._source_mode_changed()
        self._refresh_key_status()
        self._refresh_reg_status()
        self._refresh_source_status()
        self._refresh_env_status()

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind_all("<Control-s>", lambda _e: self._save_cfg() if not self.running else None)
        self.bind_all("<Control-o>", lambda _e: self.open_session())
        self.bind_all("<Control-r>", lambda _e: self.refresh_disks() if not self.running else None)
        self.bind_all("<F1>", lambda _e: self.show_help())
        if C.IS_WIN:
            self.after(400, self._run_elevation)
        else:
            self.refresh_disks(initial=True, quiet=True)
        self.after(80, self._poll_queue)

    def _run_elevation(self):
        if is_admin():
            self._refresh_env_status()
            self.refresh_disks(initial=True, quiet=True)
            return
        if "--elevated-attempt" in sys.argv:
            messagebox.showerror(
                "Administrator required",
                "Raw disk access requires Administrator rights, but elevation did not grant them.\n\n"
                "Right-click run_gui.cmd → Run as administrator, or launch from an elevated terminal.",
                parent=self,
            )
            self._refresh_env_status()
            self.refresh_disks(initial=True, quiet=True)
            return
        # Ask once via UAC; the elevated child proceeds, this un-elevated shell exits.
        elevate_if_needed()
        self.destroy()

    # ───────────────────────────── variables ─────────────────────────────
    def _build_vars(self) -> None:
        c = self.cfg
        self.src_var = tk.StringVar(value=c["src"])
        self.src_disk_var = tk.StringVar(value="")
        self.key_var = tk.StringVar(value=c["key"])
        self.reg_var = tk.StringVar(value=c["reg"])
        self.crypto_var = tk.StringVar(value=c["crypto"])
        self.source_mode = tk.StringVar(value=c["source_mode"])
        self.base_var = tk.StringVar(value=c["base"])
        self.disk_var = tk.StringVar(value="")
        self.bkp_disk_var = tk.StringVar(value="")
        self.bkp_out_var = tk.StringVar(value="")
        self.verify_var = tk.BooleanVar(value=c["verify"])
        self.audit_var = tk.BooleanVar(value=c["audit"])
        self.force_var = tk.BooleanVar(value=c["force"])
        self.backup_decrypt_var = tk.BooleanVar(value=c["backup_decrypt"])
        self.theme_var = tk.StringVar(value=c["theme"])
        self.status_var = tk.StringVar(value="Ready")
        self.phase_var = tk.StringVar(value="")
        self.detail_var = tk.StringVar(value="")
        self.progress_pct_var = tk.StringVar(value="0%")
        self.env_var = tk.StringVar(value="")
        self.key_status_var = tk.StringVar(value="")
        self.reg_status_var = tk.StringVar(value="")
        self.src_status_var = tk.StringVar(value="")
        self.disk_detail_var = tk.StringVar(value="Select a target disk to see its details.")
        self.bkp_detail_var = tk.StringVar(value="")
        self.bkp_free_var = tk.StringVar(value="")
        self.target_warn_var = tk.StringVar(value="")

    # ───────────────────────────── styles ─────────────────────────────
    def _setup_styles(self) -> None:
        self.style = ttk.Style(self)
        base = "clam" if "clam" in self.style.theme_names() else "default"
        try:
            self.style.theme_use(base)
        except Exception:
            pass
        for name in ("TFrame", "Card.TFrame"):
            self.style.configure(name, borderwidth=0)
        self.style.configure("TLabel", font=(FONT, 11))
        self.style.configure("CardTitle.TLabel", font=(FONT, 12, "bold"))
        self.style.configure("Muted.TLabel", font=(FONT, 10))
        self.style.configure("CardMuted.TLabel", font=(FONT, 10))
        self.style.configure("Status.TLabel", font=(FONT, 10, "bold"))
        self.style.configure("HeaderTitle.TLabel", font=(FONT, 21, "bold"))
        self.style.configure("HeaderSub.TLabel", font=(FONT, 11))
        self.style.configure("TCheckbutton", font=(FONT, 11))
        self.style.configure("TRadiobutton", font=(FONT, 11))
        self.style.configure("TEntry", font=(FONT, 11), padding=5)
        self.style.configure("TCombobox", font=(FONT, 11), padding=5)
        self.style.configure("TButton", font=(FONT, 11), padding=(12, 7))
        self.style.configure("Primary.TButton", font=(FONT, 11, "bold"), padding=(14, 9))
        self.style.configure("Danger.TButton", font=(FONT, 11, "bold"), padding=(12, 7))
        self.style.configure("Small.TButton", font=(FONT, 10), padding=(8, 5))
        self.style.configure("TNotebook.Tab", font=(FONT, 10), padding=(12, 5))
        self.style.configure("LabelFrame.TLabelframe.Label", font=(FONT, 10, "bold"))
        self.style.configure("Horizontal.TProgressbar", thickness=18)

    def _apply_theme(self, name: str) -> None:
        t = THEMES.get(name, THEMES["light"])
        self._app_theme = name if name in THEMES else "light"
        self.configure(bg=t["bg"])
        s = self.style
        s.layout("TFrame", [("Frame.field", {"sticky": "nswe"})])
        s.layout("Card.TFrame", [("Frame.field", {"sticky": "nswe", "border": 1})])
        s.layout("Toolbar.TFrame", [("Frame.field", {"sticky": "nswe", "border": 1})])
        s.configure("TFrame", fieldbackground=t["bg"], bordercolor=t["bg"],
                    lightcolor=t["bg"], darkcolor=t["bg"])
        s.configure("Card.TFrame", fieldbackground=t["surface"], relief="solid", borderwidth=1,
                    bordercolor=t["border"], lightcolor=t["border"], darkcolor=t["border"])
        s.configure("TLabel", background=t["bg"], foreground=t["text"])
        s.map("TLabel", background=[("disabled", t["bg"])], foreground=[("disabled", t["muted"])])
        s.configure("CardTitle.TLabel", background=t["surface"], foreground=t["text"])
        s.configure("Muted.TLabel", background=t["bg"], foreground=t["muted"])
        s.configure("CardMuted.TLabel", background=t["surface"], foreground=t["muted"])
        s.configure("HeaderTitle.TLabel", background=t["surface"], foreground=t["text"])
        s.configure("HeaderSub.TLabel", background=t["surface"], foreground=t["muted"])
        s.configure("Toolbar.TFrame", fieldbackground=t["surface"], borderwidth=1,
                    relief="solid", bordercolor=t["border"], lightcolor=t["border"],
                    darkcolor=t["border"])
        s.configure("Toolbar.TLabel", background=t["surface"], foreground=t["muted"])
        s.map("Toolbar.TLabel", background=[("disabled", t["surface"])], foreground=[("disabled", t["muted"])])
        s.configure("Percent.TLabel", background=t["surface"], foreground=t["accent"],
                    font=(FONT, 22, "bold"))
        s.configure("Phase.TLabel", background=t["surface"], foreground=t["text"],
                    font=(FONT, 10))
        s.configure("Detail.TLabel", background=t["surface"], foreground=t["muted"],
                    font=(FONT, 9))
        s.configure("Status.TLabel", background=t["surface"], foreground=t["accent"])
        s.configure("TCheckbutton", background=t["surface"], foreground=t["text"])
        s.map("TCheckbutton", background=[("active", t["surface"])],
              foreground=[("disabled", t["muted"])],
              indicatorcolor=[("selected", t["check"]), ("!selected", t["check_bg"])])
        s.configure("TRadiobutton", background=t["surface"], foreground=t["text"])
        s.map("TRadiobutton", background=[("active", t["surface"])],
              foreground=[("disabled", t["muted"])],
              indicatorcolor=[("selected", t["check"]), ("!selected", t["check_bg"])])
        s.configure("TEntry", fieldbackground=t["surface"], foreground=t["text"],
                    bordercolor=t["border"], insertcolor=t["text"])
        s.map("TEntry", fieldbackground=[("disabled", t["surface_alt"])],
              foreground=[("disabled", t["muted"])])
        s.configure("TCombobox", fieldbackground=t["surface"], foreground=t["text"],
                    background=t["surface"], bordercolor=t["border"], arrowcolor=t["muted"])
        s.map("TCombobox", fieldbackground=[("readonly", t["surface"]), ("disabled", t["surface_alt"])],
              foreground=[("disabled", t["muted"])])
        s.configure("TButton", background=t["surface_alt"], foreground=t["text"],
                    bordercolor=t["border"], focuscolor=t["accent"])
        s.map("TButton", background=[("active", t["border"]), ("disabled", t["surface_alt"])],
              foreground=[("disabled", t["muted"])])
        s.configure("Primary.TButton", background=t["accent"], foreground=t["accent_fg"],
                    bordercolor=t["accent"])
        s.map("Primary.TButton", background=[("active", t["accent_hover"]), ("disabled", t["surface_alt"])],
              foreground=[("disabled", t["muted"])])
        s.configure("Danger.TButton", background=t["danger"], foreground="#ffffff",
                    bordercolor=t["danger"])
        s.map("Danger.TButton", background=[("active", t["danger_hover"]), ("disabled", t["surface_alt"])],
              foreground=[("disabled", t["muted"])])
        s.configure("Small.TButton", background=t["surface_alt"], foreground=t["text"],
                    bordercolor=t["border"])
        s.map("Small.TButton", background=[("active", t["border"]), ("disabled", t["surface_alt"])],
              foreground=[("disabled", t["muted"])])
        s.configure("TNotebook", background=t["bg"], borderwidth=0, tabmargins=(0, 0, 0, 0))
        s.configure("TNotebook.Tab", background=t["surface_alt"], foreground=t["muted"],
                    bordercolor=t["border"], padding=(14, 6), font=(FONT, 10, "bold"))
        s.map("TNotebook.Tab", background=[("selected", t["bg"])],
              foreground=[("selected", t["text"])])
        s.configure("Horizontal.TProgressbar", background=t["accent"],
                    troughcolor=t["border"], bordercolor=t["border"],
                    lightcolor=t["accent"], darkcolor=t["accent"])
        s.configure("Warn.TLabel", background=t["warn_bg"], foreground=t["warn_fg"],
                    padding=(6, 4))
        s.configure("Ok.TLabel", background=t["ok_bg"], foreground=t["ok"], padding=(6, 4))
        s.configure("Err.TLabel", background=t["err_bg"], foreground=t["err"], padding=(6, 4))
        self.option_add("*TCombobox*Listbox.background", t["surface"])
        self.option_add("*TCombobox*Listbox.foreground", t["text"])
        self.option_add("*TCombobox*Listbox.selectBackground", t["sel"])
        self.option_add("*TCombobox*Listbox.selectForeground", t["text"])
        self.log.configure(bg=t["log_bg"], fg=t["log_fg"], insertbackground=t["text"],
                           selectbackground=t["sel"])
        s.configure("Treeview", background=t["surface"], fieldbackground=t["surface"],
                    foreground=t["text"], bordercolor=t["border"], rowheight=22)
        s.map("Treeview", background=[("selected", t["sel"])], foreground=[("selected", t["text"])])
        s.configure("Treeview.Heading", background=t["surface_alt"], foreground=t["text"],
                    font=(FONT, 9, "bold"))
        s.configure("TScrollbar", background=t["surface_alt"], troughcolor=t["bg"],
                    bordercolor=t["border"], arrowcolor=t["text"])
        if hasattr(self, "btn_theme"):
            self.btn_theme.configure(text="☀ Light" if self._app_theme == "dark" else "☾ Dark")

    def _label_style(self, ok: bool | None) -> str:
        if ok is True:
            return "Ok.TLabel"
        if ok is False:
            return "Err.TLabel"
        return "CardMuted.TLabel"

    # ───────────────────────────── UI ─────────────────────────────
    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=(16, 12, 16, 10))
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        # header
        head = ttk.Frame(root, style="Toolbar.TFrame", padding=(14, 10))
        head.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        titlecol = ttk.Frame(head, style="Toolbar.TFrame")
        titlecol.pack(side="left")
        ttk.Label(titlecol, text="PS3 Drive Migrator", style="HeaderTitle.TLabel").pack(anchor="w")
        ttk.Label(titlecol, text="HDD → SSD migration · PC UFS2 formatter · backups",
                  style="HeaderSub.TLabel").pack(anchor="w")
        self.env_badge = ttk.Label(head, text="", style="Toolbar.TLabel")
        self.env_badge.pack(side="left", padx=(22, 0))
        ttk.Button(head, text="Help  F1", style="Small.TButton",
                   command=self.show_help).pack(side="right", padx=(6, 0))
        ttk.Button(head, text="Settings", style="Small.TButton",
                   command=self.open_settings_dialog).pack(side="right", padx=(6, 0))
        self.btn_theme = ttk.Button(head, text="☾ Dark", style="Small.TButton",
                                    command=self.toggle_theme)
        self.btn_theme.pack(side="right", padx=(6, 0))

        # tabbed workspace
        nb = ttk.Notebook(root)
        nb.grid(row=1, column=0, sticky="ew")
        self.tab_migrate = ttk.Frame(nb, padding=(0, 10))
        self.tab_backup = ttk.Frame(nb, padding=(0, 10))
        self.tab_tools = ttk.Frame(nb, padding=(0, 10))
        nb.add(self.tab_migrate, text="  Migrate  ")
        nb.add(self.tab_backup, text="  Backup  ")
        nb.add(self.tab_tools, text="  Tools & Sessions  ")
        self.notebook = nb
        for tab in (self.tab_migrate, self.tab_backup, self.tab_tools):
            tab.columnconfigure(0, weight=1)

        self._build_migrate_tab(self.tab_migrate)
        self._build_backup_tab(self.tab_backup)
        self._build_tools_tab(self.tab_tools)

        # progress + log (shared by all tabs)
        bottom = ttk.Frame(root)
        bottom.grid(row=2, column=0, sticky="nsew", pady=(10, 0))
        bottom.columnconfigure(0, weight=1)
        bottom.rowconfigure(2, weight=2)

        prog = Card(bottom, "Progress & log")
        prog.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        pb = prog.body
        pb.columnconfigure(0, weight=0)
        pb.columnconfigure(1, weight=1)
        self.pct_label = ttk.Label(pb, textvariable=self.progress_pct_var, style="Percent.TLabel", width=5)
        self.pct_label.grid(row=0, column=0, sticky="w", padx=(0, 10))
        right = ttk.Frame(pb, style="Card.TFrame")
        right.grid(row=0, column=1, columnspan=1, sticky="ew")
        right.columnconfigure(0, weight=1)
        right.columnconfigure(1, weight=0)
        self.phase_label = ttk.Label(right, textvariable=self.phase_var, style="Phase.TLabel")
        self.phase_label.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.detail_label = ttk.Label(right, textvariable=self.detail_var, style="Detail.TLabel")
        self.detail_label.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self.pbar = ttk.Progressbar(right, mode="determinate", maximum=100, length=400)
        self.pbar.grid(row=2, column=0, sticky="ew")
        self.btn_cancel = ttk.Button(right, text="Cancel", style="Danger.TButton",
                                     command=self.request_cancel, state="disabled", width=11)
        self.btn_cancel.grid(row=2, column=1, padx=(10, 0), sticky="e")
        ToolTip(self.btn_cancel, "Requests a graceful stop (engine rollback) first; "
                "a second click terminates a stuck non-engine step.")
        self.status_label = ttk.Label(right, textvariable=self.status_var, style="Status.TLabel")
        self.status_label.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))

        logbar = ttk.Frame(pb, style="Card.TFrame")
        logbar.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(6, 4))
        for label, cmd, tip in (
            ("Clear", self.clear_log, "Clear the log window"),
            ("Open session", self.open_session, "Open the latest session folder (Ctrl+O)"),
            ("Save log...", self.save_log, "Save the log window to a text file"),
            ("Copy log", self.copy_log, "Copy the entire log window to the clipboard"),
        ):
            b = ttk.Button(logbar, text=label, style="Small.TButton", command=cmd)
            b.pack(side="right", padx=(5, 0))
            ToolTip(b, tip)
            if label == "Open session":
                self.btn_open = b

        self.log = ScrolledText(bottom, height=13, wrap="word", state="disabled",
                                font=(MONO, 9), relief="solid", borderwidth=1)
        self.log.grid(row=2, column=0, sticky="nsew")
        self._log_lines: list[str] = []
        self.log_line(f"{C.APP_NAME} v{C.APP_VERSION} ready.")
        self.log_line("Tip: the target disk is erased. Keep the old PS3 HDD / a full backup until the console boots cleanly.")

    def _grid_field(self, parent, row: int, label: str, var: tk.StringVar,
                    browse, browse_text: str = "Browse...") -> ttk.Entry:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=3)
        entry = ttk.Entry(parent, textvariable=var)
        entry.grid(row=row, column=1, sticky="ew", pady=3)
        ttk.Button(parent, text=browse_text, style="Small.TButton",
                   command=browse).grid(row=row, column=2, padx=(8, 0), pady=3)
        return entry

    def _build_migrate_tab(self, tab) -> None:
        tab.rowconfigure(2, weight=0)
        tab.columnconfigure(0, weight=1)

        # Inputs card
        card = Card(tab, "1. Source & console keys")
        card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        b = card.body
        b.columnconfigure(1, weight=1)

        mode_row = ttk.Frame(b, style="Card.TFrame")
        mode_row.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        ttk.Label(mode_row, text="Source:", style="CardMuted.TLabel").pack(side="left", padx=(0, 8))
        for txt, val, tip in (
            ("Backup image (*.img)", "image", "Use a previously captured raw PS3 disk image (recommended — read-only and reliable)"),
            ("Live source disk", "disk", "Use the physical PS3 HDD connected to this PC (read-only; taken offline during migration)"),
        ):
            rb = ttk.Radiobutton(mode_row, text=txt, value=val, variable=self.source_mode,
                                 command=self._source_mode_changed)
            rb.pack(side="left", padx=(0, 14))
            ToolTip(rb, tip)

        self.src_image_row = ttk.Frame(b, style="Card.TFrame")
        self.src_image_row.grid(row=1, column=0, columnspan=3, sticky="ew")
        self.src_image_row.columnconfigure(1, weight=1)
        self.src_entry = self._grid_field(self.src_image_row, 0, "Source image:", self.src_var,
                                          self.browse_src)
        ToolTip(self.src_entry, "A full raw encrypted disk image made with Backup → Backup raw, or your original capture.")

        self.src_disk_row = ttk.Frame(b, style="Card.TFrame")
        self.src_disk_row.grid(row=1, column=0, columnspan=3, sticky="ew")
        self.src_disk_row.columnconfigure(1, weight=1)
        ttk.Label(self.src_disk_row, text="Source disk:").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        self.src_disk_cb = ttk.Combobox(self.src_disk_row, textvariable=self.src_disk_var, state="readonly")
        self.src_disk_cb.grid(row=0, column=1, sticky="ew", pady=3)
        self.src_disk_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_source_status())
        ttk.Button(self.src_disk_row, text="Refresh disks", style="Small.TButton",
                   command=self.refresh_disks).grid(row=0, column=2, padx=(8, 0), pady=3)

        self.src_status = ttk.Label(b, textvariable=self.src_status_var, style="CardMuted.TLabel",
                                    wraplength=900, justify="left")
        self.src_status.grid(row=2, column=0, columnspan=3, sticky="w", pady=(3, 2))

        self._grid_field(b, 3, "eid_root_key / HDD key:", self.key_var, self.browse_key)
        self.key_status = ttk.Label(b, textvariable=self.key_status_var, style="CardMuted.TLabel",
                                    wraplength=900, justify="left")
        self.key_status.grid(row=4, column=0, columnspan=3, sticky="w", pady=(2, 4))

        self._grid_field(b, 5, "xRegistry.sys:", self.reg_var, self.browse_reg)
        self.reg_status = ttk.Label(b, textvariable=self.reg_status_var, style="CardMuted.TLabel",
                                    wraplength=900, justify="left")
        self.reg_status.grid(row=6, column=0, columnspan=3, sticky="w", pady=(2, 2))

        cfr = ttk.Frame(b, style="Card.TFrame")
        cfr.grid(row=7, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Label(cfr, text="Crypto:", style="CardMuted.TLabel").pack(side="left", padx=(0, 8))
        self.crypto_cb = ttk.Combobox(cfr, textvariable=self.crypto_var, values=list(C.CRYPTO_CHOICES),
                                      state="readonly", width=9)
        self.crypto_cb.pack(side="left")
        self.crypto_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_source_status())
        ToolTip(self.crypto_cb, "auto detects NAND CBC-192 vs NOR/Slim XTS-128 from the source partition table; "
                "choose nand or nor explicitly when no source is selected.")

        # Target card
        card2 = Card(tab, "2. Target SSD & options")
        card2.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        b2 = card2.body
        b2.columnconfigure(1, weight=1)
        ttk.Label(b2, text="Target disk:").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        self.disk_cb = ttk.Combobox(b2, textvariable=self.disk_var, state="readonly")
        self.disk_cb.grid(row=0, column=1, sticky="ew", pady=3)
        self.disk_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_target_warning())
        ttk.Button(b2, text="Refresh disks", style="Small.TButton",
                   command=self.refresh_disks).grid(row=0, column=2, padx=(8, 0), pady=3)
        self.disk_detail = ttk.Label(b2, textvariable=self.disk_detail_var, style="CardMuted.TLabel",
                                     wraplength=920, justify="left")
        self.disk_detail.grid(row=1, column=0, columnspan=3, sticky="w", pady=(3, 2))
        self.target_warn = ttk.Label(b2, textvariable=self.target_warn_var, style="Warn.TLabel",
                                     wraplength=920, justify="left", padding=(6, 4))
        self.target_warn.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(2, 4))
        self.target_warn.grid_remove()

        self._grid_field(b2, 3, "Session base folder:", self.base_var, self.browse_base)

        opts = ttk.Frame(b2, style="Card.TFrame")
        opts.grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))
        for var, text, tip in (
            (self.verify_var, "Verify after copy", "Run a full read-only direct-verify after the migration (recommended)."),
            (self.audit_var, "Pre-boot filesystem audit", "Scan all CG bitmaps, cluster maps and the inode tree before booting the PS3."),
            (self.force_var, "Overwrite target (--force)", "Allow PC-formatting a target that is not blank."),
        ):
            cb = ttk.Checkbutton(opts, text=text, variable=var,
                                 command=self._refresh_verify_warning if var is self.verify_var else None)
            cb.pack(side="left", padx=(0, 18))
            ToolTip(cb, tip)
        self.verify_warning = ttk.Label(
            b2, style="Warn.TLabel", wraplength=920, justify="left", padding=(6, 4),
            text="⚠ Final verification is OFF. A completed copy is NOT a verified migration. "
                 "Keep the destination offline until full verification or rollback completes.")
        self.verify_warning.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        self._refresh_verify_warning()

        # Actions card
        act = Card(tab, "3. Run")
        act.grid(row=2, column=0, sticky="ew")
        af = act.body
        self.btn_all = ttk.Button(af, text="Format + Migrate SSD", style="Primary.TButton",
                                  command=lambda: self.start("all"))
        self.btn_all.pack(side="left", padx=(0, 8))
        ToolTip(self.btn_all, "PC-format the target (erase + fresh full-capacity PS3 UFS2 + VFLASH/CACHE copy), "
                "then migrate the source tree with verification and pre-boot audit.")
        for txt, kind, tip in (
            ("Format only", "format", "Write the PS3 partition table and fresh UFS2 to the target; no file copy."),
            ("Migrate only", "migrate", "Copy into an already PS3-prepared target."),
            ("Audit FS only", "audit", "Run preboot_audit.py against the target (read-only)."),
            ("Recover journal...", "recover", "Roll back an interrupted migration using its journal."),
        ):
            b = ttk.Button(af, text=txt, command=lambda k=kind: self.start(k))
            b.pack(side="left", padx=(0, 8))
            ToolTip(b, tip)
            self._action_buttons.append(b)
        self._buttons = [self.btn_all] + self._action_buttons

    def _build_backup_tab(self, tab) -> None:
        tab.columnconfigure(0, weight=1)
        card = Card(tab, "Backup a physical disk to an image")
        card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        b = card.body
        b.columnconfigure(1, weight=1)

        ttk.Label(b, text="Source disk:").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        self.bkp_cb = ttk.Combobox(b, textvariable=self.bkp_disk_var, state="readonly")
        self.bkp_cb.grid(row=0, column=1, sticky="ew", pady=3)
        self.bkp_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_backup_status())
        ttk.Button(b, text="Refresh disks", style="Small.TButton",
                   command=self.refresh_disks).grid(row=0, column=2, padx=(8, 0), pady=3)
        self.bkp_detail = ttk.Label(b, textvariable=self.bkp_detail_var, style="CardMuted.TLabel",
                                    wraplength=920, justify="left")
        self.bkp_detail.grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 3))

        self._grid_field(b, 2, "Output image:", self.bkp_out_var, self.browse_bkp_out)
        self.bkp_out_var.trace_add("write", lambda *_a: self._refresh_backup_status())
        self.bkp_free = ttk.Label(b, textvariable=self.bkp_free_var, style="CardMuted.TLabel",
                                  wraplength=920, justify="left")
        self.bkp_free.grid(row=3, column=0, columnspan=3, sticky="w", pady=(2, 6))

        bf = ttk.Frame(b, style="Card.TFrame")
        bf.grid(row=4, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(bf, text="Decrypt while capturing (requires key)",
                        variable=self.backup_decrypt_var,
                        command=self._refresh_backup_status).pack(side="left", padx=(0, 12))
        ttk.Label(bf, text="Crypto:", style="CardMuted.TLabel").pack(side="left", padx=(0, 6))
        ttk.Combobox(bf, textvariable=self.crypto_var, values=list(C.CRYPTO_CHOICES),
                     state="readonly", width=9).pack(side="left")

        act = ttk.Frame(b, style="Card.TFrame")
        act.grid(row=5, column=0, columnspan=3, sticky="w", pady=(10, 2))
        self.btn_bkp_raw = ttk.Button(act, text="Backup raw (encrypted)", style="Primary.TButton",
                                      command=lambda: self.start("backup-raw"))
        self.btn_bkp_raw.pack(side="left", padx=(0, 8))
        self.btn_bkp_dec = ttk.Button(act, text="Backup decrypted", command=lambda: self.start("backup-decrypt"))
        self.btn_bkp_dec.pack(side="left", padx=(0, 8))
        ToolTip(self.btn_bkp_raw, "Byte-identical raw encrypted capture. Needs no key, resumable "
                "(an existing partial image continues from its size).")
        ToolTip(self.btn_bkp_dec, "Captures and decrypts on the fly using your eid_root_key / derived key.")
        self._buttons += [self.btn_bkp_raw, self.btn_bkp_dec]

        card2 = Card(tab, "Offline tools (no disk writes)")
        card2.grid(row=1, column=0, sticky="ew")
        b2 = card2.body
        b2.columnconfigure(1, weight=1)
        self.dec_in_var = tk.StringVar(value="")
        self.dec_out_var = tk.StringVar(value="")
        self._grid_field(b2, 0, "Raw image:", self.dec_in_var, self.browse_dec_in)
        self._grid_field(b2, 1, "Plaintext output:", self.dec_out_var, self.browse_dec_out)
        dact = ttk.Frame(b2, style="Card.TFrame")
        dact.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.btn_decrypt = ttk.Button(dact, text="Decrypt existing image...",
                                      command=lambda: self.start("decrypt"))
        self.btn_decrypt.pack(side="left", padx=(0, 8))
        ToolTip(self.btn_decrypt, "Offline decrypt of a raw encrypted capture — no Administrator or disk access needed.")
        ttk.Label(dact, text="Runs ps3_drive_migrator.py decrypt-image with --crypto auto/nand/nor.",
                  style="CardMuted.TLabel").pack(side="left")
        self._buttons.append(self.btn_decrypt)

    def _build_tools_tab(self, tab) -> None:
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(3, weight=1)

        card = Card(tab, "Journal status & recovery", "for interrupted migrations")
        card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        b = card.body
        b.columnconfigure(1, weight=1)
        self.journal_var = tk.StringVar(value="")
        self._grid_field(b, 0, "Journal / session folder:", self.journal_var, self.browse_journal)
        jact = ttk.Frame(b, style="Card.TFrame")
        jact.grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.btn_jstatus = ttk.Button(jact, text="Check status", command=lambda: self.start("status"))
        self.btn_jstatus.pack(side="left", padx=(0, 8))
        self.btn_jresume = ttk.Button(jact, text="Resume verification...",
                                      command=lambda: self.start("resume-verification"))
        self.btn_jresume.pack(side="left", padx=(0, 8))
        self.btn_jrecover = ttk.Button(jact, text="Recover journal", style="Danger.TButton",
                                       command=lambda: self.start("recover"))
        self.btn_jrecover.pack(side="left")
        ToolTip(self.btn_jstatus, "Read the saved journal snapshot (no disk/key opened).")
        ToolTip(self.btn_jresume, "Restart full destination verification from a durable paused checkpoint. "
                "Uses fresh logs/marker, recopies no payload, and requires the destination to remain offline.")
        ToolTip(self.btn_jrecover, "Restore an unfinished destination from its journal. "
                "Keep the destination offline and do not reformat it first.")
        self._buttons += [self.btn_jstatus, self.btn_jresume, self.btn_jrecover]

        card2 = Card(tab, "Diagnostics & console helpers")
        card2.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        b2 = card2.body
        fact = ttk.Frame(b2, style="Card.TFrame")
        fact.grid(row=0, column=0, columnspan=3, sticky="w")
        self.btn_selftest = ttk.Button(fact, text="Run selftest", command=lambda: self.start("selftest"))
        self.btn_selftest.pack(side="left", padx=(0, 8))
        self.btn_info = ttk.Button(fact, text="List disks (info)", command=lambda: self.start("info"))
        self.btn_info.pack(side="left", padx=(0, 8))
        self._buttons += [self.btn_selftest, self.btn_info]
        ttk.Label(fact, text="Environment:", style="CardMuted.TLabel").pack(side="left", padx=(16, 6))
        self.env_status = ttk.Label(fact, textvariable=self.env_var, style="CardMuted.TLabel")
        self.env_status.pack(side="left")

        # push-registry
        pr = ttk.Frame(b2, style="Card.TFrame")
        pr.grid(row=1, column=0, columnspan=3, sticky="w", pady=(9, 0))
        ttk.Label(pr, text="Push xRegistry to PS3 over FTP (NOR consoles):",
                  style="CardMuted.TLabel").pack(side="left", padx=(0, 8))
        self.ps3_ip_var = tk.StringVar(value="")
        ttk.Entry(pr, textvariable=self.ps3_ip_var, width=18).pack(side="left", padx=(0, 6))
        self.btn_push = ttk.Button(pr, text="Push registry", style="Small.TButton",
                                   command=lambda: self.start("push-registry"))
        self.btn_push.pack(side="left")
        ToolTip(self.btn_push, "Restores xRegistry.sys (and optional atrac.bin) to /dev_flash2 on a NOR/Slim PS3 via webMAN FTP.")
        self._buttons.append(self.btn_push)

        # session history
        card3 = Card(tab, "Session history", "logs, NDJSON progress and journals")
        card3.grid(row=2, column=0, sticky="ew")
        b3 = card3.body
        b3.columnconfigure(0, weight=1)
        hbar = ttk.Frame(b3, style="Card.TFrame")
        hbar.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Button(hbar, text="Refresh", style="Small.TButton",
                   command=self.refresh_sessions).pack(side="left")
        self.btn_h_open = ttk.Button(hbar, text="Open folder", style="Small.TButton",
                                     command=self._history_open)
        self.btn_h_open.pack(side="left", padx=(6, 0))
        self.btn_h_progress = ttk.Button(hbar, text="View progress", style="Small.TButton",
                                         command=self._history_progress)
        self.btn_h_progress.pack(side="left", padx=(6, 0))
        self.btn_h_journal = ttk.Button(hbar, text="Load journal", style="Small.TButton",
                                        command=self._history_journal)
        self.btn_h_journal.pack(side="left", padx=(6, 0))

        cols = ("when", "kind", "status", "detail")
        self.hist = ttk.Treeview(b3, columns=cols, show="headings", height=8)
        for c, w in zip(cols, (155, 165, 95, 520)):
            self.hist.heading(c, text=c.capitalize())
            self.hist.column(c, width=w, stretch=(c == "detail"))
        hsb = ttk.Scrollbar(b3, orient="vertical", command=self.hist.yview)
        self.hist.configure(yscrollcommand=hsb.set)
        self.hist.grid(row=1, column=0, sticky="nsew", pady=(6, 0))
        hsb.grid(row=1, column=1, sticky="ns", pady=(6, 0))
        b3.rowconfigure(1, weight=1)
        self.history_rows: list[dict] = []
        self.refresh_sessions(quiet=True)

    # ───────────────────────────── theme / dialogs ─────────────────────────────
    def toggle_theme(self):
        name = "dark" if self._app_theme == "light" else "light"
        self.theme_var.set(name)
        self._apply_theme(name)
        self._save_cfg()

    def _refresh_env_status(self):
        r = self._env_report
        bits = []
        bits.append("Admin: OK" if r["admin"] else "NOT ADMIN (elevate for disks)")
        bits.append("Python " + r["python"] + ("+" if r["python_ok"] else "! need 3.10+"))
        bits.append("cryptography " + (r["cryptography"] or "missing"))
        bits.append("Engine CLI: " + ("found" if r["cli_path"] else "verified bundled archive extracts at first migrate"))
        self.env_var.set(" · ".join(bits))
        self.env_badge.configure(text="● Ready" if (r["admin"] and r["python_ok"] and r["cryptography_ok"])
                                 else "● Check environment")

    def open_settings_dialog(self):
        dlg = tk.Toplevel(self)
        dlg.title("Settings")
        dlg.transient(self)
        dlg.geometry("520x300")
        dlg.resizable(False, False)
        f = ttk.Frame(dlg, padding=18)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Portable defaults & preferences", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(f, text="Paths can also be overridden with PS3_SOURCE_IMAGE, PS3_SESSION_BASE, "
                   "PS3_KEY_FILE and PS3_REGISTRY_FILE.", style="Muted.TLabel",
                  wraplength=480, justify="left").pack(anchor="w", pady=(4, 12))
        d = C.default_paths(HERE)
        rows = [
            ("Default source image", d["src"]),
            ("Session base folder", d["base"]),
            ("Default key file", d["key"]),
            ("Default xRegistry.sys", d["reg"]),
        ]
        vs = []
        for i, (lab, val) in enumerate(rows):
            ttk.Label(f, text=lab).grid(row=i, column=0, sticky="w", pady=4)
            v = tk.StringVar(value=self.cfg.get(["src", "base", "key", "reg"][i], val))
            ttk.Entry(f, textvariable=v, width=48).grid(row=i, column=1, sticky="ew", pady=4)
            vs.append(v)
        f.columnconfigure(1, weight=1)
        ttk.Label(f, text="Theme").grid(row=4, column=0, sticky="w", pady=(10, 4))
        ttk.Combobox(f, textvariable=self.theme_var, values=["light", "dark"], state="readonly",
                     width=12).grid(row=4, column=1, sticky="w", pady=(10, 4))

        def save():
            for key, v in zip(("src", "base", "key", "reg"), vs):
                self.cfg[key] = v.get().strip()
            self.src_var.set(self.cfg["src"])
            self.base_var.set(self.cfg["base"])
            self.key_var.set(self.cfg["key"])
            self.reg_var.set(self.cfg["reg"])
            self._apply_theme(self.theme_var.get())
            self._save_cfg()
            self._refresh_key_status()
            self._refresh_reg_status()
            self._refresh_source_status()
            dlg.destroy()

        bar = ttk.Frame(f)
        bar.grid(row=5, column=0, columnspan=2, sticky="e", pady=(16, 0))
        ttk.Button(bar, text="Cancel", command=dlg.destroy).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="Save", style="Primary.TButton", command=save).pack(side="left")
        self._modal = dlg

    def show_help(self):
        messagebox.showinfo(
            "PS3 Drive Migrator — quick guide",
            "1. Supply your console's eid_root_key (48 B) and xRegistry.sys (256 KiB), "
            "plus the source backup image or live PS3 disk.\n"
            "2. Select the NEW larger SSD as target (never a system disk; double-check the serial).\n"
            "3. Click 'Format + Migrate SSD'. This erases the target, writes a full-capacity "
            "PS3 UFS2 layout, copies the tree, verifies it and runs a pre-boot audit.\n"
            "4. Put the SSD in the same PS3 and boot. Keep the old HDD until satisfied.\n\n"
            "Shortcuts: F1 help · Ctrl+R refresh disks · Ctrl+O open session · Ctrl+S save settings.\n"
            "Engine phase percentages are phase-local; the overall bar is an estimate from "
            "the migration engine's NDJSON event stream.",
            parent=self,
        )

    # ───────────────────────────── browsers ─────────────────────────────
    def browse_src(self):
        p = filedialog.askopenfilename(parent=self, title="Select source disk image",
                                       filetypes=[("Disk images", "*.img *.bin *.dd *.raw"),
                                                  ("All files", "*.*")])
        if p:
            self.src_var.set(p)
            self._refresh_source_status()

    def browse_key(self):
        p = filedialog.askopenfilename(parent=self, title="Select eid_root_key / derived HDD key",
                                       filetypes=[("Key / binary files", "*.bin *.*"), ("All files", "*.*")])
        if p:
            self.key_var.set(p)
            self._refresh_key_status()
            self._refresh_source_status()
            self.refresh_disks(quiet=True)

    def browse_reg(self):
        p = filedialog.askopenfilename(parent=self, title="Select xRegistry.sys",
                                       filetypes=[("xRegistry", "*.sys"), ("All files", "*.*")])
        if p:
            self.reg_var.set(p)
            self._refresh_reg_status()

    def browse_base(self):
        p = filedialog.askdirectory(parent=self, title="Select session base folder")
        if p:
            self.base_var.set(p)
            self.refresh_sessions(quiet=True)

    def browse_bkp_out(self):
        initial = self.bkp_out_var.get().strip()
        if not initial:
            base = Path(self.base_var.get().strip() or (HERE / "sessions"))
            initial = str(base / ("backup-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".img"))
        p = filedialog.asksaveasfilename(parent=self, title="Save disk image as",
                                         defaultextension=".img",
                                         initialfile=Path(initial).name,
                                         initialdir=str(Path(initial).parent),
                                         filetypes=[("Disk images", "*.img *.bin"), ("All files", "*.*")])
        if p:
            self.bkp_out_var.set(p)

    def browse_dec_in(self):
        p = filedialog.askopenfilename(parent=self, title="Select raw encrypted image",
                                       filetypes=[("Disk images", "*.img *.bin *.dd *.raw"),
                                                  ("All files", "*.*")])
        if p:
            self.dec_in_var.set(p)

    def browse_dec_out(self):
        p = filedialog.asksaveasfilename(parent=self, title="Save decrypted image as",
                                         defaultextension=".img",
                                         filetypes=[("Disk images", "*.img *.bin"), ("All files", "*.*")])
        if p:
            self.dec_out_var.set(p)

    def browse_journal(self):
        base = Path(self.base_var.get().strip() or (HERE / "sessions"))
        p = filedialog.askdirectory(parent=self, title="Select journal / session folder",
                                    initialdir=str(base) if base.is_dir() else None)
        if p:
            self.journal_var.set(p)

    # ───────────────────────────── status refresh ─────────────────────────────
    def _source_mode_changed(self):
        image_on = self.source_mode.get() == "image"
        for w in self.src_image_row.winfo_children():
            w.grid() if image_on else w.grid_remove()
        for w in self.src_disk_row.winfo_children():
            w.grid() if not image_on else w.grid_remove()
        self._refresh_source_status()
        self._refresh_target_warning()

    def _refresh_key_status(self):
        info = C.key_info(self.key_var.get())
        if info["ok"]:
            txt = f"✓ {info['description']}"
            self.key_status.configure(style=self._label_style(True))
        elif not info["path"]:
            txt = "Choose your 48-byte eid_root_key (or 24/32-byte derived HDD key) in inputs/."
            self.key_status.configure(style=self._label_style(None))
        else:
            txt = f"✗ Key not usable: {info['error']}"
            self.key_status.configure(style=self._label_style(False))
        self.key_status_var.set(txt)

    def _refresh_reg_status(self):
        info = C.registry_info(self.reg_var.get())
        if info["ok"]:
            txt = "✓ xRegistry.sys (256 KiB) — console state snapshots match"
            self.reg_status.configure(style=self._label_style(True))
        elif not info["path"]:
            txt = "xRegistry.sys is required for migration (256 KiB from /dev_flash2/etc/)."
            self.reg_status.configure(style=self._label_style(None))
        else:
            txt = f"✗ xRegistry.sys: {info['error']}"
            self.reg_status.configure(style=self._label_style(False))
        self.reg_status_var.set(txt)

    def _refresh_source_status(self):
        mode = self.source_mode.get()
        if mode == "image":
            info = C.image_info(self.src_var.get())
            if info["ok"]:
                # Avoid classifying an 80 GB image on every keystroke; only on Browse / start.
                self.src_status_var.set(f"✓ Image: {C.human_bytes(info['bytes'])} ({info['bytes']:,} bytes, sector-aligned)")
                self.src_status.configure(style=self._label_style(True))
            elif not info["path"]:
                self.src_status_var.set("Select a raw encrypted backup image of the old PS3 HDD.")
                self.src_status.configure(style=self._label_style(None))
            else:
                self.src_status_var.set(f"✗ Source image: {info['error']}")
                self.src_status.configure(style=self._label_style(False))
        else:
            r = self.disk_map.get(self.src_disk_var.get())
            if r and r.get("kind") == "ps3" and r.get("prepared"):
                self.src_status_var.set(f"✓ Source: PS3 {r.get('model')} ({r.get('crypto')}) — UFS2 OK")
                self.src_status.configure(style=self._label_style(True))
            elif r:
                self.src_status_var.set(f"✗ Selected source disk is not a PS3 filesystem for this key"
                                        + (f" ({r.get('error', '')})" if r.get("error") else ""))
                self.src_status.configure(style=self._label_style(False))
            else:
                self.src_status_var.set("Select the physical source PS3 HDD (read-only).")
                self.src_status.configure(style=self._label_style(None))
        self._refresh_target_warning()

    def _refresh_backup_status(self):
        r = self.bkp_map.get(self.bkp_disk_var.get())
        self.bkp_detail_var.set(C.disk_detail(r))
        out = self.bkp_out_var.get().strip()
        if r and out:
            try:
                done = Path(out).stat().st_size if Path(out).exists() else 0
            except OSError:
                done = 0
            total = int(r.get("bytes", 0))
            need = max(0, total - done)
            free = C.free_bytes_for(Path(out))
            bits = []
            if done:
                bits.append(f"Resume: {C.human_bytes(done)} / {C.human_bytes(total)} "
                            f"({100 * done / total:.1f}% done)" if total else "")
            else:
                bits.append(f"Estimated image size: {C.human_bytes(total)}")
            if free is not None:
                ok = need <= free
                bits.append(f"Free on output volume: {C.human_bytes(free)}"
                            + ("" if ok else " — NOT ENOUGH SPACE"))
            self.bkp_free_var.set(" · ".join(b for b in bits if b))
            self.bkp_free.configure(style=self._label_style(need <= free if free is not None else None))
        else:
            self.bkp_free_var.set("")

    def _refresh_verify_warning(self):
        if self.verify_var.get():
            self.verify_warning.grid_remove()
        else:
            self.verify_warning.grid()

    def _refresh_target_warning(self):
        t = self.disk_map.get(self.disk_var.get())
        src_bytes = None
        src_disk = None
        if self.source_mode.get() == "image":
            if C.image_info(self.src_var.get())["ok"]:
                src_bytes = C.image_info(self.src_var.get())["bytes"]
        else:
            sr = self.disk_map.get(self.src_disk_var.get())
            if sr:
                src_bytes = sr.get("bytes")
                src_disk = sr.get("disk")
        blockers = C.target_blockers(t, src_bytes, src_disk)
        if blockers:
            self.target_warn_var.set("⚠ " + " · ".join(blockers))
            self.target_warn.grid()
        else:
            self.target_warn_var.set("")
            self.target_warn.grid_remove()

    # ───────────────────────────── disk refresh ─────────────────────────────
    def refresh_disks(self, initial: bool = False, quiet: bool = False):
        """Disk enumeration + classification + PowerShell Get-Disk run off the UI thread."""
        if self._disk_refresh_inflight:
            return
        key_path = self.key_var.get()
        self._disk_refresh_inflight = True
        self.status_var.set("Scanning disks..." if not quiet else self.status_var.get())

        def work():
            try:
                flags = C.system_disk_flags()
                rows = C.enriched_disks(key_path, flags)
                rows = [r for r in rows if r.get("bytes", 0) > 0]
                self.q.put(("disks", initial, quiet, flags, rows, None))
            except Exception as exc:
                self.q.put(("disks", initial, quiet, {}, [], str(exc)))

        self._disk_thread = threading.Thread(target=work, daemon=True)
        self._disk_thread.start()

    def _apply_disks(self, initial: bool, quiet: bool, flags: dict, rows: list, error: str | None):
        try:
            if error:
                self.disk_detail_var.set(f"Could not list disks: {error}")
                if not quiet:
                    self.log_line(f"ERROR listing disks: {error}")
                return
            self.disk_flags = flags
            self.disk_rows = rows
            self.disk_map = {}
            self.bkp_map = {}
            labels = []
            for r in rows:
                lab = C.disk_label(r)
                self.disk_map[lab] = r
                self.bkp_map[lab] = r
                labels.append(lab)
            self.disk_cb["values"] = labels
            self.bkp_cb["values"] = labels
            self.src_disk_cb["values"] = [lab for lab, r in self.disk_map.items()
                                          if r.get("kind") == "ps3" and r.get("prepared")]
            cur = self.disk_var.get()
            chosen = cur if cur in self.disk_map else ""
            bcur = self.bkp_disk_var.get()
            bchosen = bcur if bcur in self.bkp_map else ""
            scur = self.src_disk_var.get()
            schosen = scur if scur in self.src_disk_cb["values"] else ""
            if initial:
                want = self.cfg.get("target_serial", "")
                for lab in labels:
                    r = self.disk_map[lab]
                    if want and r.get("serial") == want and not r.get("system"):
                        chosen = lab
                        break
                if not chosen:
                    for lab in labels:
                        r = self.disk_map[lab]
                        name = ((r.get("vendor") or "") + " " + (r.get("product") or "")).upper()
                        if "PNY" in name and not r.get("system"):
                            chosen = lab
                            break
                bwant = self.cfg.get("backup_serial", "")
                for lab in labels:
                    if bwant and self.bkp_map[lab].get("serial") == bwant:
                        bchosen = lab
                        break
                swant = self.cfg.get("source_serial", "")
                for lab in self.src_disk_cb["values"]:
                    if swant and self.disk_map[lab].get("serial") == swant:
                        schosen = lab
                        break
                if not bchosen and chosen:
                    bchosen = chosen
                if not schosen and self.src_disk_cb["values"]:
                    # prefer a smaller (old) PS3 disk as source
                    schosen = min(self.src_disk_cb["values"],
                                  key=lambda lab: self.disk_map[lab].get("bytes", 0))
            if chosen:
                self.disk_var.set(chosen)
            else:
                self.disk_var.set("")
            if bchosen:
                self.bkp_disk_var.set(bchosen)
            if schosen:
                self.src_disk_var.set(schosen)
            self.disk_detail_var.set(C.disk_detail(self.disk_map.get(self.disk_var.get())))
            self._refresh_source_status()
            self._refresh_backup_status()
            if not quiet:
                n_ps3 = sum(1 for r in rows if r.get("kind") == "ps3" and r.get("prepared"))
                self.log_line(f"Disk list refreshed: {len(rows)} disk(s), {n_ps3} PS3-formatted for this key.")
            if not quiet and self.status_var.get() == "Scanning disks...":
                self.status_var.set("Ready")
        except Exception as exc:
            self.disk_detail_var.set(f"Could not list disks: {exc}")
            if not quiet:
                self.log_line(f"ERROR listing disks: {exc}")
        finally:
            self._disk_refresh_inflight = False

    # ───────────────────────────── log / progress ─────────────────────────────
    def log_line(self, text: str):
        self._log_lines.append(str(text))
        if len(self._log_lines) > 6000:
            del self._log_lines[:1000]
        self.log.configure(state="normal")
        self.log.insert("end", str(text) + "\n")
        # Cap the widget buffer too (long migrations produce many lines)
        if int(self.log.index("end-1c").split(".")[0]) > 5000:
            self.log.delete("1.0", "4000.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def clear_log(self):
        self._log_lines.clear()
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def copy_log(self):
        self.clipboard_clear()
        self.clipboard_append("\n".join(self._log_lines))
        self.status_var.set("Log copied to clipboard")

    def save_log(self):
        p = filedialog.asksaveasfilename(parent=self, title="Save log",
                                         defaultextension=".txt",
                                         initialfile="ps3-migrator-log.txt")
        if p:
            try:
                Path(p).write_text("\n".join(self._log_lines) + "\n", encoding="utf-8")
                self.status_var.set("Log saved")
            except Exception as exc:
                messagebox.showerror("Save log", str(exc), parent=self)

    def open_session(self):
        p = self.last_session
        if p and p.exists():
            try:
                os.startfile(str(p))
                return
            except Exception:
                pass
        messagebox.showinfo("Session folder", "No session folder yet (or it no longer exists).", parent=self)

    def _set_progress(self, frac, label: str = "", detail: str = ""):
        try:
            pct = int(round(max(0.0, min(1.0, float(frac))) * 100)) if frac is not None else 0
        except (TypeError, ValueError):
            pct = 0
        self.pbar.configure(value=pct)
        self.progress_pct_var.set(f"{pct}%")
        self.phase_var.set(label or "")
        self.detail_var.set(detail or "")

    @staticmethod
    def _pct_label(snap: dict) -> str:
        label = snap.get("label") or ""
        return label

    @staticmethod
    def _progress_detail(snap: dict) -> str:
        if snap.get("detail") and not snap.get("completed"):
            return snap["detail"]
        return C.describe_progress(snap, include_label=False)

    # ───────────────────────────── session metadata ─────────────────────────────
    def _create_session(self, prefix: str = "gui-") -> Path | None:
        base = Path(self.base_var.get().strip() or (HERE / "sessions"))
        try:
            base.mkdir(parents=True, exist_ok=True)
            sess = C.unique_session_dir(base, prefix)
            sess.mkdir(parents=True, exist_ok=True)
            C.write_session_file(sess, {
                "app": C.APP_NAME, "version": C.APP_VERSION,
                "started": datetime.now().isoformat(timespec="seconds"),
                "status": "running",
            })
            return sess
        except Exception as exc:
            messagebox.showerror("Session folder", f"Could not create session folder:\n{exc}", parent=self)
            return None

    def _write_session_meta(self, sess: Path, updates: dict):
        p = sess / "session.json"
        try:
            data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        except Exception:
            data = {}
        data.update(updates)
        C.write_session_file(sess, data)

    # ───────────────────────────── validation & confirmation ─────────────────────────────
    def _validate(self, kind: str):
        key = Path(self.key_var.get().strip())
        reg = Path(self.reg_var.get().strip())
        ki = C.key_info(key)
        if kind in ("all", "format", "migrate", "backup-decrypt", "decrypt"):
            if not ki["ok"]:
                raise ValueError("Select a valid key file (48 B eid_root_key or 24/32 B derived HDD key): "
                                 + (ki["error"] or "file not found"))
        if kind == "decrypt":
            ri = C.image_info(self.dec_in_var.get())
            if not ri["ok"]:
                raise ValueError("Select a valid raw encrypted image to decrypt.")
            if not self.dec_out_var.get().strip():
                raise ValueError("Choose a plaintext output image path.")
        if kind in ("all", "migrate", "push-registry"):
            ri = C.registry_info(reg)
            if not ri["ok"]:
                raise ValueError("Select a valid xRegistry.sys (262,144 bytes): " + (ri["error"] or "file not found"))

        target = self.disk_map.get(self.disk_var.get())
        src_disk = self.disk_map.get(self.src_disk_var.get()) if self.source_mode.get() == "disk" else None
        src_img = Path(self.src_var.get().strip()) if self.source_mode.get() == "image" else None
        src_kind = self.source_mode.get()
        if kind in ("all", "format", "migrate", "audit"):
            if not target:
                raise ValueError("Select a target disk.")
            blockers = C.target_blockers(target, None, src_disk.get("disk") if src_disk else None)
            if blockers:
                raise ValueError(" ".join(blockers))
        if kind in ("all", "format"):
            r = src_img if src_kind == "image" else src_disk
            if src_kind == "image":
                ii = C.image_info(src_img)
                if not ii["ok"]:
                    raise ValueError("Select a valid source image: " + (ii["error"] or "file not found"))
            elif not src_disk:
                raise ValueError("Select the live source PS3 disk.")
            if self.crypto_var.get() == "auto" and src_kind == "disk" and not src_disk:
                raise ValueError("Crypto 'auto' needs a detected source; pick nand or nor explicitly.")
            blockers = C.target_blockers(target, r.get("bytes") if isinstance(r, dict) else
                                         (r.stat().st_size if r else None),
                                         src_disk.get("disk") if src_disk else None)
            if blockers:
                raise ValueError(" ".join(blockers))
        if kind == "migrate":
            if src_kind == "image" and not C.image_info(src_img)["ok"]:
                raise ValueError("Select a valid source image.")
            if src_kind == "disk" and not src_disk:
                raise ValueError("Select the live source PS3 disk.")
        if kind in ("backup-raw", "backup-decrypt"):
            b = self.bkp_map.get(self.bkp_disk_var.get())
            out = self.bkp_out_var.get().strip()
            if not out:
                out = str(Path(self.base_var.get().strip() or (HERE / "sessions")) /
                          ("backup-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".img"))
                self.bkp_out_var.set(out)
            try:
                done = Path(out).stat().st_size if Path(out).exists() else 0
            except OSError:
                done = 0
            blockers = C.backup_blockers(b, out, done)
            if blockers:
                raise ValueError(" ".join(blockers))
            if kind == "backup-decrypt" and not ki["ok"]:
                raise ValueError("Decrypted backup requires a valid key file.")
        if kind in ("recover", "status", "resume-verification"):
            if not C.resolve_journal(self.journal_var.get()):
                raise ValueError("Select a valid journal folder (or a migrate session containing 'journal').")
        if kind == "push-registry":
            ip = self.ps3_ip_var.get().strip()
            if not ip:
                raise ValueError("Enter the PS3 IP address (webMAN FTP).")
        return key, reg, target, src_kind, src_img, src_disk

    def _confirm(self, kind: str, key, reg, target, src_kind, src_img, src_disk) -> bool:
        if kind in ("all", "migrate") and not self.verify_var.get():
            if not messagebox.askyesno(
                "Confirm UNVERIFIED migration",
                "Final verification is DISABLED. Finishing the copy will NOT mean the migration is verified.\n\n"
                "Keep the destination offline and run full verification before using it, or roll it back. "
                "Continue without final verification?", parent=self):
                return False
        if kind in ("all", "format", "migrate"):
            n = int(target["disk"])
            what = {"all": "PC-format (ERASE) AND migrate into",
                    "format": "PC-format (ERASE)",
                    "migrate": "migrate into"}[kind]
            src_desc = str(src_img) if src_kind == "image" else f"live Disk {src_disk['disk']}"
            cap = C.human_bytes(target.get("bytes", 0))
            extra = ""
            if target.get("kind") == "ps3" and target.get("prepared"):
                extra += "\n⚠ This target already has a PS3 filesystem — formatting will erase it."
            if target.get("system"):
                extra += "\n⚠ THIS IS THE WINDOWS SYSTEM DISK."
            if kind != "format":
                extra += ("\nFinal verification: " + ("ON" if self.verify_var.get() else "OFF — RESULT WILL BE UNVERIFIED")
                          + "; pre-boot audit: " + ("ON" if self.audit_var.get() else "OFF") + ".")
            return messagebox.askyesno(
                "Confirm target disk",
                f"Target : Disk {n} — {(target.get('vendor') or '')} {(target.get('product') or '')}\n"
                f"          {cap}, bus {target.get('bus')}, serial {target.get('serial') or '?'}\n"
                f"Source : {src_desc}\n"
                f"Action : {what} Disk {n}.{extra}\n\n"
                "Disk numbers can change after a reconnect. Double-check the capacity and serial.\n"
                "Continue?", parent=self)
        if kind in ("backup-raw", "backup-decrypt"):
            b = self.bkp_map.get(self.bkp_disk_var.get())
            out = Path(self.bkp_out_var.get().strip())
            done = out.stat().st_size if out.exists() else 0
            note = (f"\n\nExisting output: {C.human_bytes(done)} — capture will RESUME from that offset."
                    if done else "")
            return messagebox.askyesno(
                "Confirm backup",
                f"Source : Disk {b['disk']} — {(b.get('vendor') or '')} {(b.get('product') or '')} "
                f"({C.human_bytes(b.get('bytes', 0))}, serial {b.get('serial') or '?'})\n"
                f"Output : {out}\n"
                f"Format : {'decrypted plaintext' if kind == 'backup-decrypt' else 'raw encrypted'}{note}\n\n"
                "Continue?", parent=self)
        if kind == "decrypt":
            return messagebox.askyesno(
                "Confirm decryption",
                f"Input : {self.dec_in_var.get().strip()}\n"
                f"Output: {self.dec_out_var.get().strip()}\n\n"
                "This writes a full-size plaintext image (no disk is modified). Continue?", parent=self)
        if kind == "resume-verification":
            j = C.resolve_journal(self.journal_var.get())
            return messagebox.askyesno(
                "Confirm full verification resume",
                f"Journal: {j}\n\n"
                "This revalidates the original endpoints and saved source hashes, restarts FULL destination "
                "verification from 0%, then commits only if every check passes. No payload is recopied. "
                "Keep the destination offline and do not reformat it or edit state.json. Fresh event-log and "
                "cancellation-marker paths will be used. Continue?", parent=self)
        if kind == "recover":
            j = C.resolve_journal(self.journal_var.get())
            return messagebox.askyesno(
                "Confirm journal recovery",
                f"Journal: {j}\n\n"
                "Recovery restores the destination to its pre-copy state. Keep the destination offline "
                "and do not reformat it. Do not interrupt recovery. Continue?", parent=self)
        return True

    # ───────────────────────────── start / steps ─────────────────────────────
    def start(self, kind: str):
        if self.running:
            return
        try:
            key, reg, target, src_kind, src_img, src_disk = self._validate(kind)
        except Exception as exc:
            messagebox.showerror("Missing input", str(exc), parent=self)
            return
        if not self._confirm(kind, key, reg, target, src_kind, src_img, src_disk):
            return

        sess = self._create_session()
        if sess is None:
            return
        steps = self._build_steps(kind, sess, key, reg, target, src_kind, src_img, src_disk)
        if not steps:
            return
        meta = {
            "kind": kind,
            "title": C.KIND_LABELS.get(kind, kind),
            "target": C.disk_label(target) if target else "",
            "source": str(src_img) if src_kind == "image" else (C.disk_label(src_disk) if src_disk else ""),
            "session": str(sess),
        }
        if kind == "backup-raw" or kind == "backup-decrypt":
            meta["source"] = C.disk_label(self.bkp_map.get(self.bkp_disk_var.get()))
            meta["target"] = self.bkp_out_var.get().strip()
        elif kind == "decrypt":
            meta["source"] = self.dec_in_var.get().strip()
            meta["target"] = self.dec_out_var.get().strip()
        self._write_session_meta(sess, meta)

        self.last_session = sess
        self.btn_open.configure(state="normal")
        self._set_progress(0.0, "Starting...", "")
        self.status_var.set("Starting...")
        self.log_line("")
        self.log_line("═" * 78)
        self.log_line(f"{meta['title']}  ·  session: {sess}")
        self._save_cfg()
        self.refresh_sessions(quiet=True)
        self._set_running(True)
        t = threading.Thread(target=self._worker, args=(steps, sess, kind, meta), daemon=True)
        t.start()

    def _build_steps(self, kind: str, sess: Path, key: Path, reg: Path,
                     target: dict | None, src_kind: str, src_img: Path | None,
                     src_disk: dict | None) -> list:
        py = sys.executable
        src_val = src_img if src_kind == "image" else src_disk["disk"]
        crypto = self.crypto_var.get()
        steps = []

        def add(name, cmd, progress_kind=None, cancel_file=None):
            steps.append({"name": name, "cmd": cmd, "progress": progress_kind,
                          "cancel_file": cancel_file})

        if kind == "all":
            add("PC format target SSD",
                C.prepare_dest_cmd(py, TOOL, target["disk"], src_kind, src_val, key, crypto,
                                   force=self.force_var.get()), "prepare")
            mig_sess = sess / "migrate"
            cancel_flag = mig_sess / "cancel.flag"
            add("Migrate source → target (with verify)" if self.verify_var.get()
                else "Migrate source → target (UNVERIFIED copy)",
                C.migrate_cmd(py, TOOL, target["disk"], src_kind, src_val, key, reg,
                              mig_sess, verify=self.verify_var.get()), None, cancel_flag)
            if self.audit_var.get():
                add("Pre-boot filesystem audit",
                    C.audit_cmd(py, AUDIT, target["disk"], sess / "preboot_audit.txt", key), "audit")
        elif kind == "format":
            add("PC format target SSD",
                C.prepare_dest_cmd(py, TOOL, target["disk"], src_kind, src_val, key, crypto,
                                   force=self.force_var.get()), "prepare")
        elif kind == "migrate":
            mig_sess = sess / "migrate"
            cancel_flag = mig_sess / "cancel.flag"
            add("Migrate source → target (with verify)" if self.verify_var.get()
                else "Migrate source → target (UNVERIFIED copy)",
                C.migrate_cmd(py, TOOL, target["disk"], src_kind, src_val, key, reg,
                              mig_sess, verify=self.verify_var.get()), None, cancel_flag)
            if self.audit_var.get():
                add("Pre-boot filesystem audit",
                    C.audit_cmd(py, AUDIT, target["disk"], sess / "preboot_audit.txt", key), "audit")
        elif kind == "audit":
            add("Pre-boot filesystem audit",
                C.audit_cmd(py, AUDIT, target["disk"], sess / "preboot_audit.txt", key), "audit")
        elif kind in ("backup-raw", "backup-decrypt"):
            b = self.bkp_map.get(self.bkp_disk_var.get())
            out = Path(self.bkp_out_var.get().strip())
            decrypt = kind == "backup-decrypt"
            add("Backup disk → image (" + ("decrypted" if decrypt else "raw encrypted") + ")",
                C.capture_cmd(py, TOOL, b["disk"], out, decrypt, key, crypto),
                "capture-decrypt" if decrypt else "capture-raw")
        elif kind == "decrypt":
            pkind = "decrypt-image"
            add("Decrypt existing raw image",
                C.decrypt_image_cmd(py, TOOL, self.dec_in_var.get().strip(),
                                    self.dec_out_var.get().strip(), key, crypto,
                                    force=False), pkind)
        elif kind == "resume-verification":
            j = C.resolve_journal(self.journal_var.get())
            cancel_file = sess / "resume-verification.cancel"
            add("Resume full destination verification",
                C.resume_verification_cmd(
                    py, TOOL, j, event_log=sess / "resume-verification.ndjson",
                    cancel_file=cancel_file, echo_events=True), None, cancel_file)
        elif kind == "recover":
            j = C.resolve_journal(self.journal_var.get())
            add("Recover journal", C.recover_cmd(py, TOOL, j))
        elif kind == "status":
            j = C.resolve_journal(self.journal_var.get())
            add("Journal status", C.status_cmd(py, TOOL, j))
        elif kind == "selftest":
            add("Crypto selftest", [py, "-u", str(TOOL), "selftest"])
        elif kind == "info":
            add("List disks", [py, "-u", str(TOOL), "info", "--key", str(key)])
        elif kind == "push-registry":
            atrac = HERE / "inputs" / "atrac.bin"
            add("Push xRegistry via FTP",
                C.push_registry_cmd(py, TOOL, self.ps3_ip_var.get().strip(), reg,
                                    atrac if atrac.is_file() else None))
        return steps

    def _set_running(self, running: bool):
        self.running = running
        state = "disabled" if running else "normal"
        for b in self._buttons:
            try:
                b.configure(state=state)
            except Exception:
                pass
        self.btn_cancel.configure(state="normal" if running else "disabled")
        self.btn_cancel.configure(text="Cancel")
        if running:
            self._set_progress(0.0, "Starting...", "")
        else:
            self._cancel_flag = None
            self._cancel_kind = ""
            self._set_progress(0.0, "Idle", "")

    def request_cancel(self):
        if not self.running:
            return
        with self._worker_lock:
            proc = self._worker_proc
            if self._cancel_kind == "graceful":
                self._cancel_kind = "terminate"
                self.btn_cancel.configure(text="Stop now")
                self.log_line("Stop requested: terminating the current child process.")
                self.q.put(("log", "Stop requested: terminating the current child process."))
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception as exc:
                        self.log_line(f"Could not terminate process: {exc}")
                return
            self._cancel_kind = "graceful"
            self.btn_cancel.configure(text="Stop now")
            if self._cancel_flag is not None:
                try:
                    self._cancel_flag.parent.mkdir(parents=True, exist_ok=True)
                    self._cancel_flag.write_text("cancel\n", encoding="utf-8")
                    self.log_line(f"Graceful cancellation requested at safe checkpoint ({self._cancel_flag}).")
                    self.q.put(("status", "Cancellation requested — waiting for the engine to roll back..."))
                    return
                except Exception as exc:
                    self.log_line(f"Could not write cancel flag: {exc}")
            if proc is not None and proc.poll() is None:
                self.log_line("Requesting graceful stop (Ctrl+C / terminate)...")
                self.q.put(("status", "Cancellation requested..."))
                try:
                    if C.IS_WIN:
                        subprocess.run(["taskkill", "/PID", str(proc.pid)], capture_output=True,
                                       creationflags=C.NO_WINDOW, timeout=10)
                    else:
                        proc.terminate()
                except Exception as exc:
                    self.log_line(f"Could not signal process: {exc}")

    # ───────────────────────────── worker ─────────────────────────────
    def _worker(self, steps: list, sess: Path, kind: str, meta: dict):
        logpath = sess / "run.log"
        nsteps = len(steps)
        ok = True
        final_rc = 0
        failed_step = ""
        try:
            with open(logpath, "w", encoding="utf-8", errors="replace") as lf:
                def w(s: str):
                    lf.write(s + "\n")
                    lf.flush()
                    self.q.put(("log", s))

                w(f"{C.APP_NAME} v{C.APP_VERSION} — {meta['title']}")
                w("Session: " + str(sess))
                w("Started: " + datetime.now().isoformat(timespec="seconds"))
                for idx, st in enumerate(steps, 1):
                    name, cmd = st["name"], st["cmd"]
                    pkind, cancel_file = st.get("progress"), st.get("cancel_file")
                    if cancel_file is not None:
                        try:
                            cancel_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        with self._worker_lock:
                            self._cancel_flag = cancel_file
                    if self._cancel_kind == "graceful":
                        ok = False
                        final_rc = 130
                        failed_step = name
                        break
                    w("")
                    w("═" * 78)
                    w(f"STEP {idx}/{nsteps}: {name}")
                    w("$ " + subprocess.list2cmdline(cmd))
                    self.q.put(("status", f"Step {idx}/{nsteps}: {name}"))

                    engine = None
                    textp = C.text_progress_for(pkind) if pkind else None
                    if pkind is None:
                        expect_verify = "--verify" in cmd
                        engine = C.MigrateStepTracker(expect_verify=expect_verify)
                        self.q.put(("progress", engine.snapshot()))
                    else:
                        self.q.put(("progress", textp.snapshot()))

                    env = dict(os.environ)
                    env["PYTHONUNBUFFERED"] = "1"
                    p = subprocess.Popen(cmd, cwd=str(HERE), env=env,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, errors="replace", bufsize=1,
                                         creationflags=C.NO_WINDOW)
                    with self._worker_lock:
                        self._worker_proc = p
                    try:
                        if p.stdout is not None:
                            for raw in p.stdout:
                                line = raw.rstrip("\r\n")
                                w(line)
                                s = line.strip()
                                if engine is not None and s.startswith("{"):
                                    try:
                                        engine.on_event(json.loads(s))
                                        self.q.put(("progress", engine.snapshot()))
                                    except Exception:
                                        pass
                                elif textp is not None:
                                    self.q.put(("progress", textp.feed(raw)))
                        rc = p.wait()
                    finally:
                        with self._worker_lock:
                            self._worker_proc = None
                    w(f"[exit code {rc}]")
                    final_rc = rc
                    if rc != 0:
                        ok = False
                        failed_step = name
                        if rc in (4, 130, 131):
                            jdir = (Path(cmd[cmd.index("--journal") + 1])
                                    if kind == "resume-verification" else sess / "migrate" / "journal")
                            w("")
                            w("RECOVERY NOTE: keep the destination offline and do not reformat it or edit state.json.")
                            w(f"  Journal: {jdir}")
                            w(f"  Status : python ps3_drive_migrator.py status --journal \"{jdir}\"")
                            if rc == 131:
                                w(f"  Resume : python ps3_drive_migrator.py resume-verification --journal \"{jdir}\" --event-log NEW_LOG --cancel-file NEW_UNUSED_MARKER")
                            w(f"  Recover: python ps3_drive_migrator.py recover --journal \"{jdir}\"")
                            self.q.put(("recover_hint", str(jdir)))
                        break
                    self.q.put(("progress", {"fraction": 1.0, "label": "Step complete"}))
                if ok:
                    w("")
                    w("ALL STEPS COMPLETED SUCCESSFULLY")
        except Exception as exc:
            ok = False
            final_rc = 1
            failed_step = failed_step or "worker"
            try:
                self.q.put(("log", "ERROR: " + str(exc)))
            except Exception:
                pass
            try:
                with open(logpath, "a", encoding="utf-8", errors="replace") as lf:
                    lf.write("ERROR: " + str(exc) + "\n" + traceback.format_exc() + "\n")
            except Exception:
                pass
        finally:
            with self._worker_lock:
                self._worker_proc = None
            verification_paused = final_rc == 131
            self._write_session_meta(sess, {
                "status": ("ok" if ok else "verification-paused" if verification_paused
                           else "cancelled" if self._cancel_kind else "failed"),
                "finished": datetime.now().isoformat(timespec="seconds"),
                "exit_code": final_rc,
                "summary": ("completed" if ok else "verification paused — incomplete; resume or roll back"
                            if verification_paused else f"failed in {failed_step} (exit {final_rc})"),
            })
            self.q.put(("done", ok, final_rc, str(sess), failed_step,
                        bool(self._cancel_kind) and not verification_paused,
                        C.KIND_LABELS.get(kind, kind)))

    # ───────────────────────────── queue polling ─────────────────────────────
    def _poll_queue(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self.log_line(item[1])
                elif kind == "status":
                    self.status_var.set(item[1])
                elif kind == "progress":
                    s = item[1]
                    self._set_progress(s.get("fraction"), self._pct_label(s), self._progress_detail(s))
                elif kind == "recover_hint":
                    self.journal_var.set(item[1])
                elif kind == "disks":
                    self._apply_disks(*item[1:])
                elif kind == "done":
                    self._finish(*item[1:])
        except queue.Empty:
            pass
        self.after(80, self._poll_queue)

    def _finish(self, ok: bool, rc: int, sess: str, failed_step: str,
                cancelled: bool, title: str):
        self._set_running(False)
        self.refresh_sessions(quiet=True)
        if rc == 131:
            self.status_var.set("Verification paused — migration INCOMPLETE")
            self._set_progress(None, "Verification paused — incomplete",
                               "Resume full verification or explicitly recover the destination")
            self.log_line("")
            self.log_line(f"VERIFICATION PAUSED (exit 131). This is not successful completion. Session: {sess}")
            messagebox.showwarning(
                title,
                "Verification is PAUSED and the migration is INCOMPLETE (exit 131).\n\n"
                "Keep the destination offline, retain the journal, and do not edit state.json. "
                "Use Resume verification to restart full destination checks with fresh logs, or Recover journal "
                "to roll back explicitly. Do not start another copy.\n\n"
                f"The original journal has been loaded into Tools & Sessions.\nSession:\n{sess}", parent=self)
        elif ok:
            self.status_var.set("Done — all steps succeeded")
            self._set_progress(1.0, "Complete", "")
            self.log_line("")
            self.log_line(f"DONE. Session: {sess}")
            messagebox.showinfo(title, f"All steps completed successfully.\n\nSession:\n{sess}\n\n"
                                "See the session folder for logs and results.", parent=self)
        else:
            what = "Cancelled" if cancelled or rc == 130 else "Failed"
            self.status_var.set(f"{what} (exit {rc})")
            self._set_progress(None, f"{what}: {failed_step or 'worker'} (exit {rc})", "")
            self.log_line("")
            self.log_line(f"{what.upper()} during: {failed_step or 'worker'} (exit {rc}). Session: {sess}")
            messagebox.showerror(title, f"{what} (exit {rc}).\n\nStep: {failed_step}\nSession:\n{sess}\n\n"
                                 "Check the log window / run.log for details.", parent=self)

    # ───────────────────────────── session history ─────────────────────────────
    def refresh_sessions(self, quiet: bool = True):
        try:
            rows = C.scan_sessions(self.base_var.get().strip() or (HERE / "sessions"))
        except Exception:
            rows = []
        self.history_rows = rows
        try:
            self.hist.delete(*self.hist.get_children())
            for r in rows:
                when = (r.get("started") or "")[:19].replace("T", " ")
                status = r.get("status", "?").upper()
                self.hist.insert("", "end", values=(when, r.get("kind", ""), status,
                                                    r.get("detail", "") or r.get("name", "")))
        except Exception:
            pass

    def _selected_history(self) -> dict | None:
        sel = self.hist.selection()
        if not sel:
            return None
        try:
            i = self.hist.index(sel[0])
            return self.history_rows[i] if i < len(self.history_rows) else None
        except Exception:
            return None

    def _history_open(self):
        r = self._selected_history()
        p = Path(r["path"]) if r else self.last_session
        if p and p.exists():
            try:
                os.startfile(str(p))
                return
            except Exception:
                pass
        messagebox.showinfo("Session folder", "Select a session row first.", parent=self)

    def _history_journal(self):
        r = self._selected_history()
        p = Path(r["path"]) if r else None
        j = C.resolve_journal(p) if p else None
        if j:
            self.journal_var.set(str(j))
            self.notebook.select(self.tab_tools)
            self.log_line(f"Loaded journal: {j}")
        else:
            messagebox.showinfo("Journal", "That session has no journal folder.", parent=self)

    def _history_progress(self):
        r = self._selected_history()
        if not r:
            messagebox.showinfo("Session progress", "Select a session row first.", parent=self)
            return
        p = Path(r["path"])
        c = p / "migrate" / "copy.ndjson"
        v = p / "migrate" / "verify.ndjson"
        resume = p / "resume-verification.ndjson"
        if not c.is_file() and not resume.is_file():
            messagebox.showinfo("Session progress", "No copy.ndjson or resume-verification.ndjson found in that session.", parent=self)
            return
        s = C.session_progress_from_ndjson({
            "copy": c if c.is_file() else None,
            "verify": v if v.is_file() else None,
            "resume": resume if resume.is_file() else None,
        })
        self.log_line("")
        self.log_line(f"Session {r['name']}: ~{100 * s['fraction']:.1f}% — {s['label']} — {s['detail']}")
        full = p / ("run.log" if resume.is_file() else "migrate.log")
        self.log_line(f"  Full log: {full if full.is_file() else (resume if resume.is_file() else c)}")
        self._set_progress(s["fraction"], s["label"], s["detail"])

    # ───────────────────────────── close ─────────────────────────────
    def on_close(self):
        if self.running:
            if not messagebox.askyesno(
                "Still running",
                "An operation is still running.\n\n"
                "Click Cancel in the GUI to request a graceful rollback before closing.\n"
                "Close anyway? (the child process may continue)", parent=self,
            ):
                return
        self._save_cfg()
        self.destroy()

    def _save_cfg(self):
        r = self.disk_map.get(self.disk_var.get(), {})
        sr = self.disk_map.get(self.src_disk_var.get(), {})
        br = self.bkp_map.get(self.bkp_disk_var.get(), {})
        C.save_settings(SETTINGS, {
            "src": self.src_var.get(),
            "key": self.key_var.get(),
            "reg": self.reg_var.get(),
            "base": self.base_var.get(),
            "crypto": self.crypto_var.get(),
            "source_mode": self.source_mode.get(),
            "target_serial": r.get("serial", self.cfg.get("target_serial", "")),
            "source_serial": sr.get("serial", self.cfg.get("source_serial", "")),
            "backup_serial": br.get("serial", self.cfg.get("backup_serial", "")),
            "verify": bool(self.verify_var.get()),
            "audit": bool(self.audit_var.get()),
            "force": bool(self.force_var.get()),
            "backup_decrypt": bool(self.backup_decrypt_var.get()),
            "theme": self._app_theme,
        })


def main() -> int:
    if not elevate_if_needed():
        return 0
    try:
        app = MigratorGUI()
        app.mainloop()
    except Exception as exc:
        try:
            ctypes.windll.user32.MessageBoxW(None, f"GUI error:\n{exc}", "PS3 Drive Migrator", 0x10)
        except Exception:
            pass
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
