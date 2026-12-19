"""个人事务协同工作台（桌面 UI 模块）。

四个标签：今日安排 / 材料清单 / 提醒与冲突 / 个性化记忆。
左侧是待办列表，顶部是自然语言指令和排程动作。
"""

from __future__ import annotations

import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import messagebox, ttk

from . import agenda, assistant
from .ui_utils import center_window, dialog_brand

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
FAMILY = "Microsoft YaHei UI"
DISPLAY = "ZCOOL KuaiLe"
PRIORITY = {0: "低", 1: "中", 2: "高"}


class WorkbenchFrame(tk.Frame):
    def __init__(self, master: tk.Misc, app):
        super().__init__(master, bg=BG)
        self.app = app
        self.data_dir = app.data_dir
        self.store = assistant.PersonalStore(self.data_dir)
        self.selected_task_id: str | None = None
        self.current_checklist: list[dict] = []
        self._profile_vars: dict[str, tk.StringVar] = {}
        self._notified_reminders: set[str] = set()
        self._build()
        self.refresh()
        self.after(3000, self._popup_reminders)
        self.after(60000, self._tick_reminders)

    # ---------------------------------------------------------- 构建

    def reset_project_state(self) -> None:
        self.selected_task_id = None
        self._notified_reminders.clear()
        self.refresh()

    def _build(self) -> None:
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=14, pady=(10, 6))
        tk.Label(head, text="工作台", bg=BG, fg=INK, font=(DISPLAY, 19, "bold")).pack(side="left")
        tk.Label(head, text="个人事务协同 · 规划 — 执行 — 反思", bg=BG, fg=MUTED,
                 font=(FAMILY, 9)).pack(side="left", padx=10)
        self.weather_label = tk.Label(head, text="天气：加载中…", bg=BG, fg=MUTED, font=(FAMILY, 9))
        self.weather_label.pack(side="left", padx=10)
        ttk.Button(head, text="刷新天气", command=lambda: self.app.refresh_weather()).pack(side="right", padx=(0, 8))
        self.summary_label = tk.Label(head, text="", bg=BG, fg=MUTED, font=(FAMILY, 9))
        self.summary_label.pack(side="right")

        self.banner = tk.Label(self, text="", bg="#e8efff", fg="#27478f", anchor="w",
                               justify="left", font=(FAMILY, 9), padx=10, pady=6)

        # 自然语言输入
        cmd_card = tk.Frame(self, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        self.cmd_card = cmd_card
        cmd_card.pack(fill="x", padx=14, pady=(0, 8))
        row = tk.Frame(cmd_card, bg=CARD)
        row.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(row, text="自然语言", bg=CARD, fg=MUTED, font=(FAMILY, 9)).pack(side="left")
        self.instruction_var = tk.StringVar(value="")
        self.instruction_entry = tk.Entry(row, textvariable=self.instruction_var, relief="solid", bd=1,
                                          font=(FAMILY, 10))
        self.instruction_entry.pack(side="left", fill="x", expand=True, padx=(8, 8), ipady=4)
        self.instruction_entry.bind("<Return>", lambda e: self.parse_and_add())
        ttk.Button(row, text="解析并加入", style="Accent.TButton",
                   command=self.parse_and_add).pack(side="left")
        ttk.Button(row, text="示例", command=self.fill_example).pack(side="left", padx=(6, 0))

        actions = tk.Frame(cmd_card, bg=CARD)
        actions.pack(fill="x", padx=10, pady=(0, 8))
        ttk.Button(actions, text="AI 自动排程", style="Accent.TButton",
                   command=self.ai_auto_schedule).pack(side="left")
        ttk.Button(actions, text="手动 CSP", command=self.auto_schedule).pack(side="left", padx=6)
        ttk.Button(actions, text="推迟 30 分钟", command=self.delay_30).pack(side="left", padx=6)
        ttk.Button(actions, text="撤销上次", command=self.undo).pack(side="left", padx=6)
        ttk.Button(actions, text="刷新", command=self.refresh).pack(side="left", padx=6)
        self.status_label = tk.Label(actions, text="", bg=CARD, fg=MUTED, font=(FAMILY, 9))
        self.status_label.pack(side="right")

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(0, 8))

        # 左：任务列表
        left = tk.Frame(body, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))
        lhead = tk.Frame(left, bg=CARD)
        lhead.pack(fill="x", padx=8, pady=(8, 4))
        tk.Label(lhead, text="待办与任务", bg=CARD, fg=INK, font=(DISPLAY, 13, "bold")).pack(side="left")
        ttk.Button(lhead, text="新建任务", command=self.new_task).pack(side="right")
        cols = ("title", "kind", "due", "priority", "status", "scheduled", "checklist")
        heads = ("标题", "类型", "截止", "优先", "状态", "已排时间", "材料")
        widths = (140, 52, 112, 52, 52, 112, 72)
        factor = max(1.0, getattr(self.app, "scale", 1.0)) * 0.73
        self.task_tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        for c, h, w in zip(cols, heads, widths):
            self.task_tree.heading(c, text=h, anchor="w")
            self.task_tree.column(c, width=int(w * factor), anchor="w", stretch=(c == "title"))
        tv = ttk.Scrollbar(left, orient="vertical", command=self.task_tree.yview)
        self.task_tree.configure(yscrollcommand=tv.set)
        tv.pack(side="right", fill="y")
        self.task_tree.pack(fill="both", expand=True, padx=6, pady=(0, 4))
        self.task_tree.tag_configure("done", foreground=MUTED)
        self.task_tree.tag_configure("overdue", foreground=DANGER)
        self.task_tree.bind("<<TreeviewSelect>>", self._on_task_select)
        self.task_tree.bind("<Double-1>", lambda e: self.edit_task())

        tbtns = tk.Frame(left, bg=CARD)
        tbtns.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(tbtns, text="编辑", command=self.edit_task).pack(side="left")
        ttk.Button(tbtns, text="完成/取消", command=self.toggle_done).pack(side="left", padx=6)
        ttk.Button(tbtns, text="删除", command=self.delete_task).pack(side="left")

        # 右：详情标签页
        right = tk.Frame(body, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        right.pack(side="left", fill="both", expand=True)
        self.nb = ttk.Notebook(right)
        self.nb.pack(fill="both", expand=True, padx=6, pady=6)
        self.tab_today = tk.Frame(self.nb, bg=CARD)
        self.tab_checklist = tk.Frame(self.nb, bg=CARD)
        self.tab_remind = tk.Frame(self.nb, bg=CARD)
        self.tab_memory = tk.Frame(self.nb, bg=CARD)
        self.nb.add(self.tab_today, text="今日个人任务")
        self.nb.add(self.tab_checklist, text="材料清单")
        self.nb.add(self.tab_remind, text="提醒与冲突")
        self.nb.add(self.tab_memory, text="个性化记忆")
        self._build_today(self.tab_today)
        self._build_checklist(self.tab_checklist)
        self._build_remind(self.tab_remind)
        self._build_memory(self.tab_memory)

    def _build_today(self, parent: tk.Frame) -> None:
        today_head = tk.Frame(parent, bg=CARD)
        today_head.pack(fill="x", padx=8, pady=(8, 4))
        tk.Label(today_head, text="今日个人任务", bg=CARD, fg=INK,
                 font=(DISPLAY, 12, "bold")).pack(side="left")
        ttk.Button(today_head, text="查看完整日程",
                   command=lambda: self.app.enter_workspace("agenda")).pack(side="right")
        cols = ("time", "kind", "title", "place", "state")
        self.today_tree = ttk.Treeview(parent, columns=cols, show="headings", height=12)
        for c, h, w in zip(cols, ("时间", "类型", "事项", "地点", "状态"), (110, 56, 240, 120, 60)):
            self.today_tree.heading(c, text=h, anchor="w")
            self.today_tree.column(c, width=w, anchor="w", stretch=(c == "title"))
        self.today_tree.pack(fill="both", expand=True, padx=6, pady=4)
        self.today_tree.tag_configure("task", background="#f1ede3")
        self.today_tree.tag_configure("overdue", background=DANGER_SOFT, foreground=DANGER)

    def _build_checklist(self, parent: tk.Frame) -> None:
        self.check_title = tk.Label(parent, text="未选择任务", bg=CARD, fg=INK,
                                    font=(DISPLAY, 12, "bold"), anchor="w")
        self.check_title.pack(fill="x", padx=8, pady=(8, 2))
        self.check_info = tk.Label(parent, text="", bg=CARD, fg=MUTED, font=(FAMILY, 9), anchor="w")
        self.check_info.pack(fill="x", padx=8)
        self.check_tree = ttk.Treeview(parent, columns=("done", "item"), show="headings", height=12)
        self.check_tree.heading("done", text="状态", anchor="w")
        self.check_tree.heading("item", text="材料")
        self.check_tree.column("done", width=50, anchor="w", stretch=False)
        self.check_tree.column("item", width=260, anchor="w", stretch=True)
        self.check_tree.pack(fill="both", expand=True, padx=6, pady=4)
        self.check_tree.bind("<Double-1>", lambda e: self.toggle_checklist())
        bar = tk.Frame(parent, bg=CARD)
        bar.pack(fill="x", padx=6, pady=(0, 8))
        self.new_check_var = tk.StringVar()
        tk.Entry(bar, textvariable=self.new_check_var, relief="solid", bd=1).pack(side="left", fill="x", expand=True, ipady=3)
        ttk.Button(bar, text="添加", command=self.add_checklist).pack(side="left", padx=4)
        ttk.Button(bar, text="勾选/取消", command=self.toggle_checklist).pack(side="left", padx=4)
        ttk.Button(bar, text="删除", command=self.remove_checklist).pack(side="left")

    def _build_remind(self, parent: tk.Frame) -> None:
        tk.Label(parent, text="提醒与冲突", bg=CARD, fg=INK, font=(DISPLAY, 12, "bold")).pack(
            anchor="w", padx=8, pady=(8, 4))
        self.remind_text = tk.Text(parent, bg="#fbfaf4", fg=INK, wrap="word", relief="flat",
                                   font=(FAMILY, 9), padx=10, pady=8, state="disabled")
        self.remind_text.pack(fill="both", expand=True, padx=6, pady=4)

    def _build_memory(self, parent: tk.Frame) -> None:
        tk.Label(parent, text="个性化记忆（排程会按这里约束）", bg=CARD, fg=INK,
                 font=(DISPLAY, 12, "bold")).pack(anchor="w", padx=8, pady=(8, 4))
        form = tk.Frame(parent, bg=CARD)
        form.pack(fill="x", padx=8)
        fields = [
            ("work_start", "工作开始"), ("work_end", "工作结束"),
            ("lunch_start", "午休开始"), ("lunch_end", "午休结束"),
            ("buffer_min", "任务间缓冲(分)"), ("commute_min", "通勤(分)"),
            ("preferred_hours", "偏好时段（逗号分隔）"), ("rest_days", "休息日（逗号分隔）"),
        ]
        for i, (key, label) in enumerate(fields):
            r, c = divmod(i, 2)
            tk.Label(form, text=label, bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=r * 2, column=c, sticky="w", padx=(0, 10))
            var = tk.StringVar()
            self._profile_vars[key] = var
            tk.Entry(form, textvariable=var, relief="solid", bd=1, width=22).grid(row=r * 2 + 1, column=c, sticky="ew", pady=(0, 6), padx=(0, 10))
        form.columnconfigure(0, weight=1)
        form.columnconfigure(1, weight=1)
        tk.Label(form, text="备注", bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=8, column=0, sticky="w")
        self.profile_note = tk.StringVar()
        tk.Entry(form, textvariable=self.profile_note, relief="solid", bd=1).grid(row=9, column=0, columnspan=2, sticky="ew")
        ttk.Button(parent, text="保存记忆", style="Accent.TButton", command=self.save_memory).pack(anchor="w", padx=8, pady=(8, 4))
        self.history_text = tk.Text(parent, bg="#fbfaf4", fg=MUTED, wrap="word", relief="flat",
                                    font=(FAMILY, 8), padx=8, pady=6, height=8, state="disabled")
        self.history_text.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    # ---------------------------------------------------------- 刷新

    def refresh(self) -> None:
        data = self.store.load()
        tasks = [assistant.Task.from_dict(x) for x in data.get("tasks", [])]
        self.update_weather()
        self._fill_tasks(tasks)
        self._fill_today(tasks)
        self._fill_remind()
        self._fill_memory(data.get("profile", {}), data.get("history", []))
        if self.selected_task_id:
            self._fill_checklist(tasks)
        self._update_summary(tasks)

    def update_weather(self) -> None:
        try:
            self.weather_label.config(text=self.app.weather_text(date.today()))
        except Exception:
            pass

    def _update_summary(self, tasks: list[assistant.Task]) -> None:
        pending = [t for t in tasks if t.status != "完成"]
        scheduled = [t for t in pending if t.scheduled]
        self.summary_label.config(
            text=f"待办 {len(pending)}　已排 {len(scheduled)}　今日 {date.today():%m-%d}"
        )
        self._update_banner(assistant.upcoming_reminders(self.store, date.today()))

    def _update_banner(self, reminders: list[str]) -> None:
        if reminders:
            self.banner.config(text="主动提醒：" + "；".join(reminders[:3]))
            if not self.banner.winfo_manager():
                self.banner.pack(fill="x", padx=14, pady=(0, 6), before=self.cmd_card)
        elif self.banner.winfo_manager():
            self.banner.pack_forget()

    def _tick_reminders(self) -> None:
        try:
            if not self.winfo_exists():
                return
            self._fill_remind()
            self._update_banner(assistant.upcoming_reminders(self.store, date.today()))
            self._popup_reminders()
            self.after(60000, self._tick_reminders)
        except tk.TclError:
            pass

    def _popup_reminders(self, force: bool = False) -> None:
        """桌面提醒：同一会话内每条提醒只弹一次；force 用于托盘“检查提醒”。"""
        try:
            if not self.winfo_exists():
                return
            all_msgs = assistant.reminder_due_now(self.store, datetime.now())
            msgs = all_msgs if force else [m for m in all_msgs if m not in self._notified_reminders]
            if not msgs:
                return
            self._notified_reminders.update(msgs)
            self.app.show_reminder_popup("\n".join("· " + m for m in msgs[:5]))
        except tk.TclError:
            pass

    def _fill_tasks(self, tasks: list[assistant.Task]) -> None:
        self.task_tree.delete(*self.task_tree.get_children())
        order = {"待办": 0, "已排": 1, "完成": 2}
        for t in sorted(tasks, key=lambda x: (order.get(x.status, 9), x.due_date or "9999", -x.priority)):
            missing = sum(1 for x in t.checklist if not x.get("done"))
            iid = f"task:{t.id}"
            tags = ()
            if t.status == "完成":
                tags = ("done",)
            elif t.overdue:
                tags = ("overdue",)
            due_text = (f"{t.due_date[5:]} {t.due_time}".strip() if t.due_date else "")
            self.task_tree.insert("", "end", iid=iid, tags=tags, values=(
                t.title, t.kind, due_text, PRIORITY.get(t.priority, "中"),
                t.status, t.display_time(),
                f"{len(t.checklist)}项" + (f"({missing})" if missing else ""),
            ))
        if self.selected_task_id and self.task_tree.exists(f"task:{self.selected_task_id}"):
            self.task_tree.selection_set(f"task:{self.selected_task_id}")

    def _fill_today(self, tasks: list[assistant.Task]) -> None:
        """今日任务只显示需要处理的个人任务，不再重复拍摄通告/个人日程。"""
        self.today_tree.delete(*self.today_tree.get_children())
        today = date.today()
        rows: list[tuple[str, tuple, tuple]] = []
        for t in tasks:
            if t.status == "完成":
                continue
            due_today = t.due_date == today.isoformat()
            scheduled_today = False
            s = t.start_dt if t.scheduled else None
            e = t.end_dt if t.scheduled else None
            if s and e and s.date() == today:
                scheduled_today = True
            if not (due_today or t.overdue or scheduled_today):
                continue
            if scheduled_today and s and e:
                time_text = f"{s:%H:%M}–{e:%H:%M}"
                sort_time = s
            elif t.due_date:
                time_text = f"{t.due_date[5:]} {t.due_time or '18:00'}"
                sort_time = datetime.strptime(
                    f"{t.due_date} {t.due_time or '18:00'}", "%Y-%m-%d %H:%M")
            else:
                time_text = "—"
                sort_time = datetime.max
            state = "逾期" if t.overdue else ("已排" if t.scheduled else "待办")
            rows.append((f"{sort_time:%Y-%m-%d %H:%M}", (
                time_text, t.kind, t.title, t.location, state,
            ), ("overdue",) if t.overdue else ("task",)))
        if not rows:
            self.today_tree.insert("", "end", values=(
                "—", "空", "今天没有需要处理的个人任务；拍摄通告和个人日程请在「编导日程」查看",
                "", "",
            ), tags=("task",))
        for _sort, values, tags in sorted(rows, key=lambda x: x[0]):
            self.today_tree.insert("", "end", values=values, tags=tags)

    def _fill_remind(self) -> None:
        store = self.store
        items = agenda.load_items(self.app.data_dir)
        msgs = assistant.upcoming_reminders(store, date.today())
        msgs += assistant.conflicts_now(store, self.app.schedule, items, date.today())
        if not msgs:
            msgs = ["没有待处理提醒，也没有发现时间冲突。"]
        self.remind_text.configure(state="normal")
        self.remind_text.delete("1.0", "end")
        self.remind_text.insert("end", "\n".join("· " + m for m in msgs))
        self.remind_text.configure(state="disabled")

    def _fill_memory(self, profile: dict, history: list[dict]) -> None:
        for key, var in self._profile_vars.items():
            value = profile.get(key, "")
            if isinstance(value, list):
                value = "、".join(value)
            var.set(str(value))
        self.profile_note.set(profile.get("notes", ""))
        self.history_text.configure(state="normal")
        self.history_text.delete("1.0", "end")
        for h in history[-10:]:
            self.history_text.insert("end", f"{h.get('time', '')}  {h.get('action', '')}  {h.get('detail', '')}\n")
        self.history_text.configure(state="disabled")

    # ---------------------------------------------------------- 任务选择 / 清单

    def _selected_task(self) -> assistant.Task | None:
        sel = self.task_tree.selection()
        if not sel or not sel[0].startswith("task:"):
            return None
        task_id = sel[0].split(":", 1)[1]
        return next((t for t in self.store.tasks() if t.id == task_id), None)

    def _on_task_select(self, _event=None) -> None:
        sel = self.task_tree.selection()
        if not sel or not sel[0].startswith("task:"):
            return
        self.selected_task_id = sel[0].split(":", 1)[1]
        self._fill_checklist(self.store.tasks())

    def _fill_checklist(self, tasks: list[assistant.Task]) -> None:
        self.check_tree.delete(*self.check_tree.get_children())
        task = next((t for t in tasks if t.id == self.selected_task_id), None)
        if not task:
            self.check_title.config(text="未选择任务")
            self.check_info.config(text="")
            return
        self.check_title.config(text=task.title)
        missing = sum(1 for x in task.checklist if not x.get("done"))
        self.check_info.config(text=f"{task.category} · 共 {len(task.checklist)} 项，缺 {missing} 项")
        self.current_checklist = task.checklist
        for i, x in enumerate(task.checklist):
            self.check_tree.insert("", "end", iid=str(i),
                                   values=("☑" if x.get("done") else "☐", x.get("text", "")))

    def toggle_checklist(self) -> None:
        sel = self.check_tree.selection()
        if not sel or not self.selected_task_id:
            return
        idx = int(sel[0])
        tasks = self.store.tasks()
        for t in tasks:
            if t.id == self.selected_task_id and 0 <= idx < len(t.checklist):
                t.checklist[idx]["done"] = not t.checklist[idx].get("done", False)
        self.store.save_tasks(tasks)
        self._fill_checklist(tasks)
        self._fill_tasks(tasks)

    def add_checklist(self) -> None:
        text = self.new_check_var.get().strip()
        if not text or not self.selected_task_id:
            return
        self.store.add_checklist_item(self.selected_task_id, text)
        self.new_check_var.set("")
        self._fill_checklist(self.store.tasks())
        self._fill_tasks(self.store.tasks())

    def remove_checklist(self) -> None:
        sel = self.check_tree.selection()
        if not sel or not self.selected_task_id:
            return
        self.store.remove_checklist_item(self.selected_task_id, int(sel[0]))
        self._fill_checklist(self.store.tasks())
        self._fill_tasks(self.store.tasks())

    # ---------------------------------------------------------- 指令 / 排程

    def fill_example(self) -> None:
        self.instruction_var.set("下周三前把出差报销材料准备好，并在周五前提醒我把论文初稿发给导师")

    def _task_for_instruction(self, text: str) -> assistant.Task | None:
        selected = self._selected_task()
        if selected:
            return selected
        tasks = self.store.tasks()
        if self.selected_task_id:
            remembered = next((t for t in tasks if t.id == self.selected_task_id), None)
            if remembered:
                return remembered
        matches = [t for t in tasks if t.title and t.title in text]
        if matches:
            return max(matches, key=lambda t: len(t.title))
        today = date.today()
        todays = [t for t in tasks if t.scheduled and t.start_dt and t.start_dt.date() == today
                  and t.status != "完成"]
        return todays[0] if len(todays) == 1 else None

    def parse_and_add(self) -> None:
        text = self.instruction_var.get().strip()
        if not text:
            messagebox.showinfo("提示", "先输入一句自然语言指令")
            return

        # 自然语言改期：延期到后天 3 点 / 改到周五下午 2 点
        move = assistant.parse_reschedule_command(text, date.today())
        if move:
            task = self._task_for_instruction(text)
            if task is None:
                messagebox.showinfo("要改哪条任务", "先在左侧选中一条任务，或在指令里写出它的标题")
                return
            target = datetime.combine(move["date"], datetime.strptime(move["time"], "%H:%M").time())
            res = assistant.plan_move_task(
                self.store, task.id, target, self.app.schedule, agenda.load_items(self.app.data_dir))
            if res["error"]:
                messagebox.showinfo("没有这个任务", res["error"])
                return
            lines = list(res["diffs"])
            if res["conflicts"]:
                lines.append("与这些安排冲突：" + "、".join(res["conflicts"]))
            prompt = "确认把任务改到指定时间？\n" + "\n".join("· " + x for x in lines)
            if res["conflicts"]:
                prompt += "\n\n有冲突，仍然应用吗？"
            if not messagebox.askyesno("确认延期", prompt):
                return
            self.store.apply_tasks(res["tasks"], "自然语言改期")
            self.instruction_var.set("")
            self.refresh()
            self.status_label.config(text=f"已改到 {target:%Y-%m-%d %H:%M}，可撤销")
            return

        cfg = self.app.config()
        if cfg.get("mode") != "model" or not cfg.get("api_key"):
            messagebox.showwarning("需要先配置 AI 模型",
                                   "自然语言解析是核心流程，请在右上角「设置」里选择 model 并填 API Key。\n"
                                   "没有模型时，AI 协调主线不可用；手动表单只能作为基础编辑兜底。")
            return
        source_label = "模型抽取"
        try:
            parsed = assistant.parse_instruction_model(
                text, date.today(), cfg.get("base_url", ""), cfg["api_key"], cfg.get("model", ""))
        except Exception as exc:
            if not messagebox.askyesno("模型调用失败",
                                       f"模型接口出错：{exc}\n\n是否临时使用本地规则降级解析？"):
                return
            parsed = assistant.parse_instruction(text, date.today())
            source_label = f"模型失败，例外降级（{exc}）"
        if not parsed:
            messagebox.showinfo("没解析出任务", "换一句带时间或事项的话试试")
            return
        lines = [f"解析方式：{source_label}"]
        for t in parsed:
            deps = f" 依赖 {t.dependencies}" if t.dependencies else ""
            lines.append(f"· {t.title}（{t.kind}/{t.category}）截止 {t.due_date} {t.due_time}，优先级{PRIORITY.get(t.priority, '中')}{deps}\n  材料 {len(t.checklist)} 项")
        if not messagebox.askyesno("确认加入任务", "解析结果：\n" + "\n".join(lines) + "\n\n确认加入吗？"):
            return
        tasks = self.store.tasks()
        tasks.extend(parsed)
        self.store.apply_tasks(tasks, "解析自然语言指令")
        self.store.log("解析指令", f"{source_label}：{text[:60]}")
        self.instruction_var.set("")
        self.selected_task_id = parsed[0].id
        self.refresh()
        self.status_label.config(text=f"已加入 {len(parsed)} 项任务（{source_label}）")

    def ai_auto_schedule(self) -> None:
        self.app.ask_agent("把当前未排的个人任务按约束自动排一下；先给排程预览，等我确认后再应用。"
                           "如果排不进，说明卡在哪条约束上。")

    def auto_schedule(self) -> None:
        res = assistant.plan_schedule(self.store, self.app.schedule,
                                      agenda.load_items(self.app.data_dir), date.today())
        lines = res["diffs"][:10]
        if res["unscheduled"]:
            lines.append("仍排不进：" + "、".join(res["unscheduled"]))
        if not lines:
            messagebox.showinfo("自动排程", "没有需要排程的待办任务")
            return
        if not messagebox.askyesno("确认排程", "排程结果（确认后才会写入）：\n" + "\n".join("· " + x for x in lines)):
            return
        self.store.apply_tasks(res["tasks"], "自动排程")
        self.refresh()
        self.status_label.config(text=f"已排程 {res['placed']} 项（搜索节点 {res['nodes']}）")

    def delay_30(self) -> None:
        res = assistant.plan_delay(self.store, self.app.schedule,
                                   agenda.load_items(self.app.data_dir), 30, date.today())
        if not res["diffs"]:
            messagebox.showinfo("滚动重排", "今天没有已排任务可以推迟")
            return
        if not messagebox.askyesno("确认滚动重排", "改动预览：\n" + "\n".join("· " + x for x in res["diffs"][:10])):
            return
        self.store.apply_tasks(res["tasks"], "推迟 30 分钟")
        self.refresh()
        self.status_label.config(text="已应用推迟 30 分钟，可点撤销")

    def undo(self) -> None:
        if self.store.undo():
            self.refresh()
            self.status_label.config(text="已撤销上一步")
        else:
            messagebox.showinfo("撤销", "没有可撤销的操作")

    def toggle_done(self) -> None:
        task = self._selected_task()
        if not task:
            return
        tasks = self.store.tasks()
        for t in tasks:
            if t.id == task.id:
                t.status = "待办" if t.status == "完成" else "完成"
        self.store.apply_tasks(tasks, "切换完成状态")
        self.refresh()

    def delete_task(self) -> None:
        task = self._selected_task()
        if not task or not messagebox.askyesno("删除任务", f"删除「{task.title}」？"):
            return
        tasks = [t for t in self.store.tasks() if t.id != task.id]
        self.store.apply_tasks(tasks, "删除任务")
        self.selected_task_id = None
        self.refresh()

    def new_task(self) -> None:
        TaskEditor(self, None)

    def edit_task(self) -> None:
        task = self._selected_task()
        if task:
            TaskEditor(self, task)

    def save_memory(self) -> None:
        profile = self.store.profile()
        for key in ("work_start", "work_end", "lunch_start", "lunch_end"):
            profile[key] = self._profile_vars[key].get().strip()
        for key in ("buffer_min", "commute_min"):
            try:
                profile[key] = int(self._profile_vars[key].get().strip() or 0)
            except ValueError:
                profile[key] = 10
        profile["preferred_hours"] = [x.strip() for x in self._profile_vars["preferred_hours"].get().replace("，", ",").split(",") if x.strip()]
        profile["rest_days"] = [x.strip() for x in self._profile_vars["rest_days"].get().replace("，", ",").split(",") if x.strip()]
        profile["notes"] = self.profile_note.get().strip()
        self.store.save_profile(profile)
        self.store.log("保存记忆", "作息/偏好已更新")
        self.refresh()
        self.status_label.config(text="个性化记忆已保存")


class TaskEditor(tk.Toplevel):
    def __init__(self, master: WorkbenchFrame, task: assistant.Task | None):
        super().__init__(master)
        self.master_frame = master
        self.task = task
        self.title("编辑任务" if task else "新建任务")
        self.geometry("520x560")
        self.configure(bg=CARD)
        self.transient(master)
        self.grab_set()
        dialog_brand(self, "TASK")
        src = task or assistant.Task(id=assistant._new_id(), title="", due_date=(date.today() + timedelta(days=1)).isoformat(), due_time="18:00")
        default_remind = src.remind_at or (f"{src.due_date} {src.due_time}".strip() if src.due_date else "")
        self.vars: dict[str, tk.StringVar] = {}
        form = tk.Frame(self, bg=CARD)
        form.pack(fill="both", expand=True, padx=16, pady=12)
        form.columnconfigure(1, weight=1)
        fields = [
            ("title", "标题", src.title, None),
            ("kind", "类型", src.kind, ["任务", "提醒", "事件"]),
            ("category", "分类", src.category, ["个人", "报销", "论文", "会议", "出行", "账单", "邮件", "购物"]),
            ("due_date", "截止日期", src.due_date, None),
            ("due_time", "截止时间", src.due_time, None),
            ("remind_at", "提醒时间", default_remind, None),
            ("duration_min", "时长(分)", str(src.duration_min), None),
            ("priority", "优先级", PRIORITY.get(src.priority, "中"), ["低", "中", "高"]),
            ("location", "地点", src.location, None),
            ("people", "关联对象", src.people, None),
            ("note", "备注", src.note, None),
        ]
        for i, (key, label, value, choices) in enumerate(fields):
            tk.Label(form, text=label, bg=CARD, fg=MUTED, font=(FAMILY, 9)).grid(row=i, column=0, sticky="w", pady=4, padx=(0, 8))
            var = tk.StringVar(value=value)
            self.vars[key] = var
            if choices:
                w = ttk.Combobox(form, textvariable=var, values=choices, state="readonly", width=28)
            else:
                w = tk.Entry(form, textvariable=var, relief="solid", bd=1, width=30)
            w.grid(row=i, column=1, sticky="ew", pady=4)
        btns = tk.Frame(self, bg=CARD)
        btns.pack(fill="x", padx=16, pady=(0, 12))
        ttk.Button(btns, text="保存", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=6)
        center_window(self, 520, 600)

    def save(self) -> None:
        title = self.vars["title"].get().strip()
        if not title:
            messagebox.showwarning("缺标题", "请填任务标题")
            return
        try:
            day = date.fromisoformat(self.vars["due_date"].get().strip())
        except ValueError:
            messagebox.showerror("日期格式不对", "例：2026-12-15")
            return
        tm = self.vars["due_time"].get().strip() or ("09:00" if self.vars["kind"].get() == "提醒" else "18:00")
        try:
            datetime.strptime(tm, "%H:%M")
        except ValueError:
            messagebox.showerror("时间格式不对", "例：18:00")
            return
        try:
            duration = max(5, int(float(self.vars["duration_min"].get() or 30)))
        except ValueError:
            duration = 30
        remind_at = self.vars["remind_at"].get().strip()
        if not remind_at:
            remind_at = f"{day.isoformat()} {tm}"
        try:
            datetime.strptime(remind_at, "%Y-%m-%d %H:%M")
        except ValueError:
            messagebox.showerror("提醒时间格式不对", "例：2026-12-15 16:00；留空则按截止时间提醒")
            return
        tasks = self.master_frame.store.tasks()
        target = next((t for t in tasks if t.id == self.task.id), None) if self.task else None
        if target is None:
            target = assistant.Task(id=assistant._new_id(), title=title, due_date=day.isoformat(),
                                    due_time=tm, checklist=assistant.default_checklists_for(self.vars["category"].get()))
            tasks.append(target)
        target.title = title
        target.kind = self.vars["kind"].get()
        target.category = self.vars["category"].get()
        target.due_date = day.isoformat()
        target.due_time = tm
        target.remind_at = remind_at
        target.duration_min = duration
        target.priority = {"低": 0, "中": 1, "高": 2}.get(self.vars["priority"].get(), 1)
        target.location = self.vars["location"].get().strip()
        target.people = self.vars["people"].get().strip()
        target.note = self.vars["note"].get().strip()
        if self.task is None and target.checklist == []:
            target.checklist = assistant.default_checklists_for(target.category)
        self.master_frame.store.apply_tasks(tasks, "新建任务" if self.task is None else "编辑任务")
        self.destroy()
        self.master_frame.selected_task_id = target.id
        self.master_frame.refresh()
