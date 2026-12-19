"""ShotCall 桌面版 v3：中间表格吃满宽度，编辑用弹窗。

布局
----
┌──────────────────────────────────────────────────────────────────────┐
│ 工具栏：项目 / 导入 / 策略 / 重排 / 智能体 / 设置 / 导出              │
├────────────┬─────────────────────────────────────────────────────────┤
│ 资源档期    │  通告表（占满剩余宽度，11 列，可横向滚动）               │
│ (可拖窄)    │  双击一行 → 弹出编辑窗口；双击资源 → 编辑档期            │
├────────────┴─────────────────────────────────────────────────────────┤
│ 状态栏                                                               │
└──────────────────────────────────────────────────────────────────────┘
智能体是独立窗口，不常驻占地方。
"""

from __future__ import annotations

import ctypes
import json
import os
import queue
import shutil
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import agenda, agent_loop, ai_import, assistant, call_sheet, crew, db, imagegen, importer, tray
from .library import Library
from .models import parse_dt
from .scheduler import schedule
from .store import load_project
from .ui_utils import center_window, dialog_brand
from .weather import detect_location, load_weather, save_weather_cache

BG = "#efeee9"
CARD = "#fffdf6"
INK = "#1b2535"
MUTED = "#647082"
LINE = "#c9c6bc"
ACCENT = "#2e53c9"
ACCENT_SOFT = "#dce7ff"
DANGER = "#e94a39"
DANGER_SOFT = "#ffe3dd"
OK = "#1f7b4f"
DISPLAY = "ZCOOL KuaiLe"
SIGNATURE = "Caveat"
FONT_FILES = ("ZCOOLKuaiLe-Regular.ttf", "Caveat.ttf")

WEEKDAY = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
KIND_LABEL = {"location": "场地", "cast": "演员", "prop": "道具", "equipment": "器材"}
NOTIFY_POSITIONS = {
    "右下": "bottom-right", "右上": "top-right", "左下": "bottom-left",
    "左上": "top-left", "居中": "center", "自定义": "custom",
}
NOTIFY_LABELS = {v: k for k, v in NOTIFY_POSITIONS.items()}
NOTIFY_SIZES = {"小": "small", "中": "medium", "大": "large", "特大": "xlarge"}
NOTIFY_SIZE_LABELS = {v: k for k, v in NOTIFY_SIZES.items()}
NOTIFY_SIZE_STYLES = {
    "small": (460, 9),
    "medium": (560, 10),
    "large": (680, 11),
    "xlarge": (820, 12),
}
TRAY_NOTIFY_TIMEOUTS = {"不自动消失": 0, "2 秒": 2, "3 秒": 3, "5 秒": 5}
TRAY_NOTIFY_TIMEOUT_LABELS = {v: k for k, v in TRAY_NOTIFY_TIMEOUTS.items()}
FAMILY = "Microsoft YaHei UI"


def load_display_font(data_dir: str | Path) -> bool:
    """把随程序附带的站酷快乐体和 Caveat 注册到 Windows 字体表，供 Tk 使用。"""
    base = Path(data_dir)
    loaded = False
    for fname in FONT_FILES:
        candidates = [
            base / "fonts" / fname,
            Path(__file__).resolve().parent.parent / "data" / "fonts" / fname,
        ]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "data" / "fonts" / fname)
        for path in candidates:
            try:
                if path.exists():
                    ctypes.windll.gdi32.AddFontResourceExW(str(path), 0x10, 0)
                    loaded = True
                    break
            except Exception:
                continue
    return loaded


def enable_dpi() -> float:
    scale = 1.0
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        hdc = ctypes.windll.user32.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)
        ctypes.windll.user32.ReleaseDC(0, hdc)
        if dpi:
            scale = dpi / 96.0
    except Exception:
        pass
    return scale


class App(tk.Tk):
    def __init__(self, data_dir: str | Path, config_path: Path | None = None):
        self.scale = enable_dpi()
        super().__init__()
        try:
            self.tk.call("tk", "scaling", self.winfo_fpixels("1i") / 72.0)
        except Exception:
            pass

        self.data_dir = Path(data_dir)
        load_display_font(self.data_dir)
        self.out_dir = self.data_dir.parent / "out"
        self.config_path = config_path or (self.data_dir.parent / "config.json")
        self.project = load_project(self.data_dir)
        self.weather = self._load_weather()
        self.personal_weather = self._load_personal_weather()
        self._weather_queue: queue.Queue = queue.Queue()
        self._weather_thread_running = False
        self.schedule = schedule(self.project, weather=self.weather)
        self.current_shot: str | None = None
        self._res_pane_visible = bool(self.config().get("resource_pane_visible", False))
        self.strategy = tk.StringVar(value="csp")
        self.project_var = tk.StringVar(value="当前工作副本")
        self._lib_entries: list[dict] = []
        self._import_name = ""
        self.library = Library(self.data_dir.parent)
        self.filter_text = tk.StringVar(value="")
        self.only_open = tk.BooleanVar(value=False)
        self._in_select = False
        self._quitting = False
        self.tray_icon = None
        self.tray_available = False
        self._tray_queue: queue.Queue = queue.Queue()
        self._notify_win: tk.Toplevel | None = None
        self._notify_label: tk.Label | None = None
        self._notify_title: tk.Label | None = None
        self._notify_drag = (0, 0)
        self._notify_after_id: str | None = None

        self.title("ShotCall · 编导工作台")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(int(1400 * max(1, self.scale)), int(sw * 0.94))
        h = min(int(860 * max(1, self.scale)), int(sh * 0.90))
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 3}")
        saved_geometry = str(self.config().get("window_geometry") or "").strip()
        if saved_geometry:
            try:
                self.geometry(saved_geometry)
            except tk.TclError:
                pass
        self.minsize(int(1000 * max(1, self.scale)), int(620 * max(1, self.scale)))
        self.configure(bg=BG)

        self._build_style()
        self._build_ui()
        self.refresh()
        self._refresh_projects()
        self.status.config(text=f"就绪 · {len(self.project.shots)} 镜 / {len(self.project.scenes)} 场")
        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        tray.start(self)
        self.after(250, self._poll_tray)
        self.after(300, self._poll_weather)
        self.after(1200, self.refresh_weather)
        self.after(8000, self._proactive_check)

    # ---------------------------------------------------------- 样式

    def _build_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name).configure(family=FAMILY, size=10)
            except Exception:
                pass
        style.configure(".", background=BG, foreground=INK, font=(FAMILY, 10))
        style.configure("TFrame", background=BG)
        style.configure("TButton", padding=(12, 6), relief="flat", borderwidth=0,
                        background="#e7e4da", foreground=INK)
        style.map("TButton", background=[("active", "#dad6c9")])
        style.configure("Accent.TButton", background=ACCENT, foreground="#fffdf5")
        style.map("Accent.TButton", background=[("active", "#de7b1b")])
        try:
            style.configure("TNotebook.Tab", font=(DISPLAY, 10), padding=(10, 5))
        except tk.TclError:
            pass
        style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=INK,
                        rowheight=int(27 * max(1, self.scale * 0.8)), borderwidth=0, font=(FAMILY, 9))
        style.configure("Treeview.Heading", background="#ebe8de", foreground=MUTED,
                        font=(FAMILY, 9, "bold"), relief="flat", padding=(8, 6))
        style.map("Treeview", background=[("selected", ACCENT_SOFT)], foreground=[("selected", INK)])

    # ---------------------------------------------------------- 布局

    def _build_ui(self) -> None:
        toolbar = tk.Frame(self, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        toolbar.pack(fill="x")

        left = tk.Frame(toolbar, bg=CARD)
        left.pack(side="left", padx=18, pady=10)
        tk.Label(left, text="ShotCall", bg=CARD, fg=INK, font=(SIGNATURE, 22, "bold")).pack(side="left")
        # Remove the visible project summary, but reserve its old width so later
        # toolbar controls stay exactly where they were.
        summary = f"{self.project.title}　{len(self.project.scenes)} 场 / {len(self.project.shots)} 镜"
        gap_width = tkfont.Font(family=FAMILY, size=9).measure(summary)
        tk.Frame(left, bg=CARD, width=gap_width, height=1).pack(side="left", padx=12)
        ttk.Button(left, text="改片名", command=self.rename_project).pack(side="left", padx=(0, 6))
        tk.Label(left, text="AI", bg=CARD, fg=ACCENT, font=(FAMILY, 9, "bold")).pack(side="left", padx=(14, 4))
        self.ai_hint = "说一句，我来安排…"
        self.ai_var = tk.StringVar(value=self.ai_hint)
        self.ai_entry = tk.Entry(left, textvariable=self.ai_var, relief="flat", bd=0, width=24,
                                 font=(FAMILY, 9), bg="#f3f6ff", fg=MUTED,
                                 insertbackground=ACCENT, insertwidth=2,
                                 highlightthickness=1, highlightbackground="#a9b8e5",
                                 highlightcolor=ACCENT, selectbackground=ACCENT_SOFT,
                                 selectforeground=INK)
        self.ai_entry.pack(side="left", ipady=3)
        self.ai_entry.bind("<Return>", lambda e: self.ask_agent_from_entry())
        self.ai_entry.bind("<FocusIn>", self._ai_focus_in)
        self.ai_entry.bind("<FocusOut>", self._ai_focus_out)
        ttk.Button(left, text="调度", style="Accent.TButton",
                   command=self.ask_agent_from_entry).pack(side="left", padx=(4, 0))

        right = tk.Frame(toolbar, bg=CARD)
        right.pack(side="right", padx=14, pady=8)
        tk.Label(right, text="项目", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left", padx=(0, 4))
        self.project_combo = ttk.Combobox(right, textvariable=self.project_var, state="readonly", width=24)
        self.project_combo.pack(side="left", padx=(0, 6))
        self.project_combo.bind("<<ComboboxSelected>>", self._switch_project)
        ttk.Button(right, text="导入", command=self.import_menu).pack(side="left", padx=3)
        ttk.Button(right, text="存档", command=self.archive_current).pack(side="left", padx=3)
        ttk.Button(right, text="项目库", command=lambda: ProjectLibraryDialog(self)).pack(side="left", padx=3)
        ttk.Button(right, text="设置", command=self.open_settings).pack(side="left", padx=3)
        ttk.Button(right, text="导出", command=self.export_menu).pack(side="left", padx=(3, 0))

        self.status = tk.Label(self, text="", bg=CARD, fg=MUTED, anchor="w", font=(FAMILY, 9),
                               padx=12, pady=5, highlightbackground=LINE, highlightthickness=1)
        self.status.pack(fill="x", side="bottom")

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)

        from .home import HomeFrame
        self.home_view = HomeFrame(body, self)
        self.workspace = tk.Frame(body, bg=BG)

        # 左侧导航（进入某个板块后才显示）
        sidebar = tk.Frame(self.workspace, bg=CARD, width=int(150 * max(1, self.scale)),
                           highlightbackground=LINE, highlightthickness=1)
        self.sidebar = sidebar
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text="工作台导航", bg=CARD, fg=MUTED,
                 font=(FAMILY, 8, "bold")).pack(anchor="w", padx=14, pady=(12, 4))
        ttk.Button(sidebar, text="← 返回功能首页", command=self.show_home).pack(fill="x", padx=10, pady=(0, 6))
        self.nav_buttons: dict[str, tk.Button] = {}

        def nav(key: str, label: str) -> None:
            btn = tk.Button(sidebar, text=label, anchor="w", padx=16, pady=10, bg=CARD, fg=MUTED,
                            bd=0, relief="flat", font=(DISPLAY, 11), cursor="hand2",
                            command=lambda k=key: self.show_view(k))
            btn.pack(fill="x")
            self.nav_buttons[key] = btn

        nav("workbench", "  工作台")
        nav("schedule", "  拍摄排程")
        nav("agenda", "  编导日程")
        nav("agent", "  智能体")
        tk.Frame(sidebar, bg=LINE, height=1).pack(fill="x", padx=12, pady=8)
        tk.Label(sidebar, text="规划 — 执行 — 反思", bg=CARD, fg="#8caab7",
                 font=(FAMILY, 8)).pack(anchor="w", padx=14)

        self.content = tk.Frame(self.workspace, bg=BG)
        self.content.pack(side="left", fill="both", expand=True)

        from .workbench import WorkbenchFrame
        self.workbench_view = WorkbenchFrame(self.content, self)
        self.schedule_view = tk.Frame(self.content, bg=BG)
        self.agent_view = AgentFrame(self.content, self)
        self.agenda_view = AgendaFrame(self.content, self)

        # 拍摄排程视图
        sbar = tk.Frame(self.schedule_view, bg=BG)
        sbar.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(sbar, text="拍摄排程", bg=BG, fg=INK, font=(DISPLAY, 14, "bold")).pack(side="left")
        tk.Label(sbar, text="资源档期 + 每日通告", bg=BG, fg=MUTED, font=(FAMILY, 9)).pack(side="left", padx=10)
        self.res_pane_btn = ttk.Button(sbar, text="显示资源档期", command=self._toggle_resource_pane)
        self.res_pane_btn.pack(side="left", padx=(6, 0))
        ttk.Button(sbar, text="AI 约束变更", command=self.ai_constraint).pack(side="left", padx=(6, 0))
        ttk.Combobox(sbar, textvariable=self.strategy, values=["csp", "script"], width=6,
                     state="readonly").pack(side="right", padx=(4, 0))
        ttk.Button(sbar, text="AI 重新排程", style="Accent.TButton", command=self.ai_replan).pack(side="right", padx=4)
        ttk.Button(sbar, text="手动重排", command=self.replan).pack(side="right", padx=4)
        tk.Label(sbar, text="策略", bg=BG, fg=MUTED, font=(FAMILY, 9)).pack(side="right")

        self.alert = tk.Label(self.schedule_view, text="", bg=DANGER_SOFT, fg=DANGER, anchor="w",
                              font=(FAMILY, 9), padx=12, pady=6)
        paned = ttk.PanedWindow(self.schedule_view, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=10, pady=(0, 6))
        self.paned = paned

        left_card = tk.Frame(paned, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        tk.Label(left_card, text="资源档期", bg=CARD, fg=MUTED, font=(FAMILY, 9, "bold")).pack(
            anchor="w", padx=12, pady=(10, 0))
        tk.Label(left_card, text="展开资源后选中，再点下方按钮改时间", bg=CARD, fg="#8caab7", font=(FAMILY, 8)).pack(
            anchor="w", padx=12, pady=(0, 4))
        cat_row = tk.Frame(left_card, bg=CARD)
        cat_row.pack(fill="x", padx=10, pady=(0, 2))
        self.res_kind = tk.StringVar(value="location")
        self.res_cat_btns: dict[str, tk.Button] = {}
        for kind, label in (("location", "场地"), ("cast", "演员"), ("prop", "道具"), ("equipment", "器材")):
            b = tk.Button(cat_row, text=label, command=lambda k=kind: self._set_res_kind(k),
                          bg=CARD, fg=MUTED, relief="flat", bd=0, font=(FAMILY, 9),
                          padx=4, pady=2, cursor="hand2")
            b.pack(side="left", padx=(0, 2))
            self.res_cat_btns[kind] = b
        search_row = tk.Frame(left_card, bg=CARD)
        search_row.pack(fill="x", padx=10, pady=(0, 2))
        tk.Label(search_row, text="搜索", bg=CARD, fg="#8caab7", font=(FAMILY, 8)).pack(side="left")
        self.res_filter = tk.StringVar()
        res_search = tk.Entry(search_row, textvariable=self.res_filter, relief="solid", bd=1,
                              font=(FAMILY, 9), width=12)
        res_search.pack(side="left", fill="x", expand=True, padx=(4, 0), ipady=2)
        res_search.bind("<KeyRelease>", lambda e: self._fill_resources())
        self.res_tree = ttk.Treeview(left_card, columns=("when",), show="tree headings")
        self.res_tree.heading("#0", text="名称", anchor="w")
        self.res_tree.heading("when", text="可用时间", anchor="w")
        self.res_tree.column("#0", width=int(105 * self.scale), stretch=False)
        self.res_tree.column("when", width=int(220 * self.scale), stretch=True)
        rv = ttk.Scrollbar(left_card, orient="vertical", command=self.res_tree.yview)
        self.res_tree.configure(yscrollcommand=rv.set)
        rv.pack(side="right", fill="y")
        self.res_tree.pack(fill="both", expand=True, padx=6, pady=(2, 8))
        ttk.Button(left_card, text="编辑选中资源档期", command=self.edit_selected_resource).pack(
            fill="x", padx=10, pady=(0, 8))
        self.res_tree.tag_configure("kind", foreground=MUTED, font=(FAMILY, 9, "bold"))
        self.res_tree.bind("<Button-1>", self._on_res_click)
        self.res_tree.bind("<Return>", lambda e: self.edit_selected_resource())
        self.res_tree.bind("<<TreeviewOpen>>", self._on_res_open)
        self._set_res_kind("location")
        paned.add(left_card, weight=1)

        center = tk.Frame(paned, bg=BG)
        bar = tk.Frame(center, bg=BG)
        bar.pack(fill="x", pady=(0, 6))
        tk.Label(bar, text="搜索", bg=BG, fg=MUTED, font=(FAMILY, 9)).pack(side="left")
        entry = tk.Entry(bar, textvariable=self.filter_text, width=24, relief="solid", bd=1,
                         font=(FAMILY, 10))
        entry.pack(side="left", padx=(6, 12), ipady=3)
        entry.bind("<KeyRelease>", lambda e: self._fill_table())
        ttk.Checkbutton(bar, text="只看未排", variable=self.only_open,
                        command=self._fill_table).pack(side="left")
        tk.Label(bar, text="双击一行即可编辑", bg=BG, fg="#8caab7", font=(FAMILY, 9)).pack(side="left", padx=16)
        self.stats_label = tk.Label(bar, text="", bg=BG, fg=MUTED, font=(FAMILY, 9))
        self.stats_label.pack(side="right")

        table_card = tk.Frame(center, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        table_card.pack(fill="both", expand=True)
        cols = ("time", "shot", "scene", "size", "tech", "desc", "loc", "cast", "props", "equip", "dur")
        heads = ("时间", "镜号", "场次", "景别", "手法", "画面", "场地", "演员", "道具", "器材", "时长")
        widths = (100, 60, 58, 58, 72, 240, 120, 150, 115, 105, 50)
        self.tree = ttk.Treeview(table_card, columns=cols, show="headings", selectmode="browse")
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h, anchor="w")
            self.tree.column(c, width=int(w * self.scale * 0.95), anchor="w", stretch=(c == "desc"),
                             minwidth=int(44 * self.scale))
        vs = ttk.Scrollbar(table_card, orient="vertical", command=self.tree.yview)
        hs = ttk.Scrollbar(table_card, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        vs.pack(side="right", fill="y")
        hs.pack(side="bottom", fill="x")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.tag_configure("day", background="#dfe8fb", foreground=INK, font=(FAMILY, 9, "bold"))
        self.tree.tag_configure("shot", background=CARD)
        self.tree.tag_configure("odd", background="#fbfaf4")
        self.tree.tag_configure("conflict", foreground=DANGER)
        self.tree.tag_configure("empty", foreground=MUTED, font=(FAMILY, 10))
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double)
        self.tree.bind("<Return>", lambda e: self.edit_current())
        paned.add(center, weight=9)
        self.schedule_view.pack_forget()
        self.show_home()

    def show_home(self) -> None:
        """启动页：功能板块；进入后才显示左侧工作台导航。"""
        self.workspace.pack_forget()
        if not self.home_view.winfo_manager():
            self.home_view.pack(fill="both", expand=True)

    def enter_workspace(self, key: str = "workbench") -> None:
        self.home_view.pack_forget()
        if not self.workspace.winfo_manager():
            self.workspace.pack(fill="both", expand=True)
        self.show_view(key)

    def _highlight_nav(self, key: str) -> None:
        for k, btn in self.nav_buttons.items():
            btn.configure(bg=ACCENT_SOFT if k == key else CARD, fg=INK if k == key else MUTED)

    def show_view(self, key: str) -> None:
        if key == "agenda":
            self.workbench_view.pack_forget()
            self.schedule_view.pack_forget()
            self.agent_view.pack_forget()
            self.agenda_view.pack(fill="both", expand=True)
            self.agenda_view.refresh()
            self._highlight_nav(key)
            return
        if key == "agent":
            self.schedule_view.pack_forget()
            self.workbench_view.pack_forget()
            self.agenda_view.pack_forget()
            self.agent_view.pack(fill="both", expand=True)
        elif key == "schedule":
            self.workbench_view.pack_forget()
            self.agent_view.pack_forget()
            self.agenda_view.pack_forget()
            self.schedule_view.pack(fill="both", expand=True)
            self.after(80, self._position_resource_pane)
        else:
            self.schedule_view.pack_forget()
            self.agent_view.pack_forget()
            self.agenda_view.pack_forget()
            self.workbench_view.pack(fill="both", expand=True)
            self.workbench_view.refresh()
        self._highlight_nav(key)

    # ---------------------------------------------------------- 托盘 / 桌面提醒

    def save_geometry(self) -> None:
        try:
            cfg = self.config()
            cfg["window_geometry"] = self.geometry()
            self.save_config(cfg)
        except Exception:
            pass

    def hide_to_tray(self) -> None:
        self.save_geometry()
        if self._quitting:
            return
        if not self.tray_available:
            self.quit_app()
            return
        self.withdraw()
        cfg = self.config()
        timeout = cfg.get("tray_notify_timeout", 3)
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            timeout = 3.0
        self.show_reminder_popup(
            "已最小化到系统托盘。关闭窗口后提醒仍会继续弹出；\n"
            "右键托盘图标可打开 ShotCall、检查提醒或退出。",
            title="ShotCall 仍在运行", sound=False, timeout=timeout,
        )

    def restore_window(self) -> None:
        try:
            self.deiconify()
            self.state("normal")
            self.lift()
            self.focus_force()
        except tk.TclError:
            pass

    def quit_app(self) -> None:
        self.save_geometry()
        self._quitting = True
        icon = getattr(self, "tray_icon", None)
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        self.destroy()

    def _poll_tray(self) -> None:
        try:
            while True:
                action = self._tray_queue.get_nowait()
                if action == "show":
                    self.restore_window()
                elif action == "check":
                    if hasattr(self, "workbench_view"):
                        self.workbench_view._popup_reminders(force=True)
                elif action == "settings":
                    self.restore_window()
                    self.open_settings()
                elif action == "quit":
                    self.quit_app()
                    return
        except queue.Empty:
            pass
        if not self._quitting:
            self.after(250, self._poll_tray)

    def _notification_position(self, w: int, h: int) -> tuple[int, int]:
        cfg = self.config()
        mode = cfg.get("notify_position", "bottom-right")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        if mode == "custom":
            x = int(cfg.get("notify_x", 100))
            y = int(cfg.get("notify_y", 100))
        elif mode == "top-left":
            x, y = 24, 24
        elif mode == "top-right":
            x, y = sw - w - 24, 24
        elif mode == "bottom-left":
            x, y = 24, sh - h - 60
        elif mode == "center":
            x, y = (sw - w) // 2, (sh - h) // 2
        else:
            x, y = sw - w - 24, sh - h - 60
        x = max(0, min(x, sw - w))
        y = max(0, min(y, sh - h))
        return x, y

    def _close_notification(self) -> None:
        self._cancel_notification_timeout()
        win = getattr(self, "_notify_win", None)
        self._notify_win = None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def _cancel_notification_timeout(self) -> None:
        after_id = getattr(self, "_notify_after_id", None)
        self._notify_after_id = None
        if after_id:
            try:
                self.after_cancel(after_id)
            except Exception:
                pass

    def _schedule_notification_close(self, timeout: float | None) -> None:
        self._cancel_notification_timeout()
        if timeout is None or timeout <= 0:
            return
        try:
            self._notify_after_id = self.after(int(timeout * 1000), self._close_notification)
        except Exception:
            self._notify_after_id = None

    def _notification_style(self) -> tuple[int, int]:
        cfg = self.config()
        key = cfg.get("notify_size", "large")
        return NOTIFY_SIZE_STYLES.get(key, NOTIFY_SIZE_STYLES["large"])

    def _play_notification_sound(self) -> None:
        if not self.config().get("notify_sound", True):
            return
        try:
            import winsound
            try:
                winsound.PlaySound("SystemNotification", winsound.SND_ALIAS | winsound.SND_ASYNC)
            except Exception:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            pass

    def show_reminder_popup(self, message: str, title: str = "ShotCall · 主动提醒",
                            sound: bool = True, timeout: float | None = None) -> None:
        width, base_font = self._notification_style()
        wrap = width - 44
        win = getattr(self, "_notify_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    self._notify_title.config(text=title, font=(FAMILY, base_font + 1, "bold"))
                    self._notify_label.config(text=message, wraplength=wrap,
                                              font=(FAMILY, base_font))
                    win.title(title)
                    win.deiconify()
                    win.lift()
                    win.attributes("-topmost", True)
                    win.update_idletasks()
                    height = max(160, win.winfo_reqheight())
                    x, y = self._notification_position(width, height)
                    win.geometry(f"{width}x{height}+{x}+{y}")
                    if sound:
                        self._play_notification_sound()
                    self._schedule_notification_close(timeout)
                    return
            except tk.TclError:
                pass
        win = tk.Toplevel(self)
        self._notify_win = win
        win.title(title)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=CARD, highlightbackground=LINE, highlightthickness=1)
        win.protocol("WM_DELETE_WINDOW", self._close_notification)

        head = tk.Frame(win, bg=INK)
        head.pack(fill="x")
        self._notify_title = tk.Label(head, text=title, bg=INK, fg="#ffffff",
                                      font=(FAMILY, base_font + 1, "bold"), padx=14, pady=10, anchor="w")
        self._notify_title.pack(side="left", fill="x", expand=True)
        tk.Button(head, text="×", command=self._close_notification, bg=INK, fg="#ffffff",
                  bd=0, relief="flat", font=(FAMILY, base_font + 2, "bold"), padx=12,
                  cursor="hand2").pack(side="right")

        self._notify_label = tk.Label(win, text=message, bg=CARD, fg=INK, justify="left",
                                      anchor="w", wraplength=wrap, font=(FAMILY, base_font),
                                      padx=14, pady=12)
        self._notify_label.pack(fill="x")
        btns = tk.Frame(win, bg=CARD)
        btns.pack(fill="x", padx=12, pady=(0, 10))
        ttk.Button(btns, text="知道了", command=self._close_notification).pack(side="right")
        ttk.Button(btns, text="打开 ShotCall", style="Accent.TButton",
                   command=lambda: (self._close_notification(), self.restore_window(),
                                    self.enter_workspace("workbench"))).pack(side="right", padx=(0, 6))
        tk.Label(win, text="拖动标题栏可记住弹窗位置", bg=CARD, fg="#8caab7",
                 font=(FAMILY, max(8, base_font - 2))).pack(anchor="w", padx=14, pady=(0, 8))

        def start_move(event=None):
            self._notify_drag = (win.winfo_pointerx() - win.winfo_x(),
                                 win.winfo_pointery() - win.winfo_y())

        def do_move(event=None):
            x = win.winfo_pointerx() - self._notify_drag[0]
            y = win.winfo_pointery() - self._notify_drag[1]
            win.geometry(f"+{x}+{y}")

        def end_move(event=None):
            cfg = self.config()
            cfg["notify_position"] = "custom"
            cfg["notify_x"] = win.winfo_x()
            cfg["notify_y"] = win.winfo_y()
            self.save_config(cfg)

        for widget in (head, self._notify_title):
            widget.bind("<Button-1>", start_move)
            widget.bind("<B1-Motion>", do_move)
            widget.bind("<ButtonRelease-1>", end_move)

        win.update_idletasks()
        height = max(160, win.winfo_reqheight())
        x, y = self._notification_position(width, height)
        win.geometry(f"{width}x{height}+{x}+{y}")
        if sound:
            self._play_notification_sound()
        self._schedule_notification_close(timeout)

    # ---------------------------------------------------------- 数据

    def _load_weather(self):
        p = self.project
        return load_weather(p.lat, p.lon, p.start_date, p.start_date + timedelta(days=9),
                            self.data_dir / "weather_cache.json", offline=True)

    def _personal_weather_location(self) -> tuple[str, float, float]:
        """Manual coordinates override; otherwise use IP-located cache or the project."""
        cfg = self.config()
        project = self.project
        city = str(cfg.get("weather_city") or cfg.get("weather_auto_city") or project.city or "").strip()
        try:
            lat = float(cfg.get("weather_lat") or cfg.get("weather_auto_lat") or project.lat or 0)
        except (TypeError, ValueError):
            lat = float(project.lat or 0)
        try:
            lon = float(cfg.get("weather_lon") or cfg.get("weather_auto_lon") or project.lon or 0)
        except (TypeError, ValueError):
            lon = float(project.lon or 0)
        if not lat or not lon:
            lat, lon = float(project.lat or 0), float(project.lon or 0)
        return city, lat, lon

    def _load_personal_weather(self):
        city, lat, lon = self._personal_weather_location()
        today = date.today()
        return load_weather(lat, lon, today, today + timedelta(days=9),
                            self.data_dir / "weather_personal_cache.json", offline=True)

    def weather_text(self, day: date, personal: bool = True) -> str:
        cfg = self.config()
        if personal:
            city = self._personal_weather_location()[0] or "个人地点"
        else:
            city = str(cfg.get("weather_city") or self.project.city or "").strip() or "拍摄地"
        w = None
        if personal:
            w = self.personal_weather.get(day.isoformat())
            # Default personal location is the same as the project location.
            if w is None and not cfg.get("weather_lat") and not cfg.get("weather_lon"):
                w = self.weather.get(day.isoformat())
        else:
            w = self.weather.get(day.isoformat())
        if w is None:
            return "天气：暂无预报"
        temp = f"{w.temp_max:.0f}°C" if w.temp_max is not None else "—"
        source = "（缓存）" if w.source == "cache" else ""
        return f"天气：{city} {w.text} {temp} 降水 {w.rain_prob}%{source}"

    def weather_brief(self, day: date) -> str:
        w = self.personal_weather.get(day.isoformat())
        if w is None:
            return ""
        temp = f"{w.temp_max:.0f}°C" if w.temp_max is not None else ""
        return f"{w.text} {temp}".strip()

    def refresh_weather(self) -> None:
        """Fetch live project and personal weather without blocking the UI."""
        if getattr(self, "_weather_thread_running", False):
            return
        self._weather_thread_running = True
        try:
            self.status.config(text="天气更新中…")
        except Exception:
            pass
        project = self.project
        cfg = self.config()
        manual_location = bool(cfg.get("weather_lat") or cfg.get("weather_lon"))
        city, lat, lon = self._personal_weather_location()
        today = date.today()
        project_cache = self.data_dir / "weather_cache.json"
        personal_cache = self.data_dir / "weather_personal_cache.json"

        def work() -> None:
            detected = None
            try:
                if not manual_location:
                    detected = detect_location()
                if detected:
                    personal_city, personal_lat, personal_lon = detected
                else:
                    personal_city, personal_lat, personal_lon = city, lat, lon
                project_days = load_weather(
                    float(project.lat), float(project.lon),
                    project.start_date, project.start_date + timedelta(days=9),
                    project_cache, offline=False,
                )
                personal_days = load_weather(
                    personal_lat, personal_lon, today, today + timedelta(days=9),
                    personal_cache, offline=False,
                )
                self._weather_queue.put(("ok", project_days, personal_days, detected, ""))
            except Exception as exc:
                self._weather_queue.put(("err", {}, {}, None, str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _poll_weather(self) -> None:
        try:
            while True:
                kind, project_days, personal_days, detected, error = self._weather_queue.get_nowait()
                self._weather_thread_running = False
                if kind == "ok":
                    if detected:
                        auto_city, auto_lat, auto_lon = detected
                        auto_cfg = self.config()
                        auto_cfg["weather_auto_city"] = auto_city or self.project.city or ""
                        auto_cfg["weather_auto_lat"] = f"{auto_lat:.6f}"
                        auto_cfg["weather_auto_lon"] = f"{auto_lon:.6f}"
                        self.save_config(auto_cfg)
                    if project_days:
                        self.weather.update(project_days)
                        save_weather_cache(self.data_dir / "weather_cache.json", project_days)
                    if personal_days:
                        self.personal_weather.update(personal_days)
                        save_weather_cache(self.data_dir / "weather_personal_cache.json", personal_days)
                    try:
                        self.status.config(text="天气已更新")
                    except Exception:
                        pass
                    if hasattr(self, "workbench_view"):
                        self.workbench_view.update_weather()
                    if hasattr(self, "agenda_view"):
                        self.agenda_view.update_weather()
                        self.agenda_view.refresh()
                    if hasattr(self, "tree"):
                        self._fill_table()
                else:
                    try:
                        self.status.config(text=f"天气更新失败：{error[:80]}")
                    except Exception:
                        pass
        except queue.Empty:
            pass
        if not getattr(self, "_quitting", False):
            self.after(300, self._poll_weather)

    def reload(self) -> None:
        self.project = load_project(self.data_dir)
        self.weather = self._load_weather()
        self.personal_weather = self._load_personal_weather()
        self.schedule = schedule(self.project, strategy=self.strategy.get(), weather=self.weather)
        self.refresh()
        if hasattr(self, "agent_view"):
            self.agent_view.reload_history()

    def refresh(self) -> None:
        self._fill_resources()
        self._fill_table()
        if hasattr(self, "workbench_view"):
            self.workbench_view.refresh()
        if hasattr(self, "agenda_view"):
            self.agenda_view.refresh()

    @staticmethod
    def _window_text(window) -> str:
        if window.start == window.end:
            return "不可用"
        if window.start.date() == window.end.date():
            return f"{window.start:%m-%d %H:%M}–{window.end:%H:%M}"
        return f"{window.start:%m-%d %H:%M}–{window.end:%m-%d %H:%M}"

    def _set_res_kind(self, kind: str) -> None:
        self.res_kind.set(kind)
        for k, btn in self.res_cat_btns.items():
            btn.configure(bg=ACCENT_SOFT if k == kind else CARD, fg=ACCENT if k == kind else MUTED)
        if hasattr(self, "res_tree"):
            self._fill_resources()

    def _fill_resources(self) -> None:
        self.res_tree.delete(*self.res_tree.get_children())
        kind = self.res_kind.get()
        q = self.res_filter.get().strip().casefold()
        items = sorted(
            (r for r in self.project.resources.values() if r.kind == kind),
            key=lambda x: x.id,
        )
        if q:
            items = [r for r in items if q in r.name.casefold()]
        if not items:
            self.res_tree.insert("", "end", iid="res_empty", text="",
                                 values=("没有匹配的资源" if q else "这一类还没有资源",), tags=("kind",))
            return
        for r in items:
            if len(r.windows) > 1:
                parent_text = f"{len(r.windows)} 段档期"
            elif r.windows:
                parent_text = self._window_text(r.windows[0])
            else:
                parent_text = "全程"
            rid = f"res:{r.id}"
            self.res_tree.insert("", "end", text=r.name, values=(parent_text,), iid=rid, open=False)
            for i, window in enumerate(r.windows if len(r.windows) > 1 else []):
                self.res_tree.insert(rid, "end", text=f"第 {i + 1} 段",
                                     values=(self._window_text(window),), iid=f"resw:{r.id}:{i}")

    def _on_res_click(self, event) -> None:
        iid = self.res_tree.identify_row(event.y)
        if iid:
            self.res_tree.focus(iid)

    def _on_res_open(self, _event=None) -> None:
        opened = self.res_tree.focus()
        if not opened or not self.res_tree.get_children(opened):
            return
        for iid in self.res_tree.get_children(""):
            if iid != opened and self.res_tree.get_children(iid):
                self.res_tree.item(iid, open=False)

    def _toggle_resource_pane(self) -> None:
        self._res_pane_visible = not getattr(self, "_res_pane_visible", False)
        try:
            cfg = self.config()
            cfg["resource_pane_visible"] = self._res_pane_visible
            self.save_config(cfg)
        except Exception:
            pass
        self._position_resource_pane()

    def _position_resource_pane(self) -> None:
        try:
            width = int(360 * max(1, self.scale)) if getattr(self, "_res_pane_visible", False) else 0
            self.paned.sashpos(0, width)
        except tk.TclError:
            pass
        if hasattr(self, "res_pane_btn"):
            self.res_pane_btn.config(text="隐藏资源档期" if getattr(self, "_res_pane_visible", False)
                                     else "显示资源档期")

    def _name(self, rid: str) -> str:
        r = self.project.resource(rid)
        return r.name if r else rid

    def _fill_table(self) -> None:
        self.tree.delete(*self.tree.get_children())
        if self.only_open.get():
            self._fill_open()
            return

        q = self.filter_text.get().strip().lower()
        last_day = None
        shown = 0
        for i, (day, slot) in enumerate(
            (d, s) for d in self.schedule.days for s in d.slots
        ):
            sh = slot.shot
            if q and q not in f"{sh.id} {sh.desc} {sh.size} {sh.technique} {self._name(sh.location)}".lower():
                continue
            if day.date != last_day:
                last_day = day.date
                w = self.weather.get(day.date.isoformat())
                wx = f" · {w.text} {w.rain_prob}%" if w else ""
                locs = "、".join(dict.fromkeys(self._name(x.location) for x in day.slots))
                self.tree.insert("", "end", iid=f"day:{day.date}", tags=("day",), values=(
                    f"{day.date:%m-%d} {WEEKDAY[day.date.weekday()]}", "", "", "", "",
                    f"{locs}　{len(day.slots)} 镜 · {day.total_min} 分钟{wx}", "", "", "", "", ""))
            self.tree.insert("", "end", iid=f"shot:{sh.id}", tags=("odd" if i % 2 else "shot",), values=(
                f"{slot.start:%H:%M}–{slot.end:%H:%M}", sh.id, f"第{sh.scene}场", sh.size, sh.technique,
                sh.desc, self._name(sh.location),
                "、".join(self._name(x) for x in sh.cast),
                "、".join(self._name(x) for x in sh.props),
                "、".join(self._name(x) for x in sh.equipment),
                sh.duration_min))
            shown += 1
        if shown == 0:
            search_term = self.filter_text.get().strip()
            if search_term:
                message = "没有匹配的镜头。换个关键词试试。"
            else:
                message = "当前项目还没有镜头。"
            self.tree.insert("", "end", iid="empty:filter", tags=("empty",), values=(
                "", "", "", "", "", message, "", "", "", "", ""))
        self._update_alert()
        total = len(self.schedule.flat())
        self.stats_label.config(text=(f"匹配 {shown} / 共 {total} 镜" if q else f"{self.schedule.objective.get('天数', 0)} 天 · {total} 镜"))

    def _fill_open(self) -> None:
        q = self.filter_text.get().strip().lower()
        all_rows = list(self.schedule.unscheduled)
        rows = [
            (shot, why) for shot, why in all_rows
            if not q or q in f"{shot.id} {shot.desc} {shot.size} {shot.technique} {self._name(shot.location)}".lower()
        ]
        if rows:
            self.tree.insert("", "end", iid="day:open", tags=("day",), values=(
                f"未排 · {len(rows)} 镜", "", "", "", "", "双击某行编辑；改档期后会自动重排", "", "", "", "", ""))
            for shot, _why in rows:
                self.tree.insert("", "end", iid=f"shot:{shot.id}", tags=("conflict",), values=(
                    "未排", shot.id, f"第{shot.scene}场", shot.size, shot.technique, shot.desc,
                    self._name(shot.location),
                    "、".join(self._name(x) for x in shot.cast),
                    "、".join(self._name(x) for x in shot.props),
                    "、".join(self._name(x) for x in shot.equipment),
                    shot.duration_min))
        else:
            search_term = self.filter_text.get().strip()
            if search_term:
                message = "“只看未排”里没有匹配项。"
            else:
                message = "所有镜头都已排入，没有未排镜头。"
            self.tree.insert("", "end", iid="empty:open", tags=("empty",), values=(
                "", "", "", "", "", message, "", "", "", "", ""))
        self.stats_label.config(text=f"{len(rows)} 镜未排" + (f" · 匹配 {len(rows)} / 共 {len(all_rows)}" if q else ""))
        self._update_alert()

    def _update_alert(self) -> None:
        rows = self.schedule.unscheduled
        if rows:
            text = "　".join(f"· {s.id}：{why}" for s, why in rows[:3])
            more = f"　（共 {len(rows)} 镜）" if len(rows) > 3 else ""
            self.alert.config(text="排不进　" + text + more)
            if not self.alert.winfo_ismapped():
                self.alert.pack(fill="x", before=self.paned)
        else:
            self.alert.pack_forget()

    # ---------------------------------------------------------- 交互

    def select_and_see(self, shot_id: str) -> None:
        item = f"shot:{shot_id}"
        try:
            self.tree.selection_set(item)
            self.tree.see(item)
            self.current_shot = shot_id
        except tk.TclError:
            pass

    def _on_select(self, _event=None) -> None:
        sel = self.tree.selection()
        if sel and sel[0].startswith("shot:"):
            self.current_shot = sel[0].split(":", 1)[1]

    def _on_double(self, _event=None) -> None:
        self.edit_current()

    def edit_current(self) -> None:
        sel = self.tree.selection()
        if not sel or not sel[0].startswith("shot:"):
            return
        shot_id = sel[0].split(":", 1)[1]
        ShotEditor(self, shot_id)

    # ---- 项目库 ----

    def _refresh_projects(self, select_label: str = "") -> None:
        self._lib_entries = self.library.entries()
        labels = ["当前工作副本"] + [Library.label(e) for e in self._lib_entries]
        self.project_combo["values"] = labels
        if select_label and select_label in labels:
            self.project_var.set(select_label)
        elif self.project_var.get() not in labels:
            self.project_var.set("当前工作副本")

    def _agent_busy(self) -> bool:
        return bool(
            getattr(self, "_ai_import_running", False)
            or getattr(getattr(self, "agent_view", None), "_running", False)
        )

    def _switch_project(self, _event=None) -> None:
        idx = self.project_combo.current()
        if idx <= 0:
            return
        if self._agent_busy():
            messagebox.showinfo("先停止智能体", "智能体或 AI 导入还在执行，请先点“停止”或等它结束，再切换项目。")
            return
        entry = self._lib_entries[idx - 1]
        try:
            self.library.archive(self.data_dir, "切换前自动备份", autosave=True)
            if not self.library.restore(entry["id"], self.data_dir):
                messagebox.showerror("切换失败", "这个存档的文件夹不见了")
                return
            self.reload()
            self._last_proactive_text = ""
            if hasattr(self, "workbench_view"):
                self.workbench_view.reset_project_state()
            if hasattr(self, "agenda_view"):
                self.agenda_view.reset_project_state()
            if hasattr(self, "agent_view"):
                self.agent_view.reset_project_state()
            self.project_var.set(Library.label(entry))
            self.status.config(text=f"已切换到：{entry.get('title') or entry.get('name')}（{entry.get('shots', 0)} 镜）")
        except Exception as exc:
            messagebox.showerror("切换失败", str(exc))

    def switch_to_entry(self, entry_id: str) -> bool:
        if self._agent_busy():
            messagebox.showinfo("先停止智能体", "智能体或 AI 导入还在执行，请先停止或等它结束。")
            return False
        entry = next((e for e in self._lib_entries if e["id"] == entry_id), None)
        if entry is None:
            return False
        try:
            self.library.archive(self.data_dir, "切换前自动备份", autosave=True)
            if not self.library.restore(entry_id, self.data_dir):
                messagebox.showerror("切换失败", "这个存档的文件夹不见了")
                return False
            self.reload()
            self._last_proactive_text = ""
            if hasattr(self, "workbench_view"):
                self.workbench_view.reset_project_state()
            if hasattr(self, "agenda_view"):
                self.agenda_view.reset_project_state()
            if hasattr(self, "agent_view"):
                self.agent_view.reset_project_state()
            self.project_var.set(Library.label(entry))
            self.status.config(text=f"已切换到：{entry.get('title') or entry.get('name')}（{entry.get('shots', 0)} 镜）")
            return True
        except Exception as exc:
            messagebox.showerror("切换失败", str(exc))
            return False

    def new_empty_project(self, name: str) -> bool:
        if self._agent_busy():
            messagebox.showinfo("先停止智能体", "智能体或 AI 导入还在执行，请先停止或等它结束。")
            return False
        name = name.strip() or "新项目"
        try:
            self.library.archive(self.data_dir, "新建前自动备份", autosave=True)
            project_path = self.data_dir / "project.json"
            prefs_path = self.data_dir / "preferences.json"
            proj = json.loads(project_path.read_text(encoding="utf-8")) if project_path.exists() else {}
            prefs = json.loads(prefs_path.read_text(encoding="utf-8")) if prefs_path.exists() else {}
            proj.update({
                "title": name, "start_date": date.today().isoformat(), "days": 3,
                "scenes": [], "shots": [],
            })
            prefs["rest_days"] = []
            prefs["no_night_weekdays"] = []
            prefs["no_shoot_weekdays"] = []
            prefs["no_shoot_dates"] = []
            prefs["latest_wrap"] = ""
            prefs["max_work_minutes_per_day"] = 0
            prefs["max_consecutive_shoot_days"] = 0
            project_path.write_text(json.dumps(proj, ensure_ascii=False, indent=2), encoding="utf-8")
            prefs_path.write_text(json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8")
            (self.data_dir / "resources.json").write_text(
                json.dumps({"locations": [], "cast": [], "props": [], "equipment": []}, ensure_ascii=False, indent=2),
                encoding="utf-8")
            (self.data_dir / "agenda.json").write_text(json.dumps({"items": []}, ensure_ascii=False, indent=2),
                                                       encoding="utf-8")
            personal_path = self.data_dir / "personal.json"
            personal = json.loads(personal_path.read_text(encoding="utf-8")) if personal_path.exists() else {}
            personal["tasks"] = []
            personal["history"] = []
            personal["last_snapshot"] = None
            personal_path.write_text(json.dumps(personal, ensure_ascii=False, indent=2), encoding="utf-8")
            for name_file in ("project_memory.json", "agent_history.json",
                              "pending_constraint.json", "undo_constraint.json"):
                try:
                    (self.data_dir / name_file).unlink()
                except FileNotFoundError:
                    pass
            if self.out_dir.exists():
                shutil.rmtree(self.out_dir, ignore_errors=True)
            db.sync_all_from_json(self.data_dir)
            self.reload()
            self._last_proactive_text = ""
            if hasattr(self, "workbench_view"):
                self.workbench_view.reset_project_state()
            if hasattr(self, "agenda_view"):
                self.agenda_view.reset_project_state()
            if hasattr(self, "agent_view"):
                self.agent_view.reset_project_state()
            self._refresh_projects()
            self.project_var.set("当前工作副本")
            self.status.config(text=f"已新建空项目：{name}　（原项目已自动备份）")
            return True
        except Exception as exc:
            messagebox.showerror("新建失败", str(exc))
            return False

    def archive_current(self) -> None:
        name = simpledialog.askstring("存档当前项目", "起个名字（比如：归途-第二版）",
                                      initialvalue=self.project.title, parent=self)
        if not name:
            return
        entry = self.library.archive(self.data_dir, name.strip())
        self._refresh_projects(Library.label(entry))
        self.status.config(text=f"已存档：{name}")

    def edit_selected_resource(self) -> None:
        sel = self.res_tree.selection()
        iid = sel[0] if sel else self.res_tree.focus()
        if not iid:
            messagebox.showinfo("先选资源", "先在资源列表里选中一个资源，再点“编辑选中资源档期”。")
            return
        if iid.startswith("resw:"):
            rid = iid.split(":", 2)[1]
        elif iid.startswith("res:"):
            rid = iid.split(":", 1)[1]
        else:
            return
        ResourceDialog(self, rid)

    def ai_replan(self) -> None:
        self.ask_agent("按当前约束把整部片重新排一次，先说明每天拍哪些镜、哪些镜头排不进及原因。")

    def ai_constraint(self) -> None:
        """Open the agent with a dedicated entry for temporary constraints."""
        self.enter_workspace("agent")
        self.agent_view.entry.delete(0, "end")
        self.agent_view.entry.insert(0, "临时变化：")
        self.agent_view.entry.focus_set()
        self.agent_view.entry.icursor("end")

    def replan(self) -> None:
        self.schedule = schedule(self.project, strategy=self.strategy.get(), weather=self.weather)
        self.refresh()
        self.status.config(text="已重新排程")

    def _equip_text(self, shot) -> str:
        names, missing = crew.equipment_view(self.project, shot)
        text = "、".join(names)
        if missing:
            text += "（缺）" if not text else "　缺器材"
        return text

    def export_menu(self) -> None:
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="导出通告表（Excel + HTML）", command=self.export)
        menu.add_separator()
        menu.add_command(label="导出分镜提示词（CSV + HTML）", command=self.export_prompts)
        menu.add_command(label="批量生成参考图…", command=self.batch_images)
        menu.add_separator()
        menu.add_command(label="打开输出文件夹", command=self.open_output_folder)
        menu.add_command(label="打开参考图文件夹", command=self.open_reference_folder)
        menu.add_command(label="参考图画廊…", command=lambda: ReferenceGalleryDialog(self))
        menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())

    def open_output_folder(self) -> None:
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(self.out_dir)  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showwarning("打开失败", str(exc))

    def open_reference_folder(self) -> None:
        try:
            refs = self.out_dir / "refs"
            refs.mkdir(parents=True, exist_ok=True)
            os.startfile(refs)  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showwarning("打开失败", str(exc))

    def export_prompts(self) -> None:
        try:
            csv_path, html_path = imagegen.export_prompts(self.project, self.schedule, self.out_dir)
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc))
            return
        self.status.config(text=f"提示词已导出：{csv_path.name} / {html_path.name}")
        messagebox.showinfo("导出完成", f"已保存：\n{csv_path}\n{html_path}")

    def batch_images(self) -> None:
        cfg = self.config()
        if not (cfg.get("image_base_url") and cfg.get("image_key") and cfg.get("image_model")):
            messagebox.showwarning("还没配置绘图接口",
                                   "「设置」里填绘图接口地址、模型名、Key 后才能批量出图。\n"
                                   "也可以先「导出分镜提示词」，拿去即梦/Midjourney/Flux 里贴。")
            return
        shots = [s.shot for d in self.schedule.days for s in d.slots]
        if not messagebox.askyesno("批量生成参考图", f"将调用接口生成 {len(shots)} 张图，可能产生费用。继续？"):
            return
        gen = imagegen.GenConfig(
            provider=cfg.get("image_provider", "openai"),
            base_url=cfg.get("image_base_url", ""),
            api_key=cfg.get("image_key", ""),
            model=cfg.get("image_model", ""),
        )
        provider = imagegen.make_provider(gen)
        out = self.out_dir / "refs"
        done, failed = 0, []
        for shot in shots:
            ref = imagegen.reference_path(self.out_dir / "refs", self.project, shot)
            try:
                provider.generate(
                    imagegen.build_prompt(self.project, shot, has_reference=bool(ref)),
                    out / f"{shot.id}.png", reference=ref)
                done += 1
                self.status.config(text=f"生成中… {done}/{len(shots)}（{shot.id}）")
                self.update()
            except Exception as exc:
                failed.append(f"{shot.id}: {exc}")
        imagegen.export_prompts(self.project, self.schedule, self.out_dir)
        self.status.config(text=f"参考图完成 {done}/{len(shots)}，失败 {len(failed)}")
        messagebox.showinfo("生成完成", f"成功 {done} 张，失败 {len(failed)} 张。\n图片在 {out}")
        if failed:
            print("\n".join(failed[:10]))

    def export(self) -> None:
        path = filedialog.asksaveasfilename(
            title="导出通告表", defaultextension=".xlsx",
            initialdir=str(self.out_dir), initialfile="拍摄通告.xlsx",
            filetypes=[("Excel", "*.xlsx"), ("HTML", "*.html")])
        if not path:
            return
        target = Path(path)
        try:
            if target.suffix.lower() == ".html":
                call_sheet.to_html(self.project, self.schedule, target)
            else:
                call_sheet.to_excel(self.project, self.schedule, target)
                call_sheet.to_html(self.project, self.schedule, target.with_suffix(".html"))
            messagebox.showinfo("导出完成", f"已保存：\n{target}")
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc))

    # ---------------------------------------------------------- 资源写入

    def ensure_resource(self, name: str, kind: str) -> str:
        name = (name or "").strip()
        for r in self.project.resources.values():
            if r.name == name and r.kind == kind:
                return r.id
        prefix = {"location": "L", "cast": "C", "prop": "P", "equipment": "E"}[kind]
        used = {r.id for r in self.project.resources.values()}
        n = 1
        while f"{prefix}{n}" in used:
            n += 1
        rid = f"{prefix}{n}"
        self.write_resource(rid, name or f"{KIND_LABEL[kind]}{n}", kind)
        return rid

    def write_resource(self, rid: str, name: str, kind: str, windows: list[dict] | None = None,
                       blackouts: list[dict] | None = None, daily_max_min: int | None = None) -> None:
        path = self.data_dir / "resources.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        key = {"location": "locations", "cast": "cast", "prop": "props", "equipment": "equipment"}[kind]
        bucket = raw.setdefault(key, [])
        existing = next((x for x in bucket if x["id"] == rid), None)
        if existing:
            existing["name"] = name
            if windows is not None:
                existing["windows"] = windows
            if blackouts is not None:
                existing["blackouts"] = blackouts
            if daily_max_min is not None:
                existing["daily_max_min"] = daily_max_min
        else:
            bucket.append({"id": rid, "name": name, "windows": windows or [], "blackouts": blackouts or [],
                           "daily_max_min": daily_max_min or 0, "note": "界面新建"})
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        db.sync_project_from_json(self.data_dir)

    # ---------------------------------------------------------- 智能体 / 设置

    def open_agenda(self) -> None:
        self.enter_workspace("agenda")

    def _ai_focus_in(self, _event=None) -> None:
        if self.ai_var.get() == self.ai_hint:
            self.ai_var.set("")
            self.ai_entry.configure(fg=INK)

    def _ai_focus_out(self, _event=None) -> None:
        if not self.ai_var.get().strip():
            self.ai_var.set(self.ai_hint)
            self.ai_entry.configure(fg=MUTED)

    def _reset_ai_hint(self) -> None:
        self.ai_var.set(self.ai_hint)
        self.ai_entry.configure(fg=MUTED)

    def _proactive_check(self) -> None:
        try:
            session = agent_loop.AgentSession(self.data_dir)
            text = session.scan_risks()
            if text and not text.startswith("巡检结果：没有"):
                if text != getattr(self, "_last_proactive_text", ""):
                    self._last_proactive_text = text
                    count = sum(1 for line in text.splitlines() if line.startswith("· "))
                    self.status.config(text=f"主动巡检：发现 {count} 项风险；对 AI 说“巡检风险”查看")
            elif getattr(self, "_last_proactive_text", ""):
                self._last_proactive_text = ""
                self.status.config(text="主动巡检：之前的风险已清除")
        except Exception:
            pass
        if not getattr(self, "_quitting", False):
            self.after(300000, self._proactive_check)

    def ask_agent_from_entry(self) -> None:
        text = self.ai_var.get().strip()
        if not text or text == self.ai_hint:
            self.ai_entry.focus_set()
            return
        self._reset_ai_hint()
        self.ask_agent(text)

    def ask_agent(self, text: str = "") -> None:
        """The single global AI entry: navigate to the embedded agent and run."""
        self.enter_workspace("agent")
        if text.strip():
            self.agent_view.entry.delete(0, "end")
            self.agent_view.entry.insert(0, text.strip())
            self.agent_view.run(text.strip())

    def open_agent(self) -> None:
        self.enter_workspace("agent")

    def open_settings(self) -> None:
        SettingsDialog(self)

    def config(self) -> dict:
        cfg = {
            "mode": "model",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "",
            "notify_position": "bottom-right",
            "notify_x": 100,
            "notify_y": 100,
            "notify_size": "large",
            "notify_sound": True,
            "tray_notify_timeout": 3,
            "weather_city": "",
            "weather_lat": "",
            "weather_lon": "",
            "weather_auto_city": "",
            "weather_auto_lat": "",
            "weather_auto_lon": "",
            "image_provider": "openai",
            "image_base_url": "",
            "image_model": "",
            "image_key": "",
            "vision_base_url": "",
            "vision_model": "",
            "vision_key": "",
            "external_permissions": {},
            "window_geometry": "",
            "settings_tab": 0,
            "resource_pane_visible": False,
        }
        if self.config_path.exists():
            try:
                cfg.update(json.loads(self.config_path.read_text(encoding="utf-8")))
            except Exception:
                pass
        return cfg

    def save_config(self, cfg: dict) -> None:
        self.config_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------------------------------------------------------- 导入

    def import_menu(self) -> None:
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="导入分镜表（Excel / Word）", command=lambda: self._import("shots"))
        menu.add_command(label="导入档期表（Excel）", command=lambda: self._import("resources"))
        menu.add_command(label="AI 解析自由格式剧本 / 分镜（Word / PDF / TXT）", command=self._import_ai)
        menu.add_separator()
        menu.add_command(label="下载分镜表模板", command=self._save_template)
        menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())

    def rename_project(self) -> None:
        name = simpledialog.askstring("改片名", "输入新的片名：", initialvalue=self.project.title, parent=self)
        if name is None:
            return
        name = name.strip()
        if not name:
            messagebox.showwarning("片名不能为空", "请输入片名。")
            return
        path = self.data_dir / "project.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["title"] = name
            path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            db.sync_project_from_json(self.data_dir)
        except Exception as exc:
            messagebox.showerror("改名失败", str(exc))
            return
        self.reload()
        self.status.config(text=f"片名已改为：{name}")

    def _save_template(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".xlsx", initialfile="分镜表-模板.xlsx",
                                            filetypes=[("Excel", "*.xlsx")])
        if not path:
            return
        Path(path).write_bytes(importer.build_template())
        messagebox.showinfo("已保存", path)

    def _import_ai(self) -> None:
        if self._agent_busy():
            messagebox.showinfo("先停止智能体", "智能体或 AI 导入还在执行，请先停止或等待结束。")
            return
        cfg = self.config()
        if cfg.get("mode") != "model" or not cfg.get("api_key"):
            messagebox.showwarning("需要配置模型", "AI 解析剧本需要模型 API Key，请先在设置中配置。")
            return
        if getattr(self, "_ai_import_running", False):
            messagebox.showinfo("AI 解析中", "上一次 AI 剧本解析还在进行，请稍候。")
            return
        path = filedialog.askopenfilename(
            title="选择自由格式剧本/分镜",
            filetypes=[("Word / PDF / 文本 / Final Draft", "*.docx *.pdf *.txt *.md *.fountain *.fdx"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            text = ai_import.read_document(path)
        except Exception as exc:
            messagebox.showerror("读取失败", str(exc))
            return
        if not text.strip():
            messagebox.showwarning("没有文字", "这个文档没有可提取的文字。")
            return
        provider = agent_loop.OpenAICompat(cfg["base_url"], cfg["api_key"], cfg["model"])
        self._ai_import_running = True
        self._ai_import_queue = queue.Queue()
        self.status.config(text="AI 正在解析剧本/分镜，请稍候…")

        def work() -> None:
            try:
                title, parsed = ai_import.extract_shots(text, provider, Path(path).stem)
                self._ai_import_queue.put(("ok", (title, parsed)))
            except Exception as exc:
                self._ai_import_queue.put(("err", str(exc)))

        threading.Thread(target=work, daemon=True).start()
        self.after(150, self._poll_ai_import)

    def _poll_ai_import(self) -> None:
        if not self.winfo_exists():
            return
        try:
            kind, payload = self._ai_import_queue.get_nowait()
        except queue.Empty:
            self.after(150, self._poll_ai_import)
            return
        self._ai_import_running = False
        self.status.config(text="准备排程")
        if kind == "err":
            messagebox.showerror("AI 解析失败", str(payload))
            return
        title, parsed = payload
        self._import_name = title
        ImportPreview(self, parsed, "shots", self._apply_import, suggested_title=title)

    def _import(self, kind: str) -> None:
        if self._agent_busy():
            messagebox.showinfo("先停止智能体", "智能体或 AI 导入还在执行，请先停止或等待结束。")
            return
        path = filedialog.askopenfilename(
            title="选择分镜表" if kind == "shots" else "选择档期表",
            filetypes=[("表格/文档", "*.xlsx *.xlsm *.docx *.txt *.csv"), ("所有文件", "*.*")])
        if not path:
            return
        self._import_name = Path(path).stem
        data = Path(path).read_bytes()
        try:
            parsed = (importer.parse_resource_upload(Path(path).name, data) if kind == "resources"
                      else importer.parse_upload(Path(path).name, data))
        except Exception as exc:
            messagebox.showerror("解析失败", str(exc))
            return
        if not parsed.rows:
            messagebox.showwarning("没解析出内容", "\n".join(parsed.warnings) or "没有可用的行")
            return
        ImportPreview(self, parsed, kind, self._apply_import)

    def _apply_import(self, parsed, kind: str, title: str = "") -> None:
        if self._agent_busy():
            messagebox.showinfo("先停止智能体", "智能体或 AI 导入还在执行，请先停止或等待结束。")
            return
        try:
            self.library.archive(self.data_dir, f"导入前备份-{datetime.now():%m%d-%H%M%S}")
        except Exception:
            pass
        try:
            if kind == "resources":
                info = importer.apply_resources(parsed, self.data_dir)
                msg = f"已更新 {info['updated']} 条档期"
            else:
                info = importer.apply_shots(
                    parsed, self.data_dir, title=title,
                    resource_windows=getattr(parsed, "resource_windows", None),
                )
                msg = f"已导入 {info['scenes']} 场 / {info['shots']} 镜"
        except Exception as exc:
            messagebox.showerror("导入失败", str(exc))
            return
        self.reload()
        if hasattr(self, "agent_view"):
            self.agent_view.reset_project_state()
        name = title if kind == "shots" and title else (self._import_name or self.project.title)
        try:
            entry = self.library.archive(self.data_dir, name)
            self._refresh_projects(Library.label(entry))
        except Exception:
            pass
        self.status.config(text=msg + "　（已存入项目库，可从顶部「项目」切回）")


# ------------------------------------------------------------------ 编辑镜头

class ShotEditor(tk.Toplevel):
    FIELDS = [
        ("scene", "场次", None),
        ("id", "镜号", None),
        ("size", "景别", ["远景", "全景", "中景", "近景", "特写"]),
        ("technique", "手法", ["固定", "手持", "滑轨", "稳定器", "摇臂", "航拍", "威亚"]),
        ("desc", "画面", None),
        ("duration_min", "时长(分)", None),
        ("location", "场地", None),
        ("cast", "演员", None),
        ("props", "道具", None),
        ("equipment", "器材", None),
        ("daylight", "光线", ["", "day", "night", "golden"]),
        ("setup", "机位组", None),
        ("priority", "优先(0/1)", None),
    ]

    def __init__(self, master: App, shot_id: str):
        super().__init__(master)
        self.app = master
        self.shot_id = shot_id
        shot = next((s for s in master.project.shots if s.id == shot_id), None)
        if shot is None:
            self.destroy()
            return
        self.ref_path = master.out_dir / "refs" / f"{shot.id}.png"
        self.title(f"编辑 {shot.id}")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        self.resizable(False, False)

        dialog_brand(self, "SHOT EDIT")
        header = tk.Frame(self, bg=CARD)
        header.pack(fill="x", padx=18, pady=(14, 4))
        tk.Label(header, text=f"{shot.id}　{shot.size} / {shot.technique}", bg=CARD, fg=INK,
                 font=(FAMILY, 13, "bold")).pack(anchor="w")
        slot = master.schedule.by_shot().get(shot.id)
        sub = f"第{shot.scene}场　" + (f"排在 {slot.date:%m-%d} {slot.start:%H:%M}" if slot else "未排")
        tk.Label(header, text=sub, bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(anchor="w")

        form = tk.Frame(self, bg=CARD)
        form.pack(fill="both", expand=True, padx=18, pady=8)
        form.columnconfigure(1, weight=1)

        self.vars: dict[str, tk.StringVar] = {}
        values = {
            "scene": shot.scene, "id": shot.id, "size": shot.size, "technique": shot.technique,
            "desc": shot.desc, "duration_min": str(shot.duration_min),
            "location": master._name(shot.location),
            "cast": "、".join(master._name(x) for x in shot.cast),
            "props": "、".join(master._name(x) for x in shot.props),
            "equipment": "、".join(master._name(x) for x in shot.equipment),
            "daylight": shot.daylight, "setup": shot.setup, "priority": str(shot.priority),
        }
        row = 0
        for key, label, choices in self.FIELDS:
            tk.Label(form, text=label, bg=CARD, fg=MUTED, font=(FAMILY, 9), anchor="w").grid(
                row=row, column=0, sticky="w", pady=3, padx=(0, 10))
            var = tk.StringVar(value=values.get(key, ""))
            self.vars[key] = var
            if choices:
                w = ttk.Combobox(form, textvariable=var, values=choices, state="readonly", width=34)
            else:
                w = tk.Entry(form, textvariable=var, relief="solid", bd=1, font=(FAMILY, 10), width=36)
            w.grid(row=row, column=1, sticky="ew", pady=3)
            row += 1

        tk.Label(form, text="演员/道具/器材写名称，用「、」分隔；改完保存会自动重排。",
                 bg=CARD, fg="#8caab7", font=(FAMILY, 8)).grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 0))
        row += 1
        self.ref_label = tk.Label(form, text="", bg=CARD, fg=MUTED, font=(FAMILY, 8),
                                  wraplength=600, justify="left")
        self.ref_label.grid(row=row, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self._refresh_ref_label()
        row += 1

        btns = tk.Frame(form, bg=CARD)
        btns.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="保存并重排", style="Accent.TButton", command=self.save).pack(side="left")
        ttk.Button(btns, text="删除", command=self.delete).pack(side="left", padx=6)
        ttk.Button(btns, text="复制", command=self.duplicate).pack(side="left")
        ttk.Button(btns, text="生成参考图", command=self.gen_image).pack(side="left", padx=6)
        ttk.Button(btns, text="打开参考图", command=self.open_ref_image).pack(side="left")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right")

        center_window(self)

    # ---- 动作 ----

    def _refresh_ref_label(self) -> None:
        if self.ref_path.exists():
            self.ref_label.config(text=f"参考图已保存：{self.ref_path}")
        else:
            self.ref_label.config(text=f"尚无参考图；生成后会保存到：{self.ref_path}")

    def open_ref_image(self) -> None:
        if not self.ref_path.exists():
            messagebox.showinfo("还没有参考图", "先点“生成参考图”，保存后这里可以打开。")
            return
        try:
            os.startfile(self.ref_path)  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showwarning("打开失败", str(exc))

    def save(self) -> None:
        app = self.app
        path = app.data_dir / "project.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        target = next((s for s in raw["shots"] if s["id"] == self.shot_id), None)
        if target is None:
            self.destroy()
            return
        try:
            new_id = self.vars["id"].get().strip() or target["id"]
            target["scene"] = self.vars["scene"].get().strip() or target["scene"]
            target["id"] = new_id
            target["size"] = self.vars["size"].get()
            target["technique"] = self.vars["technique"].get()
            target["desc"] = self.vars["desc"].get().strip()
            target["duration_min"] = max(5, int(float(self.vars["duration_min"].get() or 20)))
            target["location"] = app.ensure_resource(self.vars["location"].get(), "location")
            target["cast"] = [app.ensure_resource(x, "cast") for x in
                              self.vars["cast"].get().replace("，", "、").split("、") if x.strip()]
            target["props"] = [app.ensure_resource(x, "prop") for x in
                               self.vars["props"].get().replace("，", "、").split("、") if x.strip()]
            target["equipment"] = [app.ensure_resource(x, "equipment") for x in
                                   self.vars["equipment"].get().replace("，", "、").split("、") if x.strip()]
            target["daylight"] = self.vars["daylight"].get()
            target["setup"] = self.vars["setup"].get()
            target["priority"] = int(float(self.vars["priority"].get() or 0))
        except ValueError as exc:
            messagebox.showerror("格式不对", f"时长和优先级要填数字：{exc}")
            return
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        db.sync_project_from_json(app.data_dir)
        self.destroy()
        app.reload()
        app.status.config(text=f"已保存 {new_id} 并重新排程")
        app.select_and_see(new_id)

    def gen_image(self) -> None:
        app = self.app
        cfg = app.config()
        if not (cfg.get("image_base_url") and cfg.get("image_key") and cfg.get("image_model")):
            messagebox.showwarning("还没配置绘图接口",
                                   "「设置」里填绘图接口、模型、Key；\n"
                                   "或者用「导出 → 导出分镜提示词」拿去即梦/Midjourney 里贴。")
            return
        shot = next((s for s in app.project.shots if s.id == self.shot_id), None)
        if shot is None:
            return
        gen = imagegen.GenConfig(
            provider=cfg.get("image_provider", "openai"),
            base_url=cfg.get("image_base_url", ""),
            api_key=cfg.get("image_key", ""),
            model=cfg.get("image_model", ""),
        )
        out = app.out_dir / "refs" / f"{shot.id}.png"
        ref = imagegen.reference_path(app.out_dir / "refs", app.project, shot)
        try:
            imagegen.make_provider(gen).generate(
                imagegen.build_prompt(app.project, shot, has_reference=bool(ref)), out, reference=ref)
            app.status.config(text=f"参考图已生成：{out}")
            self._refresh_ref_label()
            messagebox.showinfo("已生成并保存", f"参考图已保存：\n{out}")
        except Exception as exc:
            messagebox.showerror("生成失败", str(exc))

    def delete(self) -> None:
        if not messagebox.askyesno("删除镜头", f"确定删除 {self.shot_id}？"):
            return
        app = self.app
        path = app.data_dir / "project.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["shots"] = [s for s in raw["shots"] if s["id"] != self.shot_id]
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        db.sync_project_from_json(app.data_dir)
        self.destroy()
        app.reload()
        app.status.config(text="已删除并重排")

    def duplicate(self) -> None:
        app = self.app
        path = app.data_dir / "project.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        target = next((s for s in raw["shots"] if s["id"] == self.shot_id), None)
        if not target:
            return
        new = dict(target)
        new["id"] = f"{target['scene']}-{len([s for s in raw['shots'] if s['scene'] == target['scene']]) + 1}"
        raw["shots"].append(new)
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        db.sync_project_from_json(app.data_dir)
        self.destroy()
        app.reload()
        app.status.config(text=f"已复制为 {new['id']}")
        app.select_and_see(new["id"])


# ------------------------------------------------------------------ 智能体窗口

class AgentFrame(tk.Frame):
    """主内容区里的智能体，不再是独立小窗。"""

    def __init__(self, master: tk.Misc, app: App):
        super().__init__(master, bg=CARD)
        self.app = app
        self.queue: queue.Queue = queue.Queue()
        self.history_path = app.data_dir / "agent_history.json"
        self.history: list[dict] = self._load_history()
        self._history_searching = False
        self._approval_queue: queue.Queue = queue.Queue()
        self._running = False
        self._cancel_event: threading.Event | None = None
        self._last_text = ""
        self._last_result = ""

        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(head, text="智能体", bg=CARD, fg=INK, font=(DISPLAY, 16, "bold")).pack(side="left")
        self.mode = tk.Label(head, text="", bg=CARD, fg=MUTED, font=(FAMILY, 9))
        self.mode.pack(side="left", padx=10)
        self.show_steps = tk.BooleanVar(value=False)
        ttk.Checkbutton(head, text="显示过程", variable=self.show_steps,
                        command=self._on_show_steps).pack(side="right", padx=(0, 10))
        ttk.Button(head, text="清空记录", command=self.clear_history).pack(side="right", padx=(0, 6))
        ttk.Button(head, text="设置模型", command=self.open_settings).pack(side="right")

        actions = tk.Frame(self, bg=CARD)
        actions.pack(fill="x", padx=14, pady=(0, 6))
        ttk.Button(actions, text="自动处理冲突", style="Accent.TButton",
                   command=lambda: self.run("把排不进的镜头处理掉：能改档期就改，改完重新验证")).pack(side="left")
        ttk.Button(actions, text="按天重排",
                   command=lambda: self.run("按场地和档期把整部片重新排一次，尽量减少转场")).pack(side="left", padx=6)
        ttk.Button(actions, text="个人事务",
                   command=lambda: self.run("下周三前把出差报销材料准备好，并在周五前提醒我把论文初稿发给导师")).pack(side="left", padx=6)
        ttk.Button(actions, text="查天气",
                   command=lambda: self.run("今天和未来几天天气怎么样？")).pack(side="left", padx=6)
        ttk.Button(actions, text="找空档",
                   command=lambda: self.run("下周哪些时间有空，至少 1 小时？")).pack(side="left", padx=6)
        ttk.Button(actions, text="方案对比",
                   command=lambda: self.run("对比 CSP 和按剧本顺序两种方案，说明差异")).pack(side="left", padx=6)
        ttk.Button(actions, text="主动巡检",
                   command=lambda: self.run("主动巡检当前项目和个人事务，列出风险和建议")).pack(side="left", padx=6)

        search_bar = tk.Frame(self, bg=CARD)
        search_bar.pack(fill="x", padx=14, pady=(0, 4))
        tk.Label(search_bar, text="搜索记录", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left")
        self.history_query = tk.StringVar()
        self.history_search = tk.Entry(search_bar, textvariable=self.history_query, relief="solid", bd=1,
                                       font=(FAMILY, 9))
        self.history_search.pack(side="left", fill="x", expand=True, padx=(6, 6), ipady=2)
        self.history_search.bind("<Return>", lambda e: self.search_history())
        ttk.Button(search_bar, text="搜索", command=self.search_history).pack(side="left")
        ttk.Button(search_bar, text="返回对话", command=self.exit_history_search).pack(side="left", padx=(6, 0))

        self.log = tk.Text(self, bg="#fbfaf4", fg=INK, wrap="word", relief="flat",
                           font=(FAMILY, 9), padx=10, pady=8, state="disabled")
        self.log.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self.log.tag_configure("user", foreground=OK, font=(FAMILY, 9, "bold"))
        self.log.tag_configure("step", foreground=MUTED, font=(FAMILY, 9))
        self.log.tag_configure("bot", foreground=INK, font=(FAMILY, 9))

        bottom = tk.Frame(self, bg=CARD)
        bottom.pack(fill="x", padx=12, pady=(0, 12))
        self.entry = tk.Entry(bottom, relief="solid", bd=1, font=(FAMILY, 10))
        self.entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.entry.bind("<Return>", lambda e: self.run(self.entry.get()))
        ttk.Button(bottom, text="发送", style="Accent.TButton",
                   command=lambda: self.run(self.entry.get())).pack(side="left", padx=(6, 0))
        ttk.Button(bottom, text="复制", command=self.copy_last).pack(side="right", padx=(4, 0))
        ttk.Button(bottom, text="重试", command=self.retry_last).pack(side="right", padx=(4, 0))
        self.stop_btn = ttk.Button(bottom, text="停止", command=self.stop_run)
        self.stop_btn.pack(side="right", padx=(4, 0))

        self._welcome = ("拍摄：28 号下雨了怎么办 / 26 号推迟两小时 / 把整部片排一下\n"
                         "个人：下周三前把出差报销材料准备好，并在周五前提醒我把论文初稿发给导师\n"
                         "日程/天气：明天天气怎么样 / 下周哪些时间有空，至少 1 小时 / 查剪辑室的安排\n"
                         "临时约束：26 号下午林没空，把受影响的镜头挪到 27 号，先预览\n"
                         "方案/通知/记忆：对比方案 / 生成拍摄通知 / 记住周日不拍夜戏")
        self._reset_log()
        self._sync_mode()
        self.after(200, self._drain)
        self.after(150, self._poll_approvals)

    def _sync_mode(self) -> None:
        cfg = self.app.config()
        if cfg.get("mode") == "model":
            self.mode.config(text=f"模型：{cfg.get('model')}" + ("" if cfg.get("api_key") else "（缺 key）"),
                             fg=OK if cfg.get("api_key") else DANGER)
        else:
            self.mode.config(text="演示模式（未接模型）", fg=MUTED)

    def open_settings(self) -> None:
        SettingsDialog(self.app)
        self._sync_mode()

    def _append(self, who: str, text: str, tag: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"{who}：{text}\n", tag)
        self.log.configure(state="disabled")
        self.log.see("end")

    def _reset_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        if self.history:
            self._render_history()
        else:
            self._append("提示", self._welcome, "step")

    def _on_show_steps(self) -> None:
        if self._history_searching:
            self.search_history()
        else:
            self._reset_log()

    def search_history(self) -> None:
        query = self.history_query.get().strip()
        if not query:
            self.exit_history_search()
            return
        needle = query.casefold()
        matches = [
            turn for turn in self.history
            if needle in f"{turn.get('user', '')}\n{turn.get('assistant', '')}".casefold()
        ]
        self._history_searching = True
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        shown = matches[-30:]
        self._append("记录", f"搜索「{query}」：找到 {len(matches)} 轮", "step")
        if not matches:
            self._append("提示", "没有找到包含这个关键词的历史对话。", "step")
            return
        for turn in shown:
            self.log.configure(state="normal")
            self.log.insert("end", f"— {turn.get('time', '')} —\n", "step")
            self.log.configure(state="disabled")
            self._append("我", str(turn.get("user") or ""), "user")
            self._append("结果", str(turn.get("assistant") or ""), "bot")
        if len(matches) > 30:
            self._append("记录", f"仅显示最近 30 条，共 {len(matches)} 条匹配。", "step")

    def exit_history_search(self) -> None:
        self.history_query.set("")
        self._history_searching = False
        self._reset_log()

    def reload_history(self) -> None:
        self.history_path = self.app.data_dir / "agent_history.json"
        self.history = self._load_history()
        self._history_searching = False
        self.history_query.set("")
        self._reset_log()

    def reset_project_state(self) -> None:
        self._last_result = ""
        self._last_text = ""
        self.reload_history()

    def _load_history(self) -> list[dict]:
        try:
            raw = json.loads(self.history_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [x for x in raw if isinstance(x, dict)][-100:]
        except Exception:
            pass
        return []

    def _save_history(self) -> None:
        try:
            self.history_path.write_text(
                json.dumps(self.history[-100:], ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass

    @staticmethod
    def _slim_events(events: list[dict]) -> list[dict]:
        slim = []
        for ev in events:
            if ev.get("type") == "thought":
                slim.append({"type": "thought", "text": str(ev.get("text") or "")[:400]})
            else:
                slim.append({
                    "type": "tool",
                    "name": str(ev.get("name") or ""),
                    "result": str(ev.get("result") or "")[:600],
                })
        return slim

    def _save_turn(self, user: str, result: dict) -> None:
        self.history.append({
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "user": user,
            "assistant": str(result.get("final") or ""),
            "events": self._slim_events(result.get("events") or []),
        })
        self.history = self.history[-100:]
        self._save_history()

    def _render_history(self) -> None:
        if not self.history:
            return
        shown = self.history[-6:]
        self._append("记录", f"已载入 {len(self.history)} 轮历史对话，下面显示最近 {len(shown)} 轮", "step")
        for turn in shown:
            stamp = turn.get("time") or ""
            self.log.configure(state="normal")
            self.log.insert("end", f"— {stamp} —\n", "step")
            self.log.configure(state="disabled")
            self._append("我", str(turn.get("user") or ""), "user")
            if self.show_steps.get():
                for ev in turn.get("events") or []:
                    if ev.get("type") == "thought":
                        self._append("· 想", str(ev.get("text") or ""), "step")
                    else:
                        first = str(ev.get("result") or "").splitlines()[0][:64]
                        self._append("· 调", f"{ev.get('name', '')} → {first}", "step")
            self._append("结果", str(turn.get("assistant") or ""), "bot")

    def clear_history(self) -> None:
        if not self.history:
            messagebox.showinfo("对话记录", "现在没有可清空的对话记录。")
            return
        if not messagebox.askyesno("清空对话记录", f"清空 {len(self.history)} 轮历史对话？\n资源、任务和排程数据不会受影响。"):
            return
        try:
            self.history_path.unlink()
        except FileNotFoundError:
            pass
        self.history = []
        self._history_searching = False
        self.history_query.set("")
        self._reset_log()
        self._append("提示", "对话记录已清空。", "step")

    def stop_run(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._append("提示", "正在停止当前任务…", "step")

    def retry_last(self) -> None:
        if self._running:
            messagebox.showinfo("正在执行", "当前任务还没结束，请先等待或停止。")
            return
        if self._last_text:
            self.run(self._last_text)

    def copy_last(self) -> None:
        if not self._last_result:
            messagebox.showinfo("没有结果", "还没有可复制的智能体结果。")
            return
        self.clipboard_clear()
        self.clipboard_append(self._last_result)

    def run(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        self.entry.delete(0, "end")
        if self._running:
            messagebox.showinfo("正在执行", "当前任务还没结束，请先等待或停止。")
            return
        cfg = self.app.config()
        if cfg.get("mode") != "model" or not cfg.get("api_key"):
            messagebox.showwarning("需要配置模型",
                                   "智能体核心流程必须使用模型。请在「设置模型」里选择 model 并填 API Key。")
            return
        provider = agent_loop.OpenAICompat(cfg["base_url"], cfg["api_key"], cfg["model"])
        if self._history_searching:
            self._history_searching = False
            self.history_query.set("")
            self._reset_log()

        self._append("我", text, "user")
        self._running = True
        self._last_text = text
        self._cancel_event = threading.Event()
        history = [
            {"user": turn.get("user", ""), "assistant": turn.get("assistant", "")}
            for turn in self.history[-8:]
        ]

        def work():
            try:
                self.queue.put(("done", text, agent_loop.run(
                    text, self.app.data_dir, provider, history=history,
                    approval=self._approve_external, cancel_event=self._cancel_event)))
            except Exception as exc:
                self.queue.put(("error", text, exc))

        threading.Thread(target=work, daemon=True).start()

    def _approve_external(self, tool: str, detail: str) -> str:
        event = threading.Event()
        box = {"result": "deny"}
        self._approval_queue.put((tool, detail, event, box))
        deadline = datetime.now() + timedelta(seconds=180)
        while not event.wait(0.2):
            if self._cancel_event is not None and self._cancel_event.is_set():
                return "deny"
            if datetime.now() > deadline:
                return "deny"
        return box["result"]

    def _poll_approvals(self) -> None:
        try:
            while True:
                tool, detail, event, box = self._approval_queue.get_nowait()
                dialog = PermissionDialog(self, tool, detail)
                self.wait_window(dialog)
                box["result"] = dialog.result
                event.set()
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(150, self._poll_approvals)

    def _drain(self) -> None:
        try:
            while True:
                kind, user_text, payload = self.queue.get_nowait()
                if kind == "error":
                    self._running = False
                    self._cancel_event = None
                    self._last_result = f"调用失败：{payload}"
                    self._append("出错", str(payload), "step")
                    self._save_turn(user_text, {"final": self._last_result, "events": []})
                    continue
                for ev in payload.get("events", []):
                    if not self.show_steps.get():
                        continue
                    if ev.get("type") == "thought":
                        self._append("· 想", ev["text"], "step")
                    else:
                        first = (ev.get("result") or "").splitlines()[0][:64]
                        self._append("· 调", f"{ev['name']} → {first}", "step")
                self._append("结果", payload.get("final", ""), "bot")
                self._running = False
                self._cancel_event = None
                self._last_result = payload.get("final", "")
                self._save_turn(user_text, payload)
                session = payload.get("session")
                if session is not None:
                    self.app.project = session.project
                    self.app.weather = session.weather
                    self.app.schedule = session.schedule
                    self.app.refresh()
                    self.app.status.config(text="智能体已更新数据")
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(250, self._drain)


# ------------------------------------------------------------------ 项目记忆

class ProjectMemoryDialog(tk.Toplevel):
    WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

    def __init__(self, master: tk.Misc, app: "App"):
        super().__init__(master)
        self.app = app
        self.title("项目长期记忆")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        dialog_brand(self, "PROJECT MEMORY")
        tk.Label(self, text=f"项目长期记忆：{app.project.title}", bg=CARD, fg=INK,
                 font=(DISPLAY, 16, "bold")).pack(anchor="w", padx=18, pady=(10, 2))
        tk.Label(self, text="硬约束会进入排程校验；软偏好只给智能体参考。",
                 bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(anchor="w", padx=18, pady=(0, 8))

        wrap = tk.Frame(self, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        wrap.pack(fill="both", expand=True, padx=18, pady=4)
        self.tree = ttk.Treeview(wrap, columns=("type", "rule", "time"), show="headings", height=9)
        for key, label, width in (("type", "类型", 80), ("rule", "规则", 400), ("time", "时间", 100)):
            self.tree.heading(key, text=label, anchor="w")
            self.tree.column(key, width=width, anchor="w", stretch=(key == "rule"))
        self.tree.pack(side="left", fill="both", expand=True)
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")

        hard = tk.Frame(self, bg=CARD)
        hard.pack(fill="x", padx=18, pady=(8, 2))
        tk.Label(hard, text="硬约束", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left")
        self.weekday = tk.StringVar(value="周日")
        ttk.Combobox(hard, textvariable=self.weekday, values=self.WEEKDAYS, state="readonly",
                     width=6).pack(side="left", padx=(6, 6))
        self.rule_mode = tk.StringVar(value="不拍夜戏")
        ttk.Combobox(hard, textvariable=self.rule_mode, values=["不拍夜戏", "全天不拍"],
                     state="readonly", width=9).pack(side="left", padx=(0, 6))
        ttk.Button(hard, text="添加硬约束", command=self.add_hard).pack(side="left")
        soft = tk.Frame(self, bg=CARD)
        soft.pack(fill="x", padx=18, pady=(4, 2))
        tk.Label(soft, text="软偏好", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left")
        self.soft_var = tk.StringVar()
        entry = tk.Entry(soft, textvariable=self.soft_var, relief="solid", bd=1, font=(FAMILY, 9))
        entry.pack(side="left", fill="x", expand=True, padx=(6, 6), ipady=2)
        entry.bind("<Return>", lambda e: self.add_soft())
        ttk.Button(soft, text="添加软偏好", command=self.add_soft).pack(side="left")
        extra = tk.Frame(self, bg=CARD)
        extra.pack(fill="x", padx=18, pady=(6, 0))
        tk.Label(extra, text="禁拍日期", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=0, column=0, sticky="w")
        self.no_shoot_date = tk.StringVar()
        tk.Entry(extra, textvariable=self.no_shoot_date, relief="solid", bd=1, width=12).grid(
            row=0, column=1, sticky="w", padx=6)
        ttk.Button(extra, text="添加禁拍日期", command=self.add_no_shoot_date).grid(row=0, column=2, sticky="w")
        tk.Label(extra, text="最晚收工", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.latest_wrap = tk.StringVar(value=getattr(app.project.prefs, "latest_wrap", ""))
        tk.Entry(extra, textvariable=self.latest_wrap, relief="solid", bd=1, width=8).grid(
            row=1, column=1, sticky="w", padx=6, pady=(4, 0))
        ttk.Button(extra, text="设置最晚收工", command=self.add_latest_wrap).grid(row=1, column=2, sticky="w", pady=(4, 0))
        tk.Label(extra, text="每天最多", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=2, column=0, sticky="w", pady=(4, 0))
        current_max = getattr(app.project.prefs, "max_work_minutes_per_day", 0)
        self.max_hours = tk.StringVar(value=(str(round(current_max / 60, 2)) if current_max else ""))
        tk.Entry(extra, textvariable=self.max_hours, relief="solid", bd=1, width=8).grid(
            row=2, column=1, sticky="w", padx=6, pady=(4, 0))
        ttk.Button(extra, text="设置每天最多小时", command=self.add_max_hours).grid(row=2, column=2, sticky="w", pady=(4, 0))
        tk.Label(extra, text="最多连续", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=3, column=0, sticky="w", pady=(4, 0))
        current_consecutive = getattr(app.project.prefs, "max_consecutive_shoot_days", 0)
        self.max_consecutive = tk.StringVar(value=(str(current_consecutive) if current_consecutive else ""))
        tk.Entry(extra, textvariable=self.max_consecutive, relief="solid", bd=1, width=8).grid(
            row=3, column=1, sticky="w", padx=6, pady=(4, 0))
        ttk.Button(extra, text="设置最多连续天数", command=self.add_max_consecutive).grid(
            row=3, column=2, sticky="w", pady=(4, 0))
        tk.Label(extra, text="日期格式 YYYY-MM-DD；最晚收工格式 HH:MM；最多小时填数字，例如 8；最多连续填天数，例如 5。留空保存不会取消已有硬约束。",
                 bg=CARD, fg="#8caab7", font=(FAMILY, 8)).grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.msg = tk.Label(self, text="", bg=CARD, fg=MUTED, font=(FAMILY, 8))
        self.msg.pack(anchor="w", padx=18, pady=(2, 0))

        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=18, pady=(8, 14))
        ttk.Button(btns, text="删除选中", command=self.remove_selected).pack(side="left")
        ttk.Button(btns, text="清空全部", command=self.clear_all).pack(side="left", padx=6)
        ttk.Button(btns, text="关闭", command=self.destroy).pack(side="right")
        scale = getattr(master, "scale", getattr(getattr(master, "app", None), "scale", 1.0))
        center_window(self, int(760 * scale), int(690 * scale))
        self.refresh()

    def refresh(self) -> None:
        self.session = agent_loop.AgentSession(self.app.data_dir)
        self.tree.delete(*self.tree.get_children())
        for i, item in enumerate(self.session.list_project_rules()):
            self.tree.insert("", "end", iid=f"rule:{i}", values=(
                "硬约束" if item.get("hard") else "软偏好",
                item.get("rule", ""),
                item.get("created", ""),
            ))

    def add_hard(self) -> None:
        rule = (f"{self.weekday.get()}不拍夜戏" if self.rule_mode.get() == "不拍夜戏"
                else f"{self.weekday.get()}全天不拍")
        result = self.session.remember_project_rule(rule)
        self.app.reload()
        self.refresh()
        self.msg.config(text=result)

    def add_soft(self) -> None:
        rule = self.soft_var.get().strip()
        if not rule:
            self.msg.config(text="请输入软偏好内容。")
            return
        result = self.session.add_soft_project_rule(rule)
        self.soft_var.set("")
        self.refresh()
        self.msg.config(text=result)

    def add_no_shoot_date(self) -> None:
        day = self.no_shoot_date.get().strip()
        try:
            date.fromisoformat(day)
        except ValueError:
            self.msg.config(text="禁拍日期格式：YYYY-MM-DD")
            return
        result = self.session.remember_project_rule(f"{day} 全天禁拍")
        self.app.reload()
        self.refresh()
        self.msg.config(text=result)

    def add_latest_wrap(self) -> None:
        value = self.latest_wrap.get().strip()
        try:
            datetime.strptime(value, "%H:%M")
        except ValueError:
            self.msg.config(text="最晚收工时间格式：HH:MM")
            return
        result = self.session.remember_project_rule(f"每天最晚{value}收工")
        self.app.reload()
        self.refresh()
        self.msg.config(text=result)

    def add_max_hours(self) -> None:
        value = self.max_hours.get().strip()
        try:
            hours = float(value)
        except ValueError:
            self.msg.config(text="每天最多小时填数字，例如 8")
            return
        if hours <= 0:
            self.msg.config(text="每天最多小时必须大于 0")
            return
        result = self.session.remember_project_rule(f"每天最多拍摄{hours:g}小时")
        self.app.reload()
        self.refresh()
        self.msg.config(text=result)

    def add_max_consecutive(self) -> None:
        value = self.max_consecutive.get().strip()
        try:
            days = int(value)
        except ValueError:
            self.msg.config(text="最多连续天数填整数，例如 5")
            return
        if days <= 0:
            self.msg.config(text="最多连续天数必须大于 0")
            return
        result = self.session.remember_project_rule(f"最多连续拍摄{days}天")
        self.app.reload()
        self.refresh()
        self.msg.config(text=result)

    def remove_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            self.msg.config(text="先选中一条项目记忆。")
            return
        rule = self.tree.item(sel[0], "values")[1]
        if not messagebox.askyesno("删除项目记忆", f"删除这条项目记忆？\n\n{rule}"):
            return
        result = self.session.remove_project_rule(rule)
        self.app.reload()
        self.refresh()
        self.msg.config(text=result)

    def clear_all(self) -> None:
        if not self.session.list_project_rules():
            self.msg.config(text="当前项目没有长期记忆。")
            return
        if not messagebox.askyesno("清空项目记忆", "清空当前项目的全部硬约束和软偏好？\n排程数据不会被删除。"):
            return
        result = self.session.clear_project_memory()
        self.app.reload()
        self.refresh()
        self.msg.config(text=result)


# ------------------------------------------------------------------ 项目库管理

class ProjectLibraryDialog(tk.Toplevel):
    def __init__(self, master: "App"):
        super().__init__(master)
        self.app = master
        self.title("项目库")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        dialog_brand(self, "PROJECT LIBRARY")
        tk.Label(self, text="项目库", bg=CARD, fg=INK, font=(DISPLAY, 17, "bold")).pack(
            anchor="w", padx=18, pady=(10, 2))
        tk.Label(self, text="当前工作副本在切换/新建前会自动保存；这里管理已存档项目。",
                 bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(anchor="w", padx=18, pady=(0, 8))
        wrap = tk.Frame(self, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        wrap.pack(fill="both", expand=True, padx=18, pady=4)
        self.tree = ttk.Treeview(wrap, columns=("name", "title", "shots", "time"),
                                 show="headings", height=10, selectmode="browse")
        for key, label, width in (("name", "存档名", 170), ("title", "片名", 170),
                                  ("shots", "镜头", 60), ("time", "时间", 120)):
            self.tree.heading(key, text=label, anchor="w")
            self.tree.column(key, width=width, anchor="w", stretch=(key in ("name", "title")))
        self.tree.pack(side="left", fill="both", expand=True)
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")
        self.msg = tk.Label(self, text="", bg=CARD, fg=MUTED, font=(FAMILY, 8))
        self.msg.pack(anchor="w", padx=18, pady=(2, 0))
        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=18, pady=(8, 14))
        ttk.Button(btns, text="打开", style="Accent.TButton", command=self.open_selected).pack(side="left")
        ttk.Button(btns, text="重命名", command=self.rename_selected).pack(side="left", padx=6)
        ttk.Button(btns, text="删除", command=self.delete_selected).pack(side="left")
        ttk.Button(btns, text="复制当前项目", command=self.duplicate_current).pack(side="left", padx=6)
        ttk.Button(btns, text="新建空项目…", command=self.new_empty).pack(side="left")
        ttk.Button(btns, text="关闭", command=self.destroy).pack(side="right")
        center_window(self, int(780 * master.scale), int(560 * master.scale))
        self.refresh()

    def refresh(self) -> None:
        self.entries = self.app.library.entries()
        self.tree.delete(*self.tree.get_children())
        for entry in self.entries:
            self.tree.insert("", "end", iid=entry["id"], values=(
                entry.get("name", ""), entry.get("title", ""),
                entry.get("shots", 0), entry.get("time", ""),
            ))

    def selected(self) -> dict | None:
        sel = self.tree.selection()
        if not sel:
            self.msg.config(text="先在列表里选中一个存档。")
            return None
        return next((e for e in self.entries if e["id"] == sel[0]), None)

    def open_selected(self) -> None:
        entry = self.selected()
        if entry is None:
            return
        if self.app.switch_to_entry(entry["id"]):
            self.destroy()

    def rename_selected(self) -> None:
        entry = self.selected()
        if entry is None:
            return
        name = simpledialog.askstring("重命名存档", "新的存档名/片名：",
                                      initialvalue=entry.get("title") or entry.get("name", ""), parent=self)
        if not name:
            return
        if self.app.library.rename_entry(entry["id"], name.strip()):
            self.app._refresh_projects()
            self.refresh()
            self.msg.config(text="已重命名。")
        else:
            self.msg.config(text="重命名失败。")

    def delete_selected(self) -> None:
        entry = self.selected()
        if entry is None:
            return
        if not messagebox.askyesno("删除存档", f"删除这个存档？\n\n{entry.get('title') or entry.get('name')}"):
            return
        self.app.library.delete_entry(entry["id"])
        self.app._refresh_projects()
        self.refresh()
        self.msg.config(text="已删除。")

    def duplicate_current(self) -> None:
        name = simpledialog.askstring("复制当前项目", "副本名称：",
                                      initialvalue=f"{self.app.project.title}-副本", parent=self)
        if not name:
            return
        try:
            self.app.library.archive(self.app.data_dir, name.strip())
            self.app._refresh_projects()
            self.refresh()
            self.msg.config(text="已复制当前项目。")
        except Exception as exc:
            self.msg.config(text=f"复制失败：{exc}")

    def new_empty(self) -> None:
        name = simpledialog.askstring("新建空项目", "新片名：", initialvalue="新项目", parent=self)
        if not name:
            return
        if not messagebox.askyesno("新建空项目",
                                   "将清空当前工作副本的分镜、资源、日程、待办和项目记忆；\n"
                                   "当前项目会先自动备份，之后可从项目库切回。继续？"):
            return
        if self.app.new_empty_project(name.strip()):
            self.destroy()


# ------------------------------------------------------------------ 参考图画廊

class ReferenceGalleryDialog(tk.Toplevel):
    def __init__(self, master: "App"):
        super().__init__(master)
        self.app = master
        self.title("参考图画廊")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        dialog_brand(self, "REFERENCE GALLERY")
        tk.Label(self, text="参考图", bg=CARD, fg=INK, font=(DISPLAY, 17, "bold")).pack(
            anchor="w", padx=18, pady=(10, 2))
        tk.Label(self, text="点缩略图打开原图；生成后的参考图按镜头保存在输出目录。",
                 bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(anchor="w", padx=18, pady=(0, 8))
        canvas = tk.Canvas(self, bg=CARD, highlightthickness=0)
        canvas.pack(fill="both", expand=True, padx=18, pady=4)
        vs = ttk.Scrollbar(self, orient="vertical", command=canvas.yview)
        vs.pack(side="right", fill="y")
        canvas.configure(yscrollcommand=vs.set)
        inner = tk.Frame(canvas, bg=CARD)
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        self._photos = []
        try:
            from PIL import Image, ImageTk
            files = sorted(p for p in (self.app.out_dir / "refs").rglob("*")
                           if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))
            if not files:
                tk.Label(inner, text="还没有参考图。", bg=CARD, fg=MUTED, font=(FAMILY, 10)).grid(
                    row=0, column=0, padx=20, pady=30)
            for i, path in enumerate(files):
                try:
                    image = Image.open(path)
                    image.thumbnail((220, 140))
                    photo = ImageTk.PhotoImage(image)
                except Exception:
                    continue
                self._photos.append(photo)
                card = tk.Frame(inner, bg=CARD)
                card.grid(row=i // 3, column=i % 3, padx=8, pady=8, sticky="n")
                label = tk.Label(card, image=photo, bg=CARD, cursor="hand2")
                label.pack()
                label.bind("<Button-1>", lambda e, p=path: os.startfile(p))
                tk.Label(card, text=path.name, bg=CARD, fg=MUTED, font=(FAMILY, 8)).pack(pady=(4, 0))
        except Exception:
            pass
        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=18, pady=(6, 14))
        ttk.Button(btns, text="打开文件夹", command=master.open_reference_folder).pack(side="left")
        ttk.Button(btns, text="关闭", command=self.destroy).pack(side="right")
        center_window(self, int(780 * master.scale), int(600 * master.scale))


# ------------------------------------------------------------------ 外部访问权限

class PermissionDialog(tk.Toplevel):
    def __init__(self, master: tk.Misc, tool: str, detail: str):
        super().__init__(master)
        self.result = "deny"
        self.title("外部访问确认")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        dialog_brand(self, "EXTERNAL ACCESS")
        tk.Label(self, text="智能体请求外部访问", bg=CARD, fg=INK, font=(DISPLAY, 16, "bold")).pack(
            anchor="w", padx=18, pady=(10, 2))
        label = agent_loop.EXTERNAL_TOOL_LABELS.get(tool, tool)
        tk.Label(self, text=f"操作：{label}", bg=CARD, fg=MUTED, font=(FAMILY, 10)).pack(anchor="w", padx=18, pady=2)
        tk.Label(self, text=detail, bg=CARD, fg=INK, font=(FAMILY, 9), justify="left", wraplength=560,
                 anchor="w").pack(fill="x", padx=18, pady=(6, 4))
        tk.Label(self, text="“始终允许”会保存到设置，可在 设置 → 外部访问权限 中修改。",
                 bg=CARD, fg="#8caab7", font=(FAMILY, 8), wraplength=560, justify="left").pack(
            anchor="w", padx=18, pady=(0, 12))
        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=18, pady=(4, 14))
        ttk.Button(btns, text="拒绝", command=self._deny).pack(side="right", padx=6)
        ttk.Button(btns, text="仅本次允许", command=self._allow_once).pack(side="right", padx=6)
        ttk.Button(btns, text="始终允许", style="Accent.TButton", command=self._allow_always).pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self._deny)
        scale = getattr(master, "scale", getattr(getattr(master, "app", None), "scale", 1.0))
        center_window(self, int(620 * scale), int(300 * scale))

    def _deny(self) -> None:
        self.result = "deny"
        self.destroy()

    def _allow_once(self) -> None:
        self.result = "allow_once"
        self.destroy()

    def _allow_always(self) -> None:
        self.result = "allow_always"
        self.destroy()


class ExternalPermissionDialog(tk.Toplevel):
    def __init__(self, master: tk.Misc, app: "App"):
        super().__init__(master)
        self.app = app
        self.title("外部访问权限")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        dialog_brand(self, "PERMISSIONS")
        cfg = app.config()
        current = cfg.get("external_permissions") or {}
        self.vars: dict[str, tk.StringVar] = {}
        tk.Label(self, text="外部访问权限", bg=CARD, fg=INK, font=(DISPLAY, 16, "bold")).pack(
            anchor="w", padx=18, pady=(10, 2))
        tk.Label(self, text="默认每次询问；允许/拒绝会直接生效。", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(
            anchor="w", padx=18, pady=(0, 8))
        form = tk.Frame(self, bg=CARD)
        form.pack(fill="both", expand=True, padx=18, pady=4)
        form.columnconfigure(1, weight=1)
        labels = {"allow": "允许", "deny": "拒绝"}
        for row, (tool, label) in enumerate(agent_loop.EXTERNAL_TOOL_LABELS.items()):
            tk.Label(form, text=label, bg=CARD, fg=MUTED).grid(row=row, column=0, sticky="w", pady=5)
            var = tk.StringVar(value=labels.get(current.get(tool, "ask"), "每次询问"))
            self.vars[tool] = var
            ttk.Combobox(form, textvariable=var, values=["每次询问", "允许", "拒绝"],
                         state="readonly").grid(row=row, column=1, sticky="ew", pady=5)
        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=18, pady=(10, 14))
        if (app.data_dir / "external_access.log").exists():
            ttk.Button(btns, text="打开访问日志",
                       command=lambda: os.startfile(app.data_dir / "external_access.log")).pack(side="left")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=6)
        ttk.Button(btns, text="保存", style="Accent.TButton", command=self.save).pack(side="right")
        scale = getattr(master, "scale", getattr(getattr(master, "app", None), "scale", 1.0))
        center_window(self, int(620 * scale), int(560 * scale))

    def save(self) -> None:
        cfg = self.app.config()
        mapping = {"每次询问": "ask", "允许": "allow", "拒绝": "deny"}
        cfg["external_permissions"] = {tool: mapping[var.get()] for tool, var in self.vars.items()}
        self.app.save_config(cfg)
        self.destroy()


# ------------------------------------------------------------------ 资源 / 设置 / 导入

class ResourceDialog(tk.Toplevel):
    def __init__(self, master: App, rid: str):
        super().__init__(master)
        self.app = master
        self.rid = rid
        self.resource = master.project.resource(rid)
        self.title(f"编辑档期 · {self.resource.name}")
        self.geometry(f"{int(520 * master.scale)}x{int(560 * master.scale)}")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        dialog_brand(self, "RESOURCE")

        tk.Label(self, text=self.resource.name, bg=CARD, fg=INK, font=(DISPLAY, 16, "bold")).pack(
            anchor="w", padx=16, pady=(10, 2))
        tk.Label(self, text="可用档期：格式 2026-11-28 08:00；留空表示全程可用", bg=CARD, fg=MUTED,
                 font=(FAMILY, 9)).pack(anchor="w", padx=16)

        self.rows_frame = tk.Frame(self, bg=CARD)
        self.rows_frame.pack(fill="both", expand=True, padx=16, pady=8)
        self.rows: list[tuple[tk.StringVar, tk.StringVar]] = []
        for w in self.resource.windows:
            self._add_row(w.start.strftime("%Y-%m-%d %H:%M"), w.end.strftime("%Y-%m-%d %H:%M"))

        tk.Label(self, text="禁排时段：这些时间即使档期可用也不排", bg=CARD, fg=MUTED,
                 font=(FAMILY, 9)).pack(anchor="w", padx=16)
        self.blocks_frame = tk.Frame(self, bg=CARD)
        self.blocks_frame.pack(fill="both", expand=True, padx=16, pady=8)
        self.blocks: list[tuple[tk.StringVar, tk.StringVar]] = []
        for w in self.resource.blackouts:
            self._add_block_row(w.start.strftime("%Y-%m-%d %H:%M"), w.end.strftime("%Y-%m-%d %H:%M"))

        cap = tk.Frame(self, bg=CARD)
        cap.pack(fill="x", padx=16, pady=(0, 6))
        tk.Label(cap, text="每日最多工作（分钟，0 不限）", bg=CARD, fg=MUTED,
                 font=(FAMILY, 9)).pack(side="left")
        self.daily_max = tk.StringVar(value=str(self.resource.daily_max_min or ""))
        tk.Entry(cap, textvariable=self.daily_max, width=8, relief="solid", bd=1).pack(side="left", padx=6)

        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=16, pady=(0, 14))
        ttk.Button(btns, text="添加可用段", command=lambda: self._add_row("", "")).pack(side="left")
        ttk.Button(btns, text="添加禁排段", command=lambda: self._add_block_row("", "")).pack(side="left", padx=6)
        ttk.Button(btns, text="保存", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=6)
        center_window(self, int(520 * master.scale), int(560 * master.scale))

    def _add_row(self, start: str, end: str) -> None:
        row = tk.Frame(self.rows_frame, bg=CARD)
        row.pack(fill="x", pady=2)
        s, e = tk.StringVar(value=start), tk.StringVar(value=end)
        tk.Entry(row, textvariable=s, width=18, relief="solid", bd=1).pack(side="left")
        tk.Label(row, text="→", bg=CARD, fg=MUTED).pack(side="left", padx=4)
        tk.Entry(row, textvariable=e, width=18, relief="solid", bd=1).pack(side="left")
        tk.Button(row, text="×", relief="flat", bg=CARD, fg=MUTED, command=row.destroy).pack(side="left", padx=6)
        self.rows.append((s, e))

    def _add_block_row(self, start: str, end: str) -> None:
        row = tk.Frame(self.blocks_frame, bg=CARD)
        row.pack(fill="x", pady=2)
        s, e = tk.StringVar(value=start), tk.StringVar(value=end)
        tk.Entry(row, textvariable=s, width=18, relief="solid", bd=1).pack(side="left")
        tk.Label(row, text="→", bg=CARD, fg=MUTED).pack(side="left", padx=4)
        tk.Entry(row, textvariable=e, width=18, relief="solid", bd=1).pack(side="left")
        tk.Button(row, text="×", relief="flat", bg=CARD, fg=MUTED, command=row.destroy).pack(side="left", padx=6)
        self.blocks.append((s, e))

    @staticmethod
    def _parse_windows(rows: list[tuple[tk.StringVar, tk.StringVar]]) -> list[dict] | None:
        windows = []
        for s, e in rows:
            if not s.get().strip() or not e.get().strip():
                continue
            try:
                windows.append({"start": parse_dt(s.get().strip()).strftime("%Y-%m-%dT%H:%M"),
                                "end": parse_dt(e.get().strip()).strftime("%Y-%m-%dT%H:%M")})
            except Exception:
                messagebox.showerror("时间格式不对", f"{s.get()} → {e.get()}\n例：2026-11-28 08:00")
                return None
        return windows

    def save(self) -> None:
        windows = self._parse_windows(self.rows)
        if windows is None:
            return
        blackouts = self._parse_windows(self.blocks)
        if blackouts is None:
            return
        try:
            daily_max = max(0, int(float(self.daily_max.get().strip() or 0)))
        except ValueError:
            messagebox.showerror("数字不对", "每日最多工作分钟要填数字，例如 480；0 表示不限")
            return
        self.app.write_resource(self.rid, self.resource.name, self.resource.kind, windows,
                                blackouts=blackouts, daily_max_min=daily_max)
        self.destroy()
        self.app.reload()
        self.app.status.config(text=f"已更新 {self.resource.name} 的档期")


class SettingsDialog(tk.Toplevel):
    def __init__(self, master: App):
        super().__init__(master)
        self.app = master
        cfg = master.config()
        self.title("设置 · 模型与提醒")
        self.geometry(f"{int(580 * master.scale)}x{int(860 * master.scale)}")
        self.configure(bg=CARD)
        self.grab_set()
        dialog_brand(self, "SETTINGS")

        tk.Label(self, text="智能体使用哪个模型", bg=CARD, fg=INK, font=(DISPLAY, 16, "bold")).pack(
            anchor="w", padx=18, pady=(10, 2))
        tk.Label(self, text="模型是核心流程：自然语言解析和智能体都走 OpenAI 兼容接口，必须配 API Key。", bg=CARD, fg=MUTED,
                 font=(FAMILY, 9)).pack(anchor="w", padx=18)

        self.mode = tk.StringVar(value=cfg.get("mode", "model"))
        self.base = tk.StringVar(value=cfg.get("base_url", ""))
        self.model = tk.StringVar(value=cfg.get("model", ""))
        self.key = tk.StringVar(value=cfg.get("api_key", ""))
        self.img_provider = tk.StringVar(value=cfg.get("image_provider", "openai"))
        self.img_base = tk.StringVar(value=cfg.get("image_base_url", ""))
        self.img_model = tk.StringVar(value=cfg.get("image_model", ""))
        self.img_key = tk.StringVar(value=cfg.get("image_key", ""))
        self.notify_label = tk.StringVar(
            value=NOTIFY_LABELS.get(cfg.get("notify_position", "bottom-right"), "右下"))
        self.notify_x = tk.StringVar(value=str(cfg.get("notify_x", 100)))
        self.notify_y = tk.StringVar(value=str(cfg.get("notify_y", 100)))
        self.notify_size = tk.StringVar(
            value=NOTIFY_SIZE_LABELS.get(cfg.get("notify_size", "large"), "大"))
        self.notify_sound = tk.BooleanVar(value=bool(cfg.get("notify_sound", True)))
        self.tray_timeout = tk.StringVar(
            value=TRAY_NOTIFY_TIMEOUT_LABELS.get(int(cfg.get("tray_notify_timeout", 3)), "3 秒"))
        self.wx_city = tk.StringVar(value=cfg.get("weather_city", ""))
        self.wx_lat = tk.StringVar(value=str(cfg.get("weather_lat", "")))
        self.wx_lon = tk.StringVar(value=str(cfg.get("weather_lon", "")))
        self.vision_base = tk.StringVar(value=cfg.get("vision_base_url", ""))
        self.vision_model = tk.StringVar(value=cfg.get("vision_model", ""))
        self.vision_key = tk.StringVar(value=cfg.get("vision_key", ""))

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=18, pady=(8, 4))
        form = tk.Frame(self.notebook, bg=CARD)
        notify_form = tk.Frame(self.notebook, bg=CARD)
        vision_form = tk.Frame(self.notebook, bg=CARD)
        for page, label in ((form, "模型与绘图"), (notify_form, "提醒与天气"), (vision_form, "视觉")):
            page.columnconfigure(1, weight=1)
            self.notebook.add(page, text=label)
        try:
            self.notebook.select(int(cfg.get("settings_tab", 0)))
        except Exception:
            pass

        for row, (label, widget) in enumerate([
            ("模式", ttk.Combobox(form, textvariable=self.mode, values=["model"], state="readonly")),
            ("接口", tk.Entry(form, textvariable=self.base, relief="solid", bd=1)),
            ("模型", tk.Entry(form, textvariable=self.model, relief="solid", bd=1)),
            ("API Key", tk.Entry(form, textvariable=self.key, show="•", relief="solid", bd=1)),
            ("绘图平台", ttk.Combobox(form, textvariable=self.img_provider,
                                      values=["openai", "ark", "dashscope"], state="readonly")),
            ("绘图接口", tk.Entry(form, textvariable=self.img_base, relief="solid", bd=1)),
            ("绘图模型", tk.Entry(form, textvariable=self.img_model, relief="solid", bd=1)),
            ("绘图 Key", tk.Entry(form, textvariable=self.img_key, show="•", relief="solid", bd=1)),
        ]):
            tk.Label(form, text=label, bg=CARD, fg=MUTED).grid(row=row, column=0, sticky="w", pady=4)
            widget.grid(row=row, column=1, sticky="ew", pady=4)
        tk.Label(form, text="Key 已保存时会显示为圆点；留空表示不修改，要替换直接覆盖。绘图接口填 OpenAI 兼容地址（如硅基流动），模型如 flux.1-schnell。",
                 bg=CARD, fg="#8caab7", font=(FAMILY, 8), wraplength=380, justify="left").grid(
            row=8, column=1, sticky="w")

        tk.Label(notify_form, text="桌面提醒位置", bg=CARD, fg=MUTED).grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(notify_form, textvariable=self.notify_label, state="readonly",
                     values=list(NOTIFY_POSITIONS)).grid(row=0, column=1, sticky="ew", pady=4)
        pos_frame = tk.Frame(notify_form, bg=CARD)
        pos_frame.grid(row=1, column=1, sticky="w")
        tk.Label(pos_frame, text="X", bg=CARD, fg=MUTED).pack(side="left")
        tk.Entry(pos_frame, textvariable=self.notify_x, relief="solid", bd=1, width=8).pack(side="left", padx=(4, 12))
        tk.Label(pos_frame, text="Y", bg=CARD, fg=MUTED).pack(side="left")
        tk.Entry(pos_frame, textvariable=self.notify_y, relief="solid", bd=1, width=8).pack(side="left", padx=4)
        tk.Label(notify_form, text="选“自定义”时使用 X/Y；也可以直接拖动提醒弹窗，会自动记住位置。",
                 bg=CARD, fg="#8caab7", font=(FAMILY, 8), wraplength=380, justify="left").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(2, 0))
        tk.Label(notify_form, text="提醒大小", bg=CARD, fg=MUTED).grid(row=3, column=0, sticky="w", pady=(10, 4))
        ttk.Combobox(notify_form, textvariable=self.notify_size, state="readonly",
                     values=list(NOTIFY_SIZES)).grid(row=3, column=1, sticky="ew", pady=(10, 4))
        ttk.Checkbutton(notify_form, text="弹出提醒时播放系统提示音", variable=self.notify_sound).grid(
            row=4, column=1, sticky="w", pady=(2, 4))
        tk.Label(notify_form, text="关闭后运行提醒", bg=CARD, fg=MUTED).grid(row=5, column=0, sticky="w", pady=(8, 4))
        ttk.Combobox(notify_form, textvariable=self.tray_timeout, state="readonly",
                     values=list(TRAY_NOTIFY_TIMEOUTS)).grid(row=5, column=1, sticky="ew", pady=(8, 4))
        tk.Label(notify_form, text="个人天气地点", bg=CARD, fg=MUTED).grid(row=6, column=0, sticky="w", pady=(10, 4))
        tk.Entry(notify_form, textvariable=self.wx_city, relief="solid", bd=1).grid(row=6, column=1, sticky="ew", pady=(10, 4))
        tk.Label(notify_form, text="天气纬度", bg=CARD, fg=MUTED).grid(row=7, column=0, sticky="w", pady=4)
        tk.Entry(notify_form, textvariable=self.wx_lat, relief="solid", bd=1).grid(row=7, column=1, sticky="ew", pady=4)
        tk.Label(notify_form, text="天气经度", bg=CARD, fg=MUTED).grid(row=8, column=0, sticky="w", pady=4)
        tk.Entry(notify_form, textvariable=self.wx_lon, relief="solid", bd=1).grid(row=8, column=1, sticky="ew", pady=4)
        locate_row = tk.Frame(notify_form, bg=CARD)
        locate_row.grid(row=9, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Button(locate_row, text="按电脑 IP 自动定位", command=self.detect_weather).pack(side="left")
        tk.Label(locate_row, text="定位可覆盖城市/坐标；手动坐标优先。", bg=CARD, fg="#8caab7",
                 font=(FAMILY, 8)).pack(side="left", padx=(8, 0))
        tk.Label(notify_form, text="天气地点留空时自动按电脑 IP 粗略定位；填写坐标后手动优先。IP 定位可能因 VPN/网络偏差。",
                 bg=CARD, fg="#8caab7", font=(FAMILY, 8), wraplength=500, justify="left").grid(
            row=10, column=0, columnspan=2, sticky="w", pady=(2, 0))

        tk.Label(vision_form, text="视觉接口", bg=CARD, fg=MUTED).grid(row=0, column=0, sticky="w", pady=(8, 4))
        tk.Entry(vision_form, textvariable=self.vision_base, relief="solid", bd=1).grid(row=0, column=1, sticky="ew", pady=(8, 4))
        tk.Label(vision_form, text="视觉模型", bg=CARD, fg=MUTED).grid(row=1, column=0, sticky="w", pady=4)
        tk.Entry(vision_form, textvariable=self.vision_model, relief="solid", bd=1).grid(row=1, column=1, sticky="ew", pady=4)
        tk.Label(vision_form, text="视觉 Key", bg=CARD, fg=MUTED).grid(row=2, column=0, sticky="w", pady=4)
        tk.Entry(vision_form, textvariable=self.vision_key, show="•", relief="solid", bd=1).grid(row=2, column=1, sticky="ew", pady=4)
        tk.Label(vision_form, text="视觉模型用于检查参考图；需要支持图像输入的 OpenAI 兼容模型，留空时回退到主模型设置。",
                 bg=CARD, fg="#8caab7", font=(FAMILY, 8), wraplength=500, justify="left").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(2, 0))
        tk.Label(vision_form, text=f"设置保存位置：{self.app.config_path}", bg=CARD, fg="#8caab7",
                 font=(FAMILY, 8), wraplength=500, justify="left").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(12, 0))

        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=18, pady=(6, 14), side="bottom")
        ttk.Button(btns, text="项目记忆…",
                   command=lambda: ProjectMemoryDialog(self, self.app)).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="外部访问权限…",
                   command=lambda: ExternalPermissionDialog(self, self.app)).pack(side="left")
        ttk.Button(btns, text="保存", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=6)
        center_window(self, int(580 * master.scale), int(860 * master.scale))

    def detect_weather(self) -> None:
        located = detect_location()
        if not located:
            messagebox.showwarning("定位失败", "没有拿到网络位置，请手动填写城市和经纬度。")
            return
        city, lat, lon = located
        self.wx_city.set(city)
        self.wx_lat.set(str(lat))
        self.wx_lon.set(str(lon))
        messagebox.showinfo("已定位", f"定位到：{city}\n纬度 {lat}\n经度 {lon}\n点“保存”后生效。")

    def save(self) -> None:
        cfg = self.app.config()
        cfg["mode"] = self.mode.get()
        cfg["base_url"] = self.base.get().strip() or cfg.get("base_url")
        cfg["model"] = self.model.get().strip() or cfg.get("model")
        if self.key.get().strip():
            cfg["api_key"] = self.key.get().strip()
        cfg["image_provider"] = self.img_provider.get().strip() or "openai"
        cfg["image_base_url"] = self.img_base.get().strip()
        cfg["image_model"] = self.img_model.get().strip()
        if self.img_key.get().strip():
            cfg["image_key"] = self.img_key.get().strip()
        cfg["vision_base_url"] = self.vision_base.get().strip()
        cfg["vision_model"] = self.vision_model.get().strip()
        if self.vision_key.get().strip():
            cfg["vision_key"] = self.vision_key.get().strip()
        cfg["notify_position"] = NOTIFY_POSITIONS.get(self.notify_label.get(), "bottom-right")
        try:
            cfg["notify_x"] = int(self.notify_x.get().strip() or 100)
            cfg["notify_y"] = int(self.notify_y.get().strip() or 100)
        except ValueError:
            messagebox.showwarning("坐标不对", "提醒位置 X/Y 要填整数")
            return
        cfg["notify_size"] = NOTIFY_SIZES.get(self.notify_size.get(), "large")
        cfg["notify_sound"] = bool(self.notify_sound.get())
        cfg["tray_notify_timeout"] = TRAY_NOTIFY_TIMEOUTS.get(self.tray_timeout.get(), 3)
        cfg["weather_city"] = self.wx_city.get().strip()
        try:
            cfg["settings_tab"] = self.notebook.index(self.notebook.select())
        except Exception:
            cfg["settings_tab"] = 0
        for key, var, label in (("weather_lat", self.wx_lat, "天气纬度"), ("weather_lon", self.wx_lon, "天气经度")):
            value = var.get().strip()
            if value:
                try:
                    float(value)
                except ValueError:
                    messagebox.showwarning("天气坐标", f"{label} 要填数字，例如 30.2741")
                    return
            cfg[key] = value
        if cfg["mode"] == "model" and not cfg.get("api_key"):
            self.app.save_config(cfg)
            self.destroy()
            messagebox.showwarning("AI Key 未配置",
                                   "提醒位置/大小等设置已保存，但自然语言解析和智能体仍需要 API Key 才能使用。")
            return
        self.app.save_config(cfg)
        self.destroy()
        self.app.refresh_weather()
        messagebox.showinfo("已保存", "设置已保存到 config.json")


class ImportPreview(tk.Toplevel):
    COLS = {
        "shots": [("shot", "镜号", 80), ("scene", "场次", 60), ("size", "景别", 70),
                  ("technique", "手法", 90), ("desc", "画面", 300), ("location", "场地", 120),
                  ("cast", "演员", 140)],
        "resources": [("name", "名称", 160), ("kind", "类型", 80), ("start", "开始", 150), ("end", "结束", 150)],
    }

    def __init__(self, master: App, parsed, kind: str, on_confirm, suggested_title: str = ""):
        super().__init__(master)
        self.parsed, self.kind, self.on_confirm = parsed, kind, on_confirm
        self.title("导入预览")
        self.geometry(f"{int(1000 * master.scale)}x{int(600 * master.scale)}")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        dialog_brand(self, "IMPORT PREVIEW")

        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x", padx=18, pady=(14, 6))
        tk.Label(head, text=parsed.summary(), bg=CARD, fg=INK, font=(FAMILY, 13, "bold")).pack(anchor="w")
        tk.Label(head, text=self._mapping_text(), bg=CARD, fg=MUTED, wraplength=940, justify="left",
                 font=(FAMILY, 9)).pack(anchor="w", pady=(4, 0))
        if parsed.warnings:
            tk.Label(head, text="；".join(parsed.warnings), bg=CARD, fg=ACCENT, wraplength=940,
                     justify="left", font=(FAMILY, 9)).pack(anchor="w", pady=(4, 0))
        self.title_var = tk.StringVar(
            value=(suggested_title or master.project.title or master._import_name or "未命名项目")
            if kind == "shots" else ""
        )
        if kind == "shots":
            title_row = tk.Frame(head, bg=CARD)
            title_row.pack(fill="x", pady=(8, 0))
            tk.Label(title_row, text="导入后片名", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left")
            tk.Entry(title_row, textvariable=self.title_var, relief="solid", bd=1,
                     font=(FAMILY, 10)).pack(side="left", fill="x", expand=True, padx=(8, 12), ipady=2)
            tk.Label(title_row, text=f"当前：{master.project.title}", bg=CARD, fg="#8caab7",
                     font=(FAMILY, 8)).pack(side="left")
            ttk.Button(title_row, text="用文件名",
                       command=lambda: self.title_var.set(master._import_name or "")).pack(side="left", padx=(8, 0))

        cols = self.COLS[kind]
        wrap = tk.Frame(self, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=18, pady=8)
        tree = ttk.Treeview(wrap, columns=[c[0] for c in cols], show="headings", height=14)
        for key, label, width in cols:
            tree.heading(key, text=label, anchor="w")
            tree.column(key, width=width, anchor="w", stretch=(key == "desc"))
        for row in parsed.rows[:30]:
            tree.insert("", "end", values=[self._cell(row.get(k)) for k, _, _ in cols])
        vs = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)

        foot = tk.Frame(self, bg=CARD)
        foot.pack(fill="x", padx=18, pady=(4, 14))
        tk.Label(foot, text=f"共 {len(parsed.rows)} 行", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left")
        ttk.Button(foot, text="确认导入", style="Accent.TButton", command=self._confirm).pack(side="right", padx=6)
        ttk.Button(foot, text="取消", command=self.destroy).pack(side="right")
        center_window(self, int(1000 * master.scale), int(600 * master.scale))

    def _mapping_text(self) -> str:
        names = {"scene": "场次", "shot": "镜号", "size": "景别", "technique": "手法", "desc": "画面",
                 "location": "场地", "cast": "演员", "props": "道具", "equipment": "器材", "light": "光线",
                 "minutes": "时长", "name": "名称", "kind": "类型", "start": "开始", "end": "结束"}
        parts = [f"{names.get(k, k)} ← {v}" for k, v in self.parsed.mapping.items()]
        return "列对应：" + "　".join(parts) if parts else "没有识别到列名"

    @staticmethod
    def _cell(value) -> str:
        if isinstance(value, list):
            return "、".join(value)
        return "" if value is None else str(value)

    def _confirm(self) -> None:
        title = ""
        if self.kind == "shots":
            title = self.title_var.get().strip()
            if not title:
                messagebox.showwarning("片名不能为空", "请输入片名再导入。")
                return
        self.on_confirm(self.parsed, self.kind, title)
        self.destroy()


# ------------------------------------------------------------------ 编导日程

class AgendaFrame(tk.Frame):
    """主内容区里的编导日程页：个人日程与当天拍摄通告合并时间线。"""

    def __init__(self, master: tk.Misc, app: App):
        super().__init__(master, bg=CARD)
        self.app = app
        self.items = agenda.load_items(app.data_dir)
        self.current: date = date.today()
        self.current = self._initial_date()
        self._search_results: list[dict] = []
        self._build()
        self.refresh()

    def _build(self) -> None:
        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(head, text="编导日程", bg=CARD, fg=INK, font=(DISPLAY, 16, "bold")).pack(side="left")
        ttk.Button(head, text="‹", width=3, command=lambda: self.step(-1)).pack(side="left", padx=(16, 2))
        self.day_label = tk.Label(head, text="", bg=CARD, fg=INK, font=(FAMILY, 11, "bold"), width=14)
        self.day_label.pack(side="left")
        ttk.Button(head, text="›", width=3, command=lambda: self.step(1)).pack(side="left", padx=(2, 6))
        ttk.Button(head, text="今天", command=self.go_today).pack(side="left", padx=3)
        ttk.Button(head, text="新建事项", style="Accent.TButton", command=self.new_item).pack(side="left", padx=(14, 3))
        ttk.Button(head, text="检索 / 空档", command=self.open_search).pack(side="left", padx=(6, 3))
        self.weather_label = tk.Label(head, text="", bg=CARD, fg=MUTED, font=(FAMILY, 9))
        self.weather_label.pack(side="left", padx=10)
        ttk.Button(head, text="刷新天气", command=lambda: self.app.refresh_weather()).pack(side="left")

        body = tk.Frame(self, bg=CARD)
        body.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.body = body

        left = tk.Frame(body, bg=CARD, width=int(190 * max(1, self.app.scale)), highlightbackground=LINE, highlightthickness=1)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        tk.Label(left, text="日期", bg=CARD, fg=MUTED, font=(FAMILY, 9, "bold")).pack(anchor="w", padx=10, pady=(8, 2))
        self.date_tree = ttk.Treeview(left, columns=("day", "shoot", "items"), show="headings", height=20)
        for key, label, width in (("day", "日期", 92), ("shoot", "拍", 32), ("items", "事", 32)):
            self.date_tree.heading(key, text=label, anchor="w")
            self.date_tree.column(key, width=int(width * max(1, self.app.scale)), anchor="w", stretch=(key == "day"))
        ds = ttk.Scrollbar(left, orient="vertical", command=self.date_tree.yview)
        self.date_tree.configure(yscrollcommand=ds.set)
        ds.pack(side="right", fill="y")
        self.date_tree.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.date_tree.bind("<<TreeviewSelect>>", self._on_date_select)

        right = tk.Frame(body, bg=CARD)
        right.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.alert = tk.Label(right, text="", bg="#e6f5ef", fg=OK, anchor="w", justify="left",
                              font=(FAMILY, 9), padx=10, pady=6, wraplength=780)
        self.alert.pack(fill="x", pady=(0, 6))

        wrap = tk.Frame(right, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        wrap.pack(fill="both", expand=True)
        cols = ("time", "kind", "title", "place", "priority", "state")
        heads = ("时间", "类型", "事项 / 镜头", "地点", "优先级", "状态")
        widths = (105, 60, 330, 150, 60, 75)
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse")
        for key, label, width in zip(cols, heads, widths):
            self.tree.heading(key, text=label, anchor="w")
            self.tree.column(key, width=int(width * max(1, self.app.scale * 0.9)), anchor="w", stretch=(key == "title"))
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.tag_configure("shoot", background="#e1effa", foreground="#1b2535")
        self.tree.tag_configure("agenda", background=CARD, foreground=INK)
        self.tree.tag_configure("task", background="#f1ede3", foreground=INK)
        self.tree.tag_configure("done", background="#eeede6", foreground=MUTED)
        self.tree.tag_configure("conflict", background=DANGER_SOFT, foreground=DANGER)
        self.tree.bind("<Double-1>", lambda e: self.edit_selected())

        actions = tk.Frame(right, bg=CARD)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="编辑", command=self.edit_selected).pack(side="left")
        ttk.Button(actions, text="标记完成 / 取消", command=self.toggle_done).pack(side="left", padx=6)
        ttk.Button(actions, text="删除", command=self.delete_selected).pack(side="left")
        self.hint = tk.Label(actions, text="双击事项可编辑；拍摄通告来自主界面排程，请到主界面改",
                             bg=CARD, fg=MUTED, font=(FAMILY, 8))
        self.hint.pack(side="right")
        self._build_search()

    # ---- 检索 / 空闲时间 ----

    def _build_search(self) -> None:
        profile = assistant.PersonalStore(self.app.data_dir).profile()
        self.search_panel = tk.Frame(self, bg=CARD)
        top = tk.Frame(self.search_panel, bg=CARD)
        top.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(top, text="检索编导日程", bg=CARD, fg=INK,
                 font=(DISPLAY, 16, "bold")).pack(side="left")
        self.search_mode = tk.StringVar(value="查事件")
        mode_box = ttk.Combobox(top, textvariable=self.search_mode,
                                values=["查事件", "找空闲"], width=8, state="readonly")
        mode_box.pack(side="left", padx=12)
        mode_box.bind("<<ComboboxSelected>>", lambda e: self._toggle_search_mode())
        ttk.Button(top, text="返回日历", command=self.close_search).pack(side="right")
        tk.Label(top, text="双击结果跳到当天", bg=CARD, fg=MUTED,
                 font=(FAMILY, 8)).pack(side="right", padx=10)

        date_row = tk.Frame(self.search_panel, bg=CARD)
        date_row.pack(fill="x", padx=14, pady=(0, 4))
        self.search_start_date = tk.StringVar(value=self.current.isoformat())
        self.search_end_date = tk.StringVar(value=(self.current + timedelta(days=6)).isoformat())
        tk.Label(date_row, text="日期", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left")
        tk.Entry(date_row, textvariable=self.search_start_date, relief="solid", bd=1,
                 font=(FAMILY, 10), width=12).pack(side="left", padx=(6, 4), ipady=2)
        tk.Label(date_row, text="至", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left")
        tk.Entry(date_row, textvariable=self.search_end_date, relief="solid", bd=1,
                 font=(FAMILY, 10), width=12).pack(side="left", padx=4, ipady=2)
        tk.Label(date_row, text="日期格式 2026-12-15", bg=CARD, fg=MUTED,
                 font=(FAMILY, 8)).pack(side="left", padx=8)

        self.event_box = tk.Frame(self.search_panel, bg=CARD)
        self.event_box.pack(fill="x", padx=14, pady=(0, 4))
        self.search_keyword = tk.StringVar(value="")
        self.search_field = tk.StringVar(value="全部")
        self.search_type = tk.StringVar(value="全部")
        self.search_time_start = tk.StringVar(value="00:00")
        self.search_time_end = tk.StringVar(value="23:59")
        tk.Label(self.event_box, text="关键词", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=0, column=0, sticky="w")
        tk.Entry(self.event_box, textvariable=self.search_keyword, relief="solid", bd=1,
                 font=(FAMILY, 10), width=24).grid(row=0, column=1, sticky="w", padx=(6, 14), ipady=2)
        tk.Label(self.event_box, text="字段", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=0, column=2, sticky="w")
        ttk.Combobox(self.event_box, textvariable=self.search_field, state="readonly",
                     values=["全部", "标题", "地点", "人员", "备注", "类型"], width=7).grid(
            row=0, column=3, sticky="w", padx=(6, 14))
        tk.Label(self.event_box, text="类型", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=0, column=4, sticky="w")
        ttk.Combobox(self.event_box, textvariable=self.search_type, state="readonly",
                     values=["全部", "拍摄", "个人日程", "个人任务"], width=10).grid(
            row=0, column=5, sticky="w", padx=(6, 14))
        tk.Label(self.event_box, text="时间", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(
            row=1, column=0, sticky="w", pady=(4, 0))
        tk.Entry(self.event_box, textvariable=self.search_time_start, relief="solid", bd=1,
                 font=(FAMILY, 10), width=7).grid(row=1, column=1, sticky="w", padx=(6, 4), pady=(4, 0))
        tk.Label(self.event_box, text="至", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(
            row=1, column=1, sticky="e", pady=(4, 0))
        tk.Entry(self.event_box, textvariable=self.search_time_end, relief="solid", bd=1,
                 font=(FAMILY, 10), width=7).grid(row=1, column=2, sticky="w", padx=4, pady=(4, 0))

        self.free_box = tk.Frame(self.search_panel, bg=CARD)
        self.search_free_start = tk.StringVar(value=profile.get("work_start", "09:00"))
        self.search_free_end = tk.StringVar(value=profile.get("work_end", "18:00"))
        self.search_min_minutes = tk.StringVar(value="60")
        self.search_avoid_lunch = tk.BooleanVar(value=True)
        self.search_avoid_rest = tk.BooleanVar(value=True)
        tk.Label(self.free_box, text="每天时段", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=0, column=0, sticky="w")
        tk.Entry(self.free_box, textvariable=self.search_free_start, relief="solid", bd=1,
                 font=(FAMILY, 10), width=8).grid(row=0, column=1, sticky="w", padx=(6, 4), ipady=2)
        tk.Label(self.free_box, text="至", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=0, column=2, sticky="w")
        tk.Entry(self.free_box, textvariable=self.search_free_end, relief="solid", bd=1,
                 font=(FAMILY, 10), width=8).grid(row=0, column=3, sticky="w", padx=4, ipady=2)
        tk.Label(self.free_box, text="最短空闲", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=0, column=4, sticky="w", padx=(14, 0))
        ttk.Combobox(self.free_box, textvariable=self.search_min_minutes, state="readonly",
                     values=["30", "60", "90", "120"], width=5).grid(row=0, column=5, sticky="w", padx=6)
        tk.Label(self.free_box, text="分钟", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=0, column=6, sticky="w")
        ttk.Checkbutton(self.free_box, text="避开午休", variable=self.search_avoid_lunch).grid(
            row=1, column=1, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Checkbutton(self.free_box, text="避开休息日", variable=self.search_avoid_rest).grid(
            row=1, column=3, columnspan=3, sticky="w", pady=(4, 0))

        run_row = tk.Frame(self.search_panel, bg=CARD)
        run_row.pack(fill="x", padx=14, pady=(4, 4))
        ttk.Button(run_row, text="检索", style="Accent.TButton", command=self.run_search).pack(side="left")
        self.search_summary = tk.Label(run_row, text="输入条件后点击“检索”。", bg=CARD, fg=MUTED,
                                       font=(FAMILY, 9))
        self.search_summary.pack(side="left", padx=10)

        wrap = tk.Frame(self.search_panel, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        wrap.pack(fill="both", expand=True, padx=14, pady=(0, 10))
        cols = ("date", "time", "type", "title", "place", "state")
        heads = ("日期", "时间", "类型", "事件 / 任务", "地点", "状态")
        widths = (100, 120, 70, 360, 160, 70)
        self.search_tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse")
        for key, label, width in zip(cols, heads, widths):
            self.search_tree.heading(key, text=label, anchor="w")
            self.search_tree.column(key, width=int(width * max(1, self.app.scale * 0.85)),
                                    anchor="w", stretch=(key == "title"))
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.search_tree.yview)
        self.search_tree.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")
        self.search_tree.pack(side="left", fill="both", expand=True)
        self.search_tree.tag_configure("shoot", background="#e1effa")
        self.search_tree.tag_configure("agenda", background=CARD)
        self.search_tree.tag_configure("task", background="#f1ede3")
        self.search_tree.tag_configure("free", background="#edf6ea")
        self.search_tree.bind("<Double-1>", lambda e: self._open_search_result())
        self.search_tree.bind("<Return>", lambda e: self._open_search_result())

    def _toggle_search_mode(self) -> None:
        if self.search_mode.get() == "找空闲":
            self.event_box.pack_forget()
            self.free_box.pack(fill="x", padx=14, pady=(0, 4), before=self.search_summary.master)
        else:
            self.free_box.pack_forget()
            self.event_box.pack(fill="x", padx=14, pady=(0, 4), before=self.search_summary.master)

    def open_search(self) -> None:
        if self.body.winfo_manager():
            self.body.pack_forget()
        if not self.search_panel.winfo_manager():
            self.search_panel.pack(fill="both", expand=True)

    def close_search(self) -> None:
        if self.search_panel.winfo_manager():
            self.search_panel.pack_forget()
        if not self.body.winfo_manager():
            self.body.pack(fill="both", expand=True)
        self.refresh()

    def _parse_search_range(self):
        try:
            start = date.fromisoformat(self.search_start_date.get().strip())
            end = date.fromisoformat(self.search_end_date.get().strip())
        except ValueError:
            messagebox.showwarning("日期格式", "日期格式请用 2026-12-15")
            return None
        if start > end:
            messagebox.showwarning("日期范围", "开始日期不能晚于结束日期")
            return None
        return start, end

    @staticmethod
    def _parse_hm(value: str, default: time) -> time:
        value = (value or "").strip()
        if not value:
            return default
        try:
            return datetime.strptime(value, "%H:%M").time()
        except ValueError:
            raise ValueError("时间格式请用 HH:MM，例如 14:30")

    def run_search(self) -> None:
        try:
            if self.search_mode.get() == "找空闲":
                self._run_search_free()
            else:
                self._run_search_events()
        except ValueError as exc:
            messagebox.showwarning("检索条件", str(exc))

    def _collect_timeline_events(self) -> list[dict]:
        events: list[dict] = []
        # Shooting call sheets.
        for day in self.app.schedule.days:
            for slot in day.slots:
                shot = slot.shot
                cast = "、".join(self.app._name(x) for x in shot.cast)
                props = "、".join(self.app._name(x) for x in shot.props)
                equip = "、".join(self.app._name(x) for x in shot.equipment)
                events.append({
                    "date": slot.start.date(), "start": slot.start, "end": slot.end,
                    "type": "拍摄", "category": f"拍摄 {shot.size}/{shot.technique}",
                    "type_text": f"拍摄 {shot.size}/{shot.technique}",
                    "title": f"{shot.id} {shot.desc}", "location": self.app._name(shot.location),
                    "people": cast, "note": f"道具 {props}；器材 {equip}",
                    "state": "通告", "iid": f"shoot:{shot.id}", "block": True,
                })
        # Personal agenda.
        for x in self.items:
            try:
                start = datetime.strptime(f"{x.date} {x.start}", "%Y-%m-%d %H:%M")
                end = datetime.strptime(f"{x.date} {x.end}", "%Y-%m-%d %H:%M")
            except ValueError:
                continue
            events.append({
                "date": start.date(), "start": start, "end": end,
                "type": "个人日程", "category": x.category,
                "type_text": f"个人日程 {x.category}",
                "title": x.title, "location": x.location, "people": "", "note": x.note,
                "state": "完成" if x.done else "待办", "iid": f"ag:{x.id}",
                "block": not x.done,
            })
        # Personal tasks: scheduled tasks get their real slot; due-only tasks are marked as deadlines.
        for t in assistant.PersonalStore(self.app.data_dir).tasks():
            if t.status == "完成":
                continue
            priority = {0: "低", 1: "中", 2: "高"}.get(t.priority, "中")
            s, e = (t.start_dt, t.end_dt) if t.scheduled else (None, None)
            if s and e:
                events.append({
                    "date": s.date(), "start": s, "end": e,
                    "type": "个人任务", "category": t.category,
                    "type_text": f"个人任务 {t.category}",
                    "title": t.title, "location": t.location, "people": t.people, "note": t.note,
                    "state": "已排" if t.status != "完成" else "完成", "iid": f"task:{t.id}",
                    "block": True,
                })
            elif t.due_date:
                try:
                    due = datetime.combine(date.fromisoformat(t.due_date),
                                           datetime.strptime(t.due_time or "18:00", "%H:%M").time())
                except ValueError:
                    continue
                events.append({
                    "date": due.date(), "start": due, "end": due + timedelta(minutes=1),
                    "type": "个人任务", "category": t.category,
                    "type_text": f"个人任务 {t.category}",
                    "title": t.title, "location": t.location, "people": t.people, "note": t.note,
                    "state": "逾期" if t.overdue else "截止", "iid": f"task:{t.id}",
                    "block": False,
                })
            else:
                continue
            events[-1]["priority"] = priority
        return events

    def _run_search_events(self) -> None:
        rng = self._parse_search_range()
        if not rng:
            return
        start_day, end_day = rng
        try:
            t_start = self._parse_hm(self.search_time_start.get(), time(0, 0))
            t_end = self._parse_hm(self.search_time_end.get(), time(23, 59))
        except ValueError as exc:
            messagebox.showwarning("检索条件", str(exc))
            return
        if t_start >= t_end:
            messagebox.showwarning("检索条件", "开始时间必须早于结束时间")
            return
        keyword = self.search_keyword.get().strip().casefold()
        field = self.search_field.get()
        type_filter = self.search_type.get()
        results = []
        for ev in self._collect_timeline_events():
            if not (start_day <= ev["date"] <= end_day):
                continue
            if type_filter != "全部" and ev["type"] != type_filter:
                continue
            if not (ev["start"] < datetime.combine(ev["date"], t_end)
                    and ev["end"] > datetime.combine(ev["date"], t_start)):
                continue
            if keyword:
                fields = {
                    "标题": ev["title"],
                    "地点": ev["location"],
                    "人员": ev["people"],
                    "备注": ev["note"],
                    "类型": ev["type_text"] + " " + ev.get("category", ""),
                }
                text = " ".join(fields.values()) if field == "全部" else fields.get(field, "")
                if keyword not in text.casefold():
                    continue
            results.append(ev)
        results.sort(key=lambda e: (e["start"], e["type"], e["title"]))
        self._fill_search_results(results, f"找到 {len(results)} 条事件")

    def _run_search_free(self) -> None:
        rng = self._parse_search_range()
        if not rng:
            return
        start_day, end_day = rng
        try:
            t_start = self._parse_hm(self.search_free_start.get(), time(9, 0))
            t_end = self._parse_hm(self.search_free_end.get(), time(18, 0))
        except ValueError as exc:
            messagebox.showwarning("检索条件", str(exc))
            return
        if t_start >= t_end:
            messagebox.showwarning("检索条件", "每天时段的开始时间必须早于结束时间")
            return
        try:
            min_minutes = int(self.search_min_minutes.get())
        except ValueError:
            min_minutes = 60
        store = assistant.PersonalStore(self.app.data_dir)
        profile = store.profile()
        tasks = store.tasks()
        busy = assistant._busy_by_day(self.app.schedule, self.items, tasks)
        results = []
        day = start_day
        while day <= end_day:
            if self.search_avoid_rest.get() and assistant._is_rest(day, profile):
                day += timedelta(days=1)
                continue
            win_start = datetime.combine(day, t_start)
            win_end = datetime.combine(day, t_end)
            intervals = []
            for b_start, b_end, _label in busy.get(day, []):
                if b_end > win_start and b_start < win_end:
                    intervals.append((max(win_start, b_start), min(win_end, b_end)))
            if self.search_avoid_lunch.get():
                lunch_start, lunch_end = assistant._lunch(day, profile)
                if lunch_end > win_start and lunch_start < win_end:
                    intervals.append((max(win_start, lunch_start), min(win_end, lunch_end)))
            merged = []
            for s, e in sorted(intervals):
                if merged and s <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], e))
                else:
                    merged.append((s, e))
            cursor = win_start
            for s, e in merged:
                if s - cursor >= timedelta(minutes=min_minutes):
                    self._append_free_result(results, day, cursor, s)
                cursor = max(cursor, e)
            if win_end - cursor >= timedelta(minutes=min_minutes):
                self._append_free_result(results, day, cursor, win_end)
            day += timedelta(days=1)
        for ev in results:
            brief = self.app.weather_brief(ev["date"])
            if brief:
                ev["title"] += f" · {brief}"
        results.sort(key=lambda e: e["start"])
        self._fill_search_results(
            results,
            f"找到 {len(results)} 个空闲时段（已排除拍摄、个人日程和已排任务）",
        )

    @staticmethod
    def _append_free_result(results: list[dict], day: date, start: datetime, end: datetime) -> None:
        minutes = int((end - start).total_seconds() // 60)
        label = f"{minutes // 60} 小时 {minutes % 60} 分钟" if minutes >= 60 else f"{minutes} 分钟"
        results.append({
            "date": day, "start": start, "end": end, "type": "空闲",
            "title": f"可安排 {label}", "location": "", "state": "空档",
            "iid": "", "block": False, "free": True,
        })

    def _fill_search_results(self, results: list[dict], summary: str) -> None:
        self._search_results = results
        self.search_tree.delete(*self.search_tree.get_children())
        for idx, ev in enumerate(results[:500]):
            time_text = f"{ev['start']:%H:%M}–{ev['end']:%H:%M}"
            if ev.get("type") == "个人任务" and ev.get("state") in ("截止", "逾期"):
                time_text = f"{ev['start']:%H:%M} 截止"
            tag = {"拍摄": "shoot", "个人日程": "agenda", "个人任务": "task", "空闲": "free"}.get(
                ev.get("type", ""), "task")
            self.search_tree.insert("", "end", iid=f"res:{idx}", tags=(tag,), values=(
                ev["date"].strftime("%Y-%m-%d"), time_text, ev["type"],
                ev["title"], ev["location"], ev["state"],
            ))
        if len(results) > 500:
            summary += "；仅显示前 500 条"
        self.search_summary.config(text=summary if results else "没有找到匹配结果。")

    def _open_search_result(self) -> None:
        sel = self.search_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":", 1)[1])
        if idx >= len(self._search_results):
            return
        ev = self._search_results[idx]
        self.close_search()
        self.current = ev["date"]
        self.refresh()
        iid = ev.get("iid")
        if iid and self.tree.exists(iid):
            self.tree.selection_set(iid)
            self.tree.see(iid)

    # ---- 数据 ----

    def _has_data(self, day: date) -> bool:
        day_s = day.isoformat()
        if any(x.date == day_s for x in self.items):
            return True
        return any(d.date == day and d.slots for d in self.app.schedule.days)

    def _initial_date(self) -> date:
        today = date.today()
        if self._has_data(today):
            return today
        dates = {d.date for d in self.app.schedule.days if d.slots}
        for x in self.items:
            try:
                dates.add(date.fromisoformat(x.date))
            except ValueError:
                pass
        future = sorted(d for d in dates if d >= today)
        if future:
            return future[0]
        if dates:
            return max(dates)
        return today

    def _dates(self) -> list[date]:
        today = date.today()
        ds = {today + timedelta(days=i) for i in range(-7, 15)}
        ds.add(self.current)
        for d in self.app.schedule.days:
            if d.slots:
                ds.add(d.date)
        for x in self.items:
            try:
                ds.add(date.fromisoformat(x.date))
            except ValueError:
                pass
        for t in assistant.PersonalStore(self.app.data_dir).tasks():
            if t.scheduled:
                s = t.start_dt
                if s:
                    ds.add(s.date())
            if t.due_date:
                try:
                    ds.add(date.fromisoformat(t.due_date))
                except ValueError:
                    pass
        return sorted(ds)

    def reset_project_state(self) -> None:
        self._search_results = []
        if hasattr(self, "search_panel") and self.search_panel.winfo_manager():
            self.close_search()
        self.refresh()

    def refresh(self) -> None:
        self.items = agenda.load_items(self.app.data_dir)
        self.update_weather()
        self._fill_dates()
        self._fill_day()

    def update_weather(self) -> None:
        try:
            self.weather_label.config(text=self.app.weather_text(self.current))
        except Exception:
            pass

    def _fill_dates(self) -> None:
        self.date_tree.delete(*self.date_tree.get_children())
        shoot_counts = {d.date: len(d.slots) for d in self.app.schedule.days if d.slots}
        item_counts: dict[date, int] = {}
        for x in self.items:
            try:
                d = date.fromisoformat(x.date)
            except ValueError:
                continue
            item_counts[d] = item_counts.get(d, 0) + 1
        for t in assistant.PersonalStore(self.app.data_dir).tasks():
            if t.status == "完成":
                continue
            task_day = None
            if t.scheduled and t.start_dt:
                task_day = t.start_dt.date()
            elif t.due_date:
                try:
                    task_day = date.fromisoformat(t.due_date)
                except ValueError:
                    task_day = None
            if task_day:
                item_counts[task_day] = item_counts.get(task_day, 0) + 1
        for d in self._dates():
            iid = f"date:{d.isoformat()}"
            label = f"{d:%m-%d} {WEEKDAY[d.weekday()]}"
            self.date_tree.insert("", "end", iid=iid, values=(label, shoot_counts.get(d, ""), item_counts.get(d, "")))
        iid = f"date:{self.current.isoformat()}"
        if self.date_tree.exists(iid):
            self.date_tree.selection_set(iid)
            self.date_tree.see(iid)

    def _fill_day(self) -> None:
        self.tree.delete(*self.tree.get_children())
        day = self.current.isoformat()
        self.day_label.config(text=f"{day} {WEEKDAY[self.current.weekday()]}")
        rows: list[tuple[str, tuple, tuple, str]] = []
        shoot_day = next((d for d in self.app.schedule.days if d.date == self.current and d.slots), None)
        if shoot_day:
            for slot in shoot_day.slots:
                rows.append((slot.start.strftime("%H:%M"), (
                    f"{slot.start:%H:%M}–{slot.end:%H:%M}", "拍摄",
                    f"{slot.shot.id}  {slot.shot.size}/{slot.shot.technique}  {slot.shot.desc}",
                    self.app._name(slot.shot.location), "—", "通告",
                ), ("shoot",), f"shoot:{slot.shot.id}"))
        for x in agenda.items_on(self.items, day):
            rows.append((x.start, (
                f"{x.start}–{x.end}", x.category, x.title, x.location,
                agenda.PRIORITIES.get(x.priority, "中"), "完成" if x.done else "待办",
            ), ("agenda",), f"ag:{x.id}"))
        # 个人任务也进入这条时间线：已排期任务占真实时段；未排期任务在截止时间显示为“截止”。
        for t in assistant.PersonalStore(self.app.data_dir).tasks():
            if t.status == "完成":
                continue
            priority = {0: "低", 1: "中", 2: "高"}.get(t.priority, "中")
            s = t.start_dt if t.scheduled else None
            e = t.end_dt if t.scheduled else None
            if s and e and s.date() == self.current:
                rows.append((s.strftime("%H:%M"), (
                    f"{s:%H:%M}–{e:%H:%M}", "任务", t.title, t.location,
                    priority, "已排",
                ), ("task",), f"task:{t.id}"))
            elif t.due_date == day:
                due_time = t.due_time or "18:00"
                rows.append((due_time, (
                    f"{due_time} 截止", "任务", t.title, t.location,
                    priority, "逾期" if t.overdue else "待排",
                ), ("task",), f"task:{t.id}"))

        messages, conflicted = agenda.find_conflicts(self.items, day, self.app.schedule, self.app.project.prefs)
        rows.sort(key=lambda r: r[0])
        for start, values, tags, iid in rows:
            self.tree.insert("", "end", iid=iid, values=values, tags=tags)

        # 冲突重新着色（用 agenda id 定位）
        for x in agenda.items_on(self.items, day):
            iid = f"ag:{x.id}"
            if not self.tree.exists(iid):
                continue
            if x.id in conflicted:
                self.tree.item(iid, tags=("conflict",))
            elif x.done:
                self.tree.item(iid, tags=("done",))

        if messages:
            self.alert.config(text="注意：" + "；".join(messages), bg=DANGER_SOFT, fg=DANGER)
        else:
            n = len(rows)
            self.alert.config(text=f"当天 {n} 项安排，没有时间冲突", bg="#e6f5ef", fg=OK)

    def _agenda_id(self, values: tuple, day: str) -> str:
        for x in agenda.items_on(self.items, day):
            if x.title == values[2] and x.start == values[0].split("–")[0]:
                return x.id
        return ""

    def _selected_item(self) -> AgendaItem | None:
        sel = self.tree.selection()
        if not sel or not sel[0].startswith("ag:"):
            return None
        item_id = sel[0].split(":", 1)[1]
        return next((x for x in self.items if x.id == item_id), None)

    # ---- 动作 ----

    def _on_date_select(self, _event=None) -> None:
        sel = self.date_tree.selection()
        if not sel:
            return
        try:
            self.current = date.fromisoformat(sel[0].split(":", 1)[1])
        except ValueError:
            return
        self._fill_day()

    def step(self, delta: int) -> None:
        self.current = self.current + timedelta(days=delta)
        self.refresh()

    def go_today(self) -> None:
        self.current = date.today()
        self.refresh()

    def new_item(self) -> None:
        AgendaItemDialog(self, None, self.current)

    def edit_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        if sel[0].startswith("task:"):
            task_id = sel[0].split(":", 1)[1]
            self.app.enter_workspace("workbench")
            wb = self.app.workbench_view
            wb.selected_task_id = task_id
            wb.refresh()
            if wb.task_tree.exists(f"task:{task_id}"):
                wb.task_tree.selection_set(f"task:{task_id}")
                wb.task_tree.see(f"task:{task_id}")
            return
        if sel[0].startswith("ag:"):
            AgendaItemDialog(self, sel[0].split(":", 1)[1], self.current)
        else:
            messagebox.showinfo("拍摄通告", "这一行来自拍摄排程，请在主界面双击镜头修改或重新排程。")

    def toggle_done(self) -> None:
        item = self._selected_item()
        if not item:
            messagebox.showinfo("提示", "请先选中一条个人事项（拍摄通告不能标记完成）")
            return
        items = agenda.load_items(self.app.data_dir)
        for x in items:
            if x.id == item.id:
                x.done = not x.done
        agenda.save_items(self.app.data_dir, items)
        self.refresh()

    def delete_selected(self) -> None:
        item = self._selected_item()
        if not item:
            messagebox.showinfo("提示", "请先选中一条个人事项")
            return
        if not messagebox.askyesno("删除事项", f"删除「{item.title}」？"):
            return
        items = [x for x in agenda.load_items(self.app.data_dir) if x.id != item.id]
        agenda.save_items(self.app.data_dir, items)
        self.refresh()


class AgendaItemDialog(tk.Toplevel):
    def __init__(self, master: AgendaFrame, item_id: str | None, day: date):
        super().__init__(master)
        self.master_win = master
        self.app = master.app
        self.item_id = item_id
        items = agenda.load_items(self.app.data_dir)
        self.existing = next((x for x in items if x.id == item_id), None) if item_id else None
        self.title("编辑日程" if self.existing else "新建日程")
        self.geometry(f"{int(480 * self.app.scale)}x{int(480 * self.app.scale)}")
        self.configure(bg=CARD)
        self.transient(master.winfo_toplevel())
        self.grab_set()
        dialog_brand(self, "AGENDA")

        src = self.existing or agenda.AgendaItem(
            id=agenda.new_id(), title="", date=day.isoformat(), start="09:00", end="10:00")
        self.vars: dict[str, tk.StringVar] = {}
        self.done_var = tk.BooleanVar(value=src.done)
        form = tk.Frame(self, bg=CARD)
        form.pack(fill="both", expand=True, padx=18, pady=14)
        form.columnconfigure(1, weight=1)
        row = 0
        fields = [
            ("title", "标题", src.title, None),
            ("date", "日期", src.date, None),
            ("start", "开始", src.start, None),
            ("end", "结束", src.end, None),
            ("category", "类型", src.category, agenda.CATEGORIES),
            ("priority", "优先级", agenda.PRIORITIES.get(src.priority, "中"), ["低", "中", "高"]),
            ("location", "地点", src.location, None),
            ("note", "备注", src.note, None),
        ]
        for key, label, value, choices in fields:
            tk.Label(form, text=label, bg=CARD, fg=MUTED, font=(FAMILY, 9), anchor="w").grid(
                row=row, column=0, sticky="w", pady=4, padx=(0, 10))
            var = tk.StringVar(value=value)
            self.vars[key] = var
            if choices:
                w = ttk.Combobox(form, textvariable=var, values=choices, state="readonly", width=30)
            else:
                w = tk.Entry(form, textvariable=var, relief="solid", bd=1, font=(FAMILY, 10), width=32)
            w.grid(row=row, column=1, sticky="ew", pady=4)
            row += 1
        ttk.Checkbutton(form, text="已完成", variable=self.done_var).grid(row=row, column=1, sticky="w", pady=(4, 0))
        tk.Label(form, text="日期格式 2026-12-15；时间格式 09:00", bg=CARD, fg="#8caab7",
                 font=(FAMILY, 8)).grid(row=row + 1, column=0, columnspan=2, sticky="w", pady=(8, 0))

        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=18, pady=(0, 14), side="bottom")
        ttk.Button(btns, text="保存", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=6)
        center_window(self, int(480 * self.app.scale), int(480 * self.app.scale))

    def save(self) -> None:
        title = self.vars["title"].get().strip()
        if not title:
            messagebox.showwarning("缺标题", "请填事项标题")
            return
        try:
            day = date.fromisoformat(self.vars["date"].get().strip())
        except ValueError:
            messagebox.showerror("日期格式不对", "例：2026-12-15")
            return
        start, end = self.vars["start"].get().strip(), self.vars["end"].get().strip()
        if not agenda.valid_times(start, end):
            messagebox.showerror("时间不对", "格式 09:00，且结束要晚于开始")
            return
        priority = {"低": 0, "中": 1, "高": 2}.get(self.vars["priority"].get(), 1)
        items = agenda.load_items(self.app.data_dir)
        existing = next((x for x in items if x.id == self.item_id), None) if self.item_id else None
        if existing is None:
            existing = agenda.AgendaItem(id=agenda.new_id(), title=title, date=day.isoformat(),
                                         start=start, end=end, category=self.vars["category"].get(),
                                         priority=priority, location=self.vars["location"].get().strip(),
                                         note=self.vars["note"].get().strip(), done=self.done_var.get())
            items.append(existing)
        else:
            existing.title = title
            existing.date = day.isoformat()
            existing.start, existing.end = start, end
            existing.category = self.vars["category"].get()
            existing.priority = priority
            existing.location = self.vars["location"].get().strip()
            existing.note = self.vars["note"].get().strip()
            existing.done = self.done_var.get()
        agenda.save_items(self.app.data_dir, items)
        self.master_win.current = day
        self.destroy()
        self.master_win.refresh()
        self.app.status.config(text=f"已保存日程：{title}", )


# ------------------------------------------------------------------ 入口

def main(argv: list[str] | None = None) -> int:
    import argparse
    import shutil
    import sys
    import tempfile

    parser = argparse.ArgumentParser(description="ShotCall 桌面版")
    parser.add_argument("--data", default="")
    parser.add_argument("--screenshot", default="", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if getattr(sys, "frozen", False):
        app_dir = Path(sys.executable).resolve().parent
        bundle = Path(getattr(sys, "_MEIPASS", app_dir))
        data_dir = app_dir / "data"
        if not data_dir.exists() and (bundle / "data").exists():
            shutil.copytree(bundle / "data", data_dir)
    else:
        data_dir = Path(__file__).resolve().parent.parent / "data"
    if args.data:
        data_dir = Path(args.data)

    app = App(data_dir)
    if getattr(sys, "frozen", False):
        try:
            app_dir_path = Path(sys.executable).resolve().parent
            temp_root = Path(tempfile.gettempdir()).resolve()
            app_dir_path.relative_to(temp_root)
            app.after(400, lambda: messagebox.showwarning(
                "请先解压再运行",
                "检测到当前程序正在压缩包的临时目录里运行。\n"
                "这样输入的 Key 和生成的参考图会在关闭后丢失。\n"
                "请先把 ShotCall 压缩包解压到固定文件夹，再运行文件夹里的 ShotCall.exe。",
            ))
        except ValueError:
            pass
    if args.screenshot:
        app.after(1200, lambda: _grab(app, args.screenshot))
    app.mainloop()
    return 0


def _grab(app: App, path: str) -> None:
    """只截本窗口（PrintWindow），不会录到屏幕上的其他内容。"""
    try:
        from ctypes import wintypes

        from PIL import Image

        app.update_idletasks()
        app.update()
        hwnd = ctypes.windll.user32.GetParent(app.winfo_id()) or app.winfo_id()
        rect = wintypes.RECT()
        ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect))
        w, h = rect.right, rect.bottom
        hdc = ctypes.windll.user32.GetDC(hwnd)
        mem = ctypes.windll.gdi32.CreateCompatibleDC(hdc)
        bmp = ctypes.windll.gdi32.CreateCompatibleBitmap(hdc, w, h)
        ctypes.windll.gdi32.SelectObject(mem, bmp)
        ctypes.windll.user32.PrintWindow(hwnd, mem, 2)
        buf = ctypes.create_string_buffer(w * h * 4)
        ctypes.windll.gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(_bmi(w, h)), 0)
        Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1).save(path)
    finally:
        app.destroy()

def _bmi(w: int, h: int):
    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                    ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                    ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                    ("biClrImportant", ctypes.c_uint32)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0
    return bmi


if __name__ == "__main__":
    raise SystemExit(main())
