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
import queue
import threading
import tkinter as tk
import tkinter.font as tkfont
from datetime import timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import agent_loop, call_sheet, crew, imagegen, importer
from .library import Library
from .models import parse_dt
from .scheduler import schedule
from .store import load_project
from .weather import load_weather

BG = "#f6f4ef"
CARD = "#ffffff"
INK = "#1c1a17"
MUTED = "#7c7469"
LINE = "#e5dfd3"
ACCENT = "#a8480b"
ACCENT_SOFT = "#fbeee1"
DANGER = "#b3261e"
DANGER_SOFT = "#fdecea"
OK = "#2f6b4f"

WEEKDAY = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
KIND_LABEL = {"location": "场地", "cast": "演员", "prop": "道具", "equipment": "器材"}
FAMILY = "Microsoft YaHei UI"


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
        self.out_dir = self.data_dir.parent / "out"
        self.config_path = config_path or (self.data_dir.parent / "config.json")
        self.project = load_project(self.data_dir)
        self.weather = self._load_weather()
        self.schedule = schedule(self.project, weather=self.weather)
        self.current_shot: str | None = None
        self.strategy = tk.StringVar(value="csp")
        self.project_var = tk.StringVar(value="当前工作副本")
        self._lib_entries: list[dict] = []
        self._import_name = ""
        self.library = Library(self.data_dir.parent)
        self.filter_text = tk.StringVar(value="")
        self.only_open = tk.BooleanVar(value=False)
        self._in_select = False

        self.title("ShotCall · 拍摄排程")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(int(1400 * max(1, self.scale)), int(sw * 0.94))
        h = min(int(860 * max(1, self.scale)), int(sh * 0.90))
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 3}")
        self.minsize(int(1000 * max(1, self.scale)), int(620 * max(1, self.scale)))
        self.configure(bg=BG)

        self._build_style()
        self._build_ui()
        self.refresh()
        self._refresh_projects()
        self.status.config(text=f"就绪 · {len(self.project.shots)} 镜 / {len(self.project.scenes)} 场")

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
                        background="#efe9de", foreground=INK)
        style.map("TButton", background=[("active", "#e6dfd0")])
        style.configure("Accent.TButton", background=INK, foreground="#ffffff")
        style.map("Accent.TButton", background=[("active", "#33302c")])
        style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=INK,
                        rowheight=int(27 * max(1, self.scale * 0.8)), borderwidth=0, font=(FAMILY, 9))
        style.configure("Treeview.Heading", background="#efe9dd", foreground=MUTED,
                        font=(FAMILY, 9, "bold"), relief="flat", padding=(8, 6))
        style.map("Treeview", background=[("selected", ACCENT_SOFT)], foreground=[("selected", INK)])

    # ---------------------------------------------------------- 布局

    def _build_ui(self) -> None:
        toolbar = tk.Frame(self, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        toolbar.pack(fill="x")

        left = tk.Frame(toolbar, bg=CARD)
        left.pack(side="left", padx=18, pady=10)
        tk.Label(left, text="ShotCall", bg=CARD, fg=INK, font=(FAMILY, 15, "bold")).pack(side="left")
        self.project_label = tk.Label(left, text="", bg=CARD, fg=MUTED, font=(FAMILY, 9))
        self.project_label.pack(side="left", padx=12)

        right = tk.Frame(toolbar, bg=CARD)
        right.pack(side="right", padx=14, pady=8)
        tk.Label(right, text="项目", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left", padx=(0, 4))
        self.project_combo = ttk.Combobox(right, textvariable=self.project_var, state="readonly", width=26)
        self.project_combo.pack(side="left", padx=(0, 6))
        self.project_combo.bind("<<ComboboxSelected>>", self._switch_project)
        ttk.Button(right, text="导入", command=self.import_menu).pack(side="left", padx=3)
        ttk.Button(right, text="存档", command=self.archive_current).pack(side="left", padx=3)
        ttk.Combobox(right, textvariable=self.strategy, values=["csp", "script"], width=6,
                     state="readonly").pack(side="left", padx=(10, 3))
        ttk.Button(right, text="重新排程", command=self.replan).pack(side="left", padx=3)
        ttk.Button(right, text="智能体", style="Accent.TButton", command=self.open_agent).pack(side="left", padx=3)
        ttk.Button(right, text="设置", command=self.open_settings).pack(side="left", padx=3)
        ttk.Button(right, text="导出", command=self.export_menu).pack(side="left", padx=(3, 0))

        self.alert = tk.Label(self, text="", bg=DANGER_SOFT, fg=DANGER, anchor="w",
                              font=(FAMILY, 9), padx=12, pady=6)

        self.status = tk.Label(self, text="", bg=CARD, fg=MUTED, anchor="w", font=(FAMILY, 9),
                               padx=12, pady=5, highlightbackground=LINE, highlightthickness=1)
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        self.status.pack(fill="x", side="bottom")
        self.paned = paned
        self.after(150, lambda: paned.sashpos(0, int(270 * max(1, self.scale))))

        left_card = tk.Frame(paned, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        tk.Label(left_card, text="资源档期", bg=CARD, fg=MUTED, font=(FAMILY, 9, "bold")).pack(
            anchor="w", padx=12, pady=(10, 0))
        tk.Label(left_card, text="双击可改可用时间", bg=CARD, fg="#a49b8d", font=(FAMILY, 8)).pack(
            anchor="w", padx=12, pady=(0, 4))
        self.res_tree = ttk.Treeview(left_card, columns=("when",), show="tree headings")
        self.res_tree.heading("#0", text="名称", anchor="w")
        self.res_tree.heading("when", text="可用时间", anchor="w")
        self.res_tree.column("#0", width=int(105 * self.scale), stretch=False)
        self.res_tree.column("when", width=int(150 * self.scale), stretch=True)
        rv = ttk.Scrollbar(left_card, orient="vertical", command=self.res_tree.yview)
        self.res_tree.configure(yscrollcommand=rv.set)
        rv.pack(side="right", fill="y")
        self.res_tree.pack(fill="both", expand=True, padx=6, pady=(2, 8))
        self.res_tree.tag_configure("kind", foreground=MUTED, font=(FAMILY, 9, "bold"))
        self.res_tree.bind("<Double-1>", self._on_resource_double)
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
        tk.Label(bar, text="双击一行即可编辑", bg=BG, fg="#a49b8d", font=(FAMILY, 9)).pack(side="left", padx=16)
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
        self.tree.tag_configure("day", background="#f1ebdf", foreground=INK, font=(FAMILY, 9, "bold"))
        self.tree.tag_configure("shot", background=CARD)
        self.tree.tag_configure("odd", background="#fbf8f2")
        self.tree.tag_configure("conflict", foreground=DANGER)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double)
        self.tree.bind("<Return>", lambda e: self.edit_current())
        paned.add(center, weight=9)

    # ---------------------------------------------------------- 数据

    def _load_weather(self):
        p = self.project
        return load_weather(p.lat, p.lon, p.start_date, p.start_date + timedelta(days=9),
                            self.data_dir / "weather_cache.json", offline=True)

    def reload(self) -> None:
        self.project = load_project(self.data_dir)
        self.weather = self._load_weather()
        self.schedule = schedule(self.project, strategy=self.strategy.get(), weather=self.weather)
        self.refresh()

    def refresh(self) -> None:
        self.project_label.config(text=f"{self.project.title}　{len(self.project.scenes)} 场 / {len(self.project.shots)} 镜")
        self._fill_resources()
        self._fill_table()

    def _fill_resources(self) -> None:
        self.res_tree.delete(*self.res_tree.get_children())
        groups: dict[str, list] = {}
        for r in self.project.resources.values():
            groups.setdefault(r.kind, []).append(r)
        for kind in ("location", "cast", "prop", "equipment"):
            items = sorted(groups.get(kind, []), key=lambda x: x.id)
            if not items:
                continue
            root = self.res_tree.insert("", "end", text=KIND_LABEL[kind], open=True, tags=("kind",))
            for r in items:
                if r.windows:
                    first = r.windows[0]
                    spans = f"{first.start:%m-%d %H:%M}–{first.end:%H:%M}"
                    if len(r.windows) > 1:
                        spans += f" +{len(r.windows) - 1}"
                else:
                    spans = "全程"
                self.res_tree.insert(root, "end", text=r.name, values=(spans,), iid=f"res:{r.id}")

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
        self._update_alert()
        self.stats_label.config(text=f"{self.schedule.objective.get('天数', 0)} 天 · {len(self.schedule.flat())} 镜")

    def _fill_open(self) -> None:
        rows = list(self.schedule.unscheduled)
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
        self.stats_label.config(text=f"{len(rows)} 镜未排")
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

    def _switch_project(self, _event=None) -> None:
        idx = self.project_combo.current()
        if idx <= 0:
            return
        entry = self._lib_entries[idx - 1]
        try:
            self.library.archive(self.data_dir, "切换前自动备份", autosave=True)
            if not self.library.restore(entry["id"], self.data_dir):
                messagebox.showerror("切换失败", "这个存档的文件夹不见了")
                return
            self.reload()
            self.project_var.set(Library.label(entry))
            self.status.config(text=f"已切换到：{entry.get('title') or entry.get('name')}（{entry.get('shots', 0)} 镜）")
        except Exception as exc:
            messagebox.showerror("切换失败", str(exc))

    def archive_current(self) -> None:
        name = simpledialog.askstring("存档当前项目", "起个名字（比如：归途-第二版）",
                                      initialvalue=self.project.title, parent=self)
        if not name:
            return
        entry = self.library.archive(self.data_dir, name.strip())
        self._refresh_projects(Library.label(entry))
        self.status.config(text=f"已存档：{name}")

    def _on_resource_double(self, event) -> None:
        iid = self.res_tree.identify_row(event.y)
        if not iid or not iid.startswith("res:"):
            return
        ResourceDialog(self, iid.split(":", 1)[1])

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
        menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())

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

    def write_resource(self, rid: str, name: str, kind: str, windows: list[dict] | None = None) -> None:
        path = self.data_dir / "resources.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        key = {"location": "locations", "cast": "cast", "prop": "props", "equipment": "equipment"}[kind]
        bucket = raw.setdefault(key, [])
        existing = next((x for x in bucket if x["id"] == rid), None)
        if existing:
            existing["name"] = name
            if windows is not None:
                existing["windows"] = windows
        else:
            bucket.append({"id": rid, "name": name, "windows": windows or [], "note": "界面新建"})
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------------------------------------------------------- 智能体 / 设置

    def open_agent(self) -> None:
        AgentWindow(self)

    def open_settings(self) -> None:
        SettingsDialog(self)

    def config(self) -> dict:
        cfg = {
            "mode": "demo",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "",
            "image_provider": "openai",
            "image_base_url": "",
            "image_model": "",
            "image_key": "",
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
        menu.add_separator()
        menu.add_command(label="下载分镜表模板", command=self._save_template)
        menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())

    def _save_template(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".xlsx", initialfile="分镜表-模板.xlsx",
                                            filetypes=[("Excel", "*.xlsx")])
        if not path:
            return
        Path(path).write_bytes(importer.build_template())
        messagebox.showinfo("已保存", path)

    def _import(self, kind: str) -> None:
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

    def _apply_import(self, parsed, kind: str) -> None:
        try:
            if kind == "resources":
                info = importer.apply_resources(parsed, self.data_dir)
                msg = f"已更新 {info['updated']} 条档期"
            else:
                info = importer.apply_shots(parsed, self.data_dir)
                msg = f"已导入 {info['scenes']} 场 / {info['shots']} 镜"
        except Exception as exc:
            messagebox.showerror("导入失败", str(exc))
            return
        self.reload()
        name = self._import_name or self.project.title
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
        self.title(f"编辑 {shot.id}")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        self.resizable(False, False)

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
                 bg=CARD, fg="#a49b8d", font=(FAMILY, 8)).grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 0))
        row += 1

        btns = tk.Frame(form, bg=CARD)
        btns.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="保存并重排", style="Accent.TButton", command=self.save).pack(side="left")
        ttk.Button(btns, text="删除", command=self.delete).pack(side="left", padx=6)
        ttk.Button(btns, text="复制", command=self.duplicate).pack(side="left")
        ttk.Button(btns, text="生成参考图", command=self.gen_image).pack(side="left", padx=6)
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right")

        self.update_idletasks()
        self._center(master)

    def _center(self, master: tk.Tk) -> None:
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
        y = master.winfo_rooty() + (master.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

    # ---- 动作 ----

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
            messagebox.showinfo("已生成", str(out))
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
        self.destroy()
        app.reload()
        app.status.config(text=f"已复制为 {new['id']}")
        app.select_and_see(new["id"])


# ------------------------------------------------------------------ 智能体窗口

class AgentWindow(tk.Toplevel):
    def __init__(self, master: App):
        super().__init__(master)
        self.app = master
        self.title("ShotCall 智能体")
        self.geometry(f"{int(560 * master.scale)}x{int(660 * master.scale)}")
        self.configure(bg=CARD)
        self.queue: queue.Queue = queue.Queue()

        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(head, text="智能体", bg=CARD, fg=INK, font=(FAMILY, 13, "bold")).pack(side="left")
        self.mode = tk.Label(head, text="", bg=CARD, fg=MUTED, font=(FAMILY, 9))
        self.mode.pack(side="left", padx=10)
        ttk.Button(head, text="设置模型", command=self.open_settings).pack(side="right")

        actions = tk.Frame(self, bg=CARD)
        actions.pack(fill="x", padx=14, pady=(0, 6))
        ttk.Button(actions, text="自动处理冲突", style="Accent.TButton",
                   command=lambda: self.run("把排不进的镜头处理掉：能改档期就改，改完重新验证")).pack(side="left")
        ttk.Button(actions, text="按天重排",
                   command=lambda: self.run("按场地和档期把整部片重新排一次，尽量减少转场")).pack(side="left", padx=6)

        self.log = tk.Text(self, bg="#fbf8f2", fg=INK, wrap="word", relief="flat",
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

        self._append("提示", "28 号下雨了怎么办 / 26 号推迟两小时 / 把整部片排一下", "step")
        self._sync_mode()
        self.after(200, self._drain)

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

    def run(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        self.entry.delete(0, "end")
        cfg = self.app.config()
        if cfg.get("mode") == "model":
            if not cfg.get("api_key"):
                messagebox.showwarning("缺 API key", "请在「设置」里填 key，或切回演示模式")
                return
            provider = agent_loop.OpenAICompat(cfg["base_url"], cfg["api_key"], cfg["model"])
        else:
            provider = agent_loop.DemoProvider(text)

        self._append("我", text, "user")

        def work():
            try:
                self.queue.put(("done", agent_loop.run(text, self.app.data_dir, provider)))
            except Exception as exc:
                self.queue.put(("error", exc))

        threading.Thread(target=work, daemon=True).start()

    def _drain(self) -> None:
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "error":
                    self._append("出错", str(payload), "step")
                    continue
                for ev in payload.get("events", []):
                    if ev.get("type") == "thought":
                        self._append("· 想", ev["text"], "step")
                    else:
                        first = (ev.get("result") or "").splitlines()[0][:64]
                        self._append("· 调", f"{ev['name']} → {first}", "step")
                self._append("结果", payload.get("final", ""), "bot")
                session = payload.get("session")
                if session is not None:
                    self.app.project = session.project
                    self.app.weather = session.weather
                    self.app.schedule = session.schedule
                    self.app.refresh()
                    self.app.status.config(text="智能体已更新排程")
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(250, self._drain)


# ------------------------------------------------------------------ 资源 / 设置 / 导入

class ResourceDialog(tk.Toplevel):
    def __init__(self, master: App, rid: str):
        super().__init__(master)
        self.app = master
        self.rid = rid
        self.resource = master.project.resource(rid)
        self.title(f"编辑档期 · {self.resource.name}")
        self.geometry(f"{int(500 * master.scale)}x{int(380 * master.scale)}")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()

        tk.Label(self, text=self.resource.name, bg=CARD, fg=INK, font=(FAMILY, 12, "bold")).pack(
            anchor="w", padx=16, pady=(14, 2))
        tk.Label(self, text="格式 2026-11-28 08:00；留空表示全程可用", bg=CARD, fg=MUTED,
                 font=(FAMILY, 9)).pack(anchor="w", padx=16)

        self.rows_frame = tk.Frame(self, bg=CARD)
        self.rows_frame.pack(fill="both", expand=True, padx=16, pady=8)
        self.rows: list[tuple[tk.StringVar, tk.StringVar]] = []
        for w in self.resource.windows:
            self._add_row(w.start.strftime("%Y-%m-%d %H:%M"), w.end.strftime("%Y-%m-%d %H:%M"))

        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=16, pady=(0, 14))
        ttk.Button(btns, text="添加一段", command=lambda: self._add_row("", "")).pack(side="left")
        ttk.Button(btns, text="保存", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=6)

    def _add_row(self, start: str, end: str) -> None:
        row = tk.Frame(self.rows_frame, bg=CARD)
        row.pack(fill="x", pady=2)
        s, e = tk.StringVar(value=start), tk.StringVar(value=end)
        tk.Entry(row, textvariable=s, width=18, relief="solid", bd=1).pack(side="left")
        tk.Label(row, text="→", bg=CARD, fg=MUTED).pack(side="left", padx=4)
        tk.Entry(row, textvariable=e, width=18, relief="solid", bd=1).pack(side="left")
        tk.Button(row, text="×", relief="flat", bg=CARD, fg=MUTED, command=row.destroy).pack(side="left", padx=6)
        self.rows.append((s, e))

    def save(self) -> None:
        windows = []
        for s, e in self.rows:
            if not s.get().strip() or not e.get().strip():
                continue
            try:
                windows.append({"start": parse_dt(s.get().strip()).strftime("%Y-%m-%dT%H:%M"),
                                "end": parse_dt(e.get().strip()).strftime("%Y-%m-%dT%H:%M")})
            except Exception:
                messagebox.showerror("时间格式不对", f"{s.get()} → {e.get()}\n例：2026-11-28 08:00")
                return
        self.app.write_resource(self.rid, self.resource.name, self.resource.kind, windows)
        self.destroy()
        self.app.reload()
        self.app.status.config(text=f"已更新 {self.resource.name} 的档期")


class SettingsDialog(tk.Toplevel):
    def __init__(self, master: App):
        super().__init__(master)
        self.app = master
        cfg = master.config()
        self.title("设置 · 模型")
        self.geometry(f"{int(520 * master.scale)}x{int(330 * master.scale)}")
        self.configure(bg=CARD)
        self.grab_set()

        tk.Label(self, text="智能体使用哪个模型", bg=CARD, fg=INK, font=(FAMILY, 13, "bold")).pack(
            anchor="w", padx=18, pady=(16, 2))
        tk.Label(self, text="演示模式不需要 key；模型模式走任何 OpenAI 兼容接口。", bg=CARD, fg=MUTED,
                 font=(FAMILY, 9)).pack(anchor="w", padx=18)

        form = tk.Frame(self, bg=CARD)
        form.pack(fill="x", padx=18, pady=12)
        form.columnconfigure(1, weight=1)
        self.mode = tk.StringVar(value=cfg.get("mode", "demo"))
        self.base = tk.StringVar(value=cfg.get("base_url", ""))
        self.model = tk.StringVar(value=cfg.get("model", ""))
        self.key = tk.StringVar(value="")
        self.img_provider = tk.StringVar(value=cfg.get("image_provider", "openai"))
        self.img_base = tk.StringVar(value=cfg.get("image_base_url", ""))
        self.img_model = tk.StringVar(value=cfg.get("image_model", ""))
        self.img_key = tk.StringVar(value="")

        for row, (label, widget) in enumerate([
            ("模式", ttk.Combobox(form, textvariable=self.mode, values=["demo", "model"], state="readonly")),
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

        tk.Label(form, text="key 留空表示不修改。绘图接口填 OpenAI 兼容地址（如硅基流动），模型如 flux.1-schnell。",
                 bg=CARD, fg="#a49b8d", font=(FAMILY, 8), wraplength=380, justify="left").grid(
            row=7, column=1, sticky="w")

        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=18, pady=(6, 14), side="bottom")
        ttk.Button(btns, text="保存", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=6)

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
        if cfg["mode"] == "model" and not cfg.get("api_key"):
            messagebox.showwarning("还没填 key", "模型模式需要 API key，否则请用演示模式")
            return
        self.app.save_config(cfg)
        self.destroy()
        messagebox.showinfo("已保存", "设置已保存到 config.json")


class ImportPreview(tk.Toplevel):
    COLS = {
        "shots": [("shot", "镜号", 80), ("scene", "场次", 60), ("size", "景别", 70),
                  ("technique", "手法", 90), ("desc", "画面", 300), ("location", "场地", 120),
                  ("cast", "演员", 140)],
        "resources": [("name", "名称", 160), ("kind", "类型", 80), ("start", "开始", 150), ("end", "结束", 150)],
    }

    def __init__(self, master: App, parsed, kind: str, on_confirm):
        super().__init__(master)
        self.parsed, self.kind, self.on_confirm = parsed, kind, on_confirm
        self.title("导入预览")
        self.geometry(f"{int(1000 * master.scale)}x{int(600 * master.scale)}")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()

        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x", padx=18, pady=(14, 6))
        tk.Label(head, text=parsed.summary(), bg=CARD, fg=INK, font=(FAMILY, 13, "bold")).pack(anchor="w")
        tk.Label(head, text=self._mapping_text(), bg=CARD, fg=MUTED, wraplength=940, justify="left",
                 font=(FAMILY, 9)).pack(anchor="w", pady=(4, 0))
        if parsed.warnings:
            tk.Label(head, text="；".join(parsed.warnings), bg=CARD, fg=ACCENT, wraplength=940,
                     justify="left", font=(FAMILY, 9)).pack(anchor="w", pady=(4, 0))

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
        self.on_confirm(self.parsed, self.kind)
        self.destroy()


# ------------------------------------------------------------------ 入口

def main(argv: list[str] | None = None) -> int:
    import argparse
    import shutil
    import sys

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
