"""个人事务协同智能体核心：任务解析、约束排程、材料清单、记忆、提醒、撤销。

数据存放在 data/personal.json：
  profile   个性化记忆（作息、午休、通勤、缓冲、偏好时段、休息日）
  tasks     结构化待办（事件/时间/地点/关联对象/优先级/依赖/材料清单/排期）
  history   执行记录
  last_snapshot  上一次可撤销的修改前快照
"""

from __future__ import annotations

import copy
import json
import re
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from . import agenda, db
from .models import Preferences, Schedule

WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
CN_WEEK = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
PRIORITY_LABEL = {0: "低", 1: "中", 2: "高"}

DEFAULT_PROFILE: dict[str, Any] = {
    "work_start": "09:00",
    "work_end": "18:00",
    "lunch_start": "12:00",
    "lunch_end": "13:00",
    "buffer_min": 10,
    "commute_min": 30,
    "preferred_hours": ["09:00-11:00"],
    "rest_days": ["周六", "周日"],
    "notes": "个人作息与偏好，排程时会遵守",
}

CHECKLISTS = {
    "报销": ["发票/收据", "行程单", "支付记录", "报销单"],
    "论文": ["论文初稿", "提交系统要求核对", "导师联系方式", "附件/格式检查"],
    "出行": ["身份证件", "车票/机票", "酒店预订", "行程单"],
    "会议": ["会议资料", "参会人通知", "地点/线上链接"],
}


def _new_id() -> str:
    return "tk-" + uuid.uuid4().hex[:10]


@dataclass
class Task:
    id: str
    title: str
    kind: str = "任务"          # 任务 | 提醒 | 事件
    category: str = "个人"
    due_date: str = ""          # YYYY-MM-DD
    due_time: str = ""          # HH:MM
    duration_min: int = 30
    priority: int = 1
    status: str = "待办"        # 待办 | 已排 | 完成
    scheduled_start: str = ""   # YYYY-MM-DD HH:MM
    scheduled_end: str = ""
    location: str = ""
    people: str = ""
    dependencies: list[str] = field(default_factory=list)
    checklist: list[dict] = field(default_factory=list)
    note: str = ""
    source: str = ""
    created_at: str = ""
    remind_at: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id, "title": self.title, "kind": self.kind, "category": self.category,
            "due_date": self.due_date, "due_time": self.due_time,
            "duration_min": self.duration_min, "priority": self.priority, "status": self.status,
            "scheduled_start": self.scheduled_start, "scheduled_end": self.scheduled_end,
            "location": self.location, "people": self.people,
            "dependencies": self.dependencies, "checklist": self.checklist,
            "note": self.note, "source": self.source, "created_at": self.created_at,
            "remind_at": self.remind_at,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "Task":
        return cls(
            id=str(raw.get("id") or _new_id()), title=str(raw.get("title", "未命名")),
            kind=str(raw.get("kind", "任务")), category=str(raw.get("category", "个人")),
            due_date=str(raw.get("due_date", "")), due_time=str(raw.get("due_time", "")),
            duration_min=max(5, int(raw.get("duration_min", 30))),
            priority=int(raw.get("priority", 1)), status=str(raw.get("status", "待办")),
            scheduled_start=str(raw.get("scheduled_start", "")),
            scheduled_end=str(raw.get("scheduled_end", "")),
            location=str(raw.get("location", "")), people=str(raw.get("people", "")),
            dependencies=list(raw.get("dependencies", [])),
            checklist=list(raw.get("checklist", [])), note=str(raw.get("note", "")),
            source=str(raw.get("source", "")), created_at=str(raw.get("created_at", "")),
            remind_at=str(raw.get("remind_at", "")),
        )

    @property
    def due_dt(self) -> datetime | None:
        if not self.due_date:
            return None
        try:
            t = datetime.strptime(self.due_time or "18:00", "%H:%M").time()
            return datetime.combine(date.fromisoformat(self.due_date), t)
        except ValueError:
            return None

    @property
    def scheduled(self) -> bool:
        return bool(self.scheduled_start and self.scheduled_end)

    @property
    def start_dt(self) -> datetime | None:
        return _dt(self.scheduled_start) if self.scheduled_start else None

    @property
    def end_dt(self) -> datetime | None:
        return _dt(self.scheduled_end) if self.scheduled_end else None

    @property
    def overdue(self) -> bool:
        due = self.due_dt
        return self.status != "完成" and due is not None and due < datetime.now()

    def display_time(self) -> str:
        if self.scheduled:
            s, e = self.start_dt, self.end_dt
            if s and e and s.date() == e.date():
                return f"{s:%H:%M}–{e:%H:%M}"
            return f"{_show_dt(self.scheduled_start)}–{_show_dt(self.scheduled_end)}"
        return "未排"


def _dt(value: str) -> datetime:
    return datetime.strptime(value.strip(), "%Y-%m-%d %H:%M")


def _show_dt(value: str) -> str:
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M").strftime("%m-%d %H:%M")
    except ValueError:
        return value


# ------------------------------------------------------------------ 存储

class PersonalStore:
    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "personal.json"

    def load(self) -> dict:
        db.ensure_imported(self.data_dir)
        raw = db.load_personal(self.data_dir)
        if not raw.get("profile"):
            raw["profile"] = dict(DEFAULT_PROFILE)
        for k, v in DEFAULT_PROFILE.items():
            raw["profile"].setdefault(k, v)
        raw.setdefault("tasks", [])
        raw.setdefault("history", [])
        raw.setdefault("last_snapshot", None)
        return raw

    def save(self, data: dict) -> None:
        db.save_personal(self.data_dir, data, mirror=True)

    def tasks(self) -> list[Task]:
        return [Task.from_dict(x) for x in self.load().get("tasks", [])]

    def profile(self) -> dict:
        return self.load().get("profile", dict(DEFAULT_PROFILE))

    def save_tasks(self, tasks: list[Task]) -> None:
        data = self.load()
        data["tasks"] = [t.as_dict() for t in tasks]
        self.save(data)

    def save_profile(self, profile: dict) -> None:
        data = self.load()
        data["profile"] = profile
        self.save(data)

    def log(self, action: str, detail: str = "") -> None:
        data = self.load()
        hist = data.get("history", [])
        hist.append({"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "action": action, "detail": detail})
        data["history"] = hist[-80:]
        self.save(data)

    def push_undo(self, tasks: list[Task], action: str = "修改") -> None:
        data = self.load()
        data["last_snapshot"] = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "action": action,
            "tasks": [t.as_dict() for t in tasks],
        }
        data["history"].append({"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "action": action, "detail": ""})
        data["history"] = data["history"][-80:]
        self.save(data)

    def apply_tasks(self, new_tasks: list[Task], action: str) -> None:
        old = self.tasks()
        self.push_undo(old, action)
        data = self.load()
        data["tasks"] = [t.as_dict() for t in new_tasks]
        self.save(data)

    def undo(self) -> bool:
        data = self.load()
        snap = data.get("last_snapshot")
        if not snap:
            return False
        data["tasks"] = snap.get("tasks", [])
        data["last_snapshot"] = None
        data.setdefault("history", []).append({
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "action": "撤销", "detail": f"撤销：{snap.get('action', '')}",
        })
        self.save(data)
        return True

    # ---- 材料清单 ----

    def set_checklist(self, task_id: str, index: int, done: bool) -> None:
        tasks = self.tasks()
        for t in tasks:
            if t.id == task_id and 0 <= index < len(t.checklist):
                t.checklist[index]["done"] = done
        self.save_tasks(tasks)

    def add_checklist_item(self, task_id: str, text: str) -> None:
        tasks = self.tasks()
        for t in tasks:
            if t.id == task_id and text.strip():
                t.checklist.append({"text": text.strip(), "done": False})
        self.save_tasks(tasks)

    def remove_checklist_item(self, task_id: str, index: int) -> None:
        tasks = self.tasks()
        for t in tasks:
            if t.id == task_id and 0 <= index < len(t.checklist):
                t.checklist.pop(index)
        self.save_tasks(tasks)


# ------------------------------------------------------------------ 自然语言解析

def _split_clauses(text: str) -> list[str]:
    text = text.replace("，并", "；").replace("，然后", "；").replace("，再", "；")
    parts = [p.strip() for p in re.split(r"[；;\n]|(?<=[。])", text) if p.strip()]
    if len(parts) == 1:
        parts = [p.strip() for p in re.split(r"[，,]", text) if p.strip()]
    return parts


def _add_weekday(base: date, target: int, next_week: bool = False, current_week: bool = False) -> date:
    monday = base - timedelta(days=base.weekday())
    if next_week:
        monday += timedelta(days=7)
    elif current_week:
        pass
    else:
        # 单独的“周五/星期三”：取今天起最近的那个
        delta = (target - base.weekday()) % 7
        return base + timedelta(days=delta)
    return monday + timedelta(days=target)


def _extract_deadline(text: str, today: date) -> tuple[date | None, str | None, str, bool]:
    """返回 (日期, 时间, 清洗后的文本, 是否显式给出了时间)。"""
    due_date: date | None = None
    due_time: str | None = None
    has_time = False
    s = text

    patterns = [
        (r"(下下|下|这|本)?(?:周|星期)([一二三四五六日天])", True),
        (r"(\d{1,2})月(\d{1,2})[日号]", False),
        (r"(今天|明天|后天|大后天)", False),
        (r"(\d+)\s*天后", False),
    ]
    for pat, is_week in patterns:
        m = re.search(pat, s)
        if not m:
            continue
        if is_week:
            prefix, wd = m.group(1) or "", CN_WEEK[m.group(2)]
            if prefix == "下":
                due_date = _add_weekday(today, wd, next_week=True)
            elif prefix == "下下":
                due_date = _add_weekday(today, wd, next_week=True) + timedelta(days=7)
            elif prefix in ("这", "本"):
                due_date = _add_weekday(today, wd, current_week=True)
            else:
                due_date = _add_weekday(today, wd)
        elif "月" in pat:
            month, day = int(m.group(1)), int(m.group(2))
            try:
                due_date = date(today.year, month, day)
                if due_date < today - timedelta(days=180):
                    due_date = date(today.year + 1, month, day)
            except ValueError:
                due_date = None
        elif "天后" in pat:
            try:
                due_date = today + timedelta(days=int(m.group(1)))
            except ValueError:
                pass
        else:
            delta = {"今天": 0, "明天": 1, "后天": 2, "大后天": 3}[m.group(1)]
            due_date = today + timedelta(days=delta)
        # 把时间短语连同“前/之前”从文本里去掉
        start, end = m.span()
        tail = s[end:]
        tail = re.sub(r"^\s*(?:之前|前)", "", tail)
        s = s[:start] + tail
        break

    tm = re.search(r"(上午|下午|晚上|中午)?\s*(\d{1,2})\s*(?::(\d{2})|点(半)?)", s)
    if tm:
        period = tm.group(1) or ""
        hour = int(tm.group(2))
        minute = int(tm.group(3)) if tm.group(3) else (30 if tm.group(4) else 0)
        if minute > 59:
            minute = 0
        if period in ("下午", "晚上") and hour < 12:
            hour += 12
        elif period == "中午" and hour < 11:
            hour += 12
        elif not period and hour <= 6:
            hour += 12
        if 0 <= hour <= 23:
            due_time = f"{hour:02d}:{minute:02d}"
            has_time = True
            s = s[:tm.start()] + s[tm.end():]
    return due_date, due_time, re.sub(r"\s+", " ", s).strip(" ，,。；;"), has_time


def _category(text: str) -> str:
    for key in ("报销", "论文", "会议", "出行", "账单", "邮件", "购物"):
        if key in text:
            return key
    return "个人"


def _priority(text: str) -> int:
    if any(k in text for k in ("紧急", "马上", "立刻", "重要", "优先")):
        return 2
    if any(k in text for k in ("不急", "有空", "随便")):
        return 0
    return 1


def _people(text: str) -> str:
    m = re.search(r"(?:发给|给|通知|联系|找)([\u4e00-\u9fa5A-Za-z0-9]{1,12})", text)
    if not m:
        return ""
    value = m.group(1)
    for stop in ("之前", "前", "并", "然后", "提醒"):
        value = value.split(stop)[0]
    return value


def _location(text: str) -> str:
    m = re.search(r"地点[:：]\s*([^，。；;]+)", text)
    if m:
        return m.group(1).strip()
    m = re.search(r"在([\u4e00-\u9fa5A-Za-z0-9]{2,12}?)(?:开会|见面|讨论|进行|准备|提交|处理|$)", text)
    return m.group(1).strip() if m else ""


def parse_instruction(text: str, today: date | None = None) -> list[Task]:
    """把一句跨事项指令解析成若干结构化任务。"""
    today = today or date.today()
    tasks: list[Task] = []
    prev_id = ""
    for raw_clause in _split_clauses(text):
        clause = raw_clause.strip()
        if not clause:
            continue
        depends_prev = bool(re.match(r"^(再|然后|最后|接着|之后|完成后)", clause))
        clause = re.sub(r"^(?:请|帮我|记得|提醒我|提醒)\s*", "", clause).strip()
        clause = re.sub(r"^(再|然后|最后|接着|之后|完成后)\s*", "", clause).strip()
        if not clause:
            continue
        due_date, due_time, cleaned, has_time = _extract_deadline(clause, today)
        kind = "提醒" if re.search(r"(提醒|记得|通知我)", clause) or kind_is_reminder(clause) else "任务"
        if re.search(r"(开会|会议|见面|讨论|面谈|约见|开会讨论|评审|面试)", clause):
            kind = "事件"
        title = cleaned
        title = re.sub(r"^(?:在|于)\s*", "", title)
        title = re.sub(r"^(?:提醒我|提醒|记得)", "", title).strip()
        title = re.sub(r"(?:之前|前)$", "", title).strip(" ，,。；;")
        if not title:
            title = clause
        category = _category(clause)
        persons = _people(clause)
        location = _location(clause)
        checklist = [{"text": x, "done": False} for x in CHECKLISTS.get(category, [])]
        duration = 30
        if kind == "事件":
            duration = 60
        m = re.search(r"(\d+)\s*(小时|分钟)", clause)
        if m:
            duration = max(5, int(m.group(1)) * (60 if m.group(2) == "小时" else 1))
        if kind == "提醒":
            due_time = due_time or "09:00"
        elif kind == "任务":
            due_time = due_time or "18:00"
        else:
            due_time = due_time or ""
        if not due_date:
            due_date = today + timedelta(days=1)
        task = Task(
            id=_new_id(), title=title, kind=kind, category=category,
            due_date=due_date.isoformat(), due_time=due_time,
            duration_min=duration, priority=_priority(clause), status="待办",
            location=location, people=persons, checklist=checklist,
            note=f"来源：{raw_clause.strip()}", source=raw_clause.strip(),
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
            remind_at=f"{due_date.isoformat()} {due_time or '09:00'}",
        )
        if kind == "事件" and has_time:
            start = datetime.combine(due_date, datetime.strptime(due_time, "%H:%M").time())
            task.scheduled_start = start.strftime("%Y-%m-%d %H:%M")
            task.scheduled_end = (start + timedelta(minutes=duration)).strftime("%Y-%m-%d %H:%M")
        if depends_prev and prev_id:
            task.dependencies.append(prev_id)
        tasks.append(task)
        prev_id = task.id
    return tasks


def kind_is_reminder(text: str) -> bool:
    return bool(re.search(r"提醒", text))


def parse_reschedule_command(text: str, today: date | None = None) -> dict | None:
    """识别“延期到后天 3 点 / 改到周五下午 2 点”这类自然语言改期指令。"""
    today = today or date.today()
    m = re.search(r"(延期|推迟|延后|改到|推到|挪到|顺延到|调到)\s*(?:到\s*)?(.+)$", text)
    if not m:
        return None
    tail = m.group(2).strip()
    due_date, due_time, _cleaned, _has = _extract_deadline(tail, today)
    if not due_date or not due_time:
        return None
    return {"date": due_date, "time": due_time, "verb": m.group(1), "tail": tail}


def plan_move_task(
    store: PersonalStore,
    task_id: str,
    target: datetime,
    schedule: Schedule,
    agenda_items: list[agenda.AgendaItem],
) -> dict:
    """把某个任务直接改到指定日期时间，返回计划与冲突；不写入数据。"""
    tasks = copy.deepcopy(store.tasks())
    task = next((t for t in tasks if t.id == task_id), None)
    if task is None:
        return {"error": "没有这个任务", "tasks": tasks, "conflicts": [], "diffs": []}
    old = task.scheduled_start or "未排"
    new_end = target + timedelta(minutes=max(5, task.duration_min))
    busy = _busy_by_day(schedule, agenda_items, [t for t in tasks if t.id != task.id])
    conflicts = [label for b_start, b_end, label in busy.get(target.date(), [])
                 if target < b_end and b_start < new_end]
    task.scheduled_start = target.strftime("%Y-%m-%d %H:%M")
    task.scheduled_end = new_end.strftime("%Y-%m-%d %H:%M")
    task.due_date = target.date().isoformat()
    task.due_time = target.strftime("%H:%M")
    task.status = "已排"
    return {
        "error": "",
        "tasks": tasks,
        "conflicts": conflicts,
        "diffs": [f"{task.title}：{old} → {task.scheduled_start}–{task.scheduled_end[11:]}"],
        "task": task,
    }


def parse_instruction_model(
    text: str,
    today: date | None,
    base_url: str,
    api_key: str,
    model: str,
    timeout: float = 60.0,
) -> list[Task]:
    """用大模型把自然语言拆成结构化任务（OpenAI 兼容 /chat/completions）。"""
    today = today or date.today()
    system = (
        "你是个人事务助理。把用户的一句话拆成若干任务，只输出 JSON，不要解释。"
        "格式：{\"tasks\":[{\"title\":\"\",\"kind\":\"任务|提醒|事件\",\"category\":\"个人|报销|论文|会议|出行|账单|邮件|购物\","
        "\"due_date\":\"YYYY-MM-DD\",\"due_time\":\"HH:MM\",\"duration_min\":30,\"priority\":0|1|2,"
        "\"location\":\"\",\"people\":\"\",\"dependencies\":[0],\"checklist\":[\"材料1\"]}]}。"
        "dependencies 是被依赖任务在本数组里的下标（从 0 开始）。"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": f"今天是 {today.isoformat()}。指令：{text}"},
        ],
        "temperature": 0.1,
    }
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = data["choices"][0]["message"].get("content") or ""
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\\s*|\\s*```$", "", content, flags=re.S)
    try:
        raw = json.loads(content)
    except json.JSONDecodeError:
        start, end = content.find("{"), content.rfind("}")
        raw = json.loads(content[start:end + 1]) if start >= 0 and end > start else {}
    entries = raw.get("tasks") if isinstance(raw, dict) else raw
    if not isinstance(entries, list) or not entries:
        raise ValueError("模型没有返回任务")
    tasks: list[Task] = []
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            continue
        due_s = str(e.get("due_date") or (today + timedelta(days=1)).isoformat())
        try:
            due_d = date.fromisoformat(due_s)
        except ValueError:
            due_d = today + timedelta(days=1)
        kind = str(e.get("kind") or "任务")
        if kind not in ("任务", "提醒", "事件"):
            kind = "任务"
        due_time = str(e.get("due_time") or ("09:00" if kind == "提醒" else ("18:00" if kind == "任务" else "")))
        category = str(e.get("category") or _category(str(e.get("title", ""))))
        checklist_raw = e.get("checklist")
        if isinstance(checklist_raw, list) and checklist_raw:
            checklist = [{"text": str(x), "done": False} for x in checklist_raw]
        else:
            checklist = default_checklists_for(category)
        try:
            duration = max(5, int(e.get("duration_min", 30)))
            priority = min(2, max(0, int(e.get("priority", 1))))
        except (TypeError, ValueError):
            duration, priority = 30, 1
        task = Task(
            id=_new_id(), title=str(e.get("title") or text)[:120], kind=kind, category=category,
            due_date=due_d.isoformat(), due_time=due_time, duration_min=duration,
            priority=priority, status="待办", location=str(e.get("location") or ""),
            people=str(e.get("people") or ""), checklist=checklist,
            note=str(e.get("note") or ""), source=text,
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
            remind_at=f"{due_d.isoformat()} {due_time or '09:00'}",
        )
        if kind == "事件" and due_time:
            try:
                start = datetime.combine(due_d, datetime.strptime(due_time, "%H:%M").time())
                task.scheduled_start = start.strftime("%Y-%m-%d %H:%M")
                task.scheduled_end = (start + timedelta(minutes=duration)).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                pass
        tasks.append((task, e.get("dependencies") or []))
    if not tasks:
        raise ValueError("模型没有返回有效任务")
    for i, (task, deps) in enumerate(tasks):
        for idx in deps:
            try:
                j = int(idx)
                if 0 <= j < len(tasks) and j != i:
                    task.dependencies.append(tasks[j][0].id)
            except (TypeError, ValueError):
                pass
    return [t for t, _ in tasks]


# ------------------------------------------------------------------ 排程

def _hm(value: str, fallback: time) -> time:
    try:
        return datetime.strptime(value, "%H:%M").time()
    except Exception:
        return fallback


def _day_window(day: date, profile: dict) -> tuple[datetime, datetime]:
    start = datetime.combine(day, _hm(profile.get("work_start", "09:00"), time(9, 0)))
    end = datetime.combine(day, _hm(profile.get("work_end", "18:00"), time(18, 0)))
    return start, end


def _lunch(day: date, profile: dict) -> tuple[datetime, datetime]:
    return (datetime.combine(day, _hm(profile.get("lunch_start", "12:00"), time(12, 0))),
            datetime.combine(day, _hm(profile.get("lunch_end", "13:00"), time(13, 0))))


def _preferred(profile: dict) -> list[tuple[time, time]]:
    out = []
    for span in profile.get("preferred_hours", []):
        try:
            a, b = span.split("-")
            out.append((datetime.strptime(a, "%H:%M").time(), datetime.strptime(b, "%H:%M").time()))
        except Exception:
            pass
    return out


def _overlap(a_start: datetime, a_end: datetime, b: tuple[datetime, datetime]) -> bool:
    return a_start < b[1] and b[0] < a_end


def _busy_by_day(schedule: Schedule, agenda_items: list[agenda.AgendaItem], tasks: list[Task]) -> dict[date, list[tuple[datetime, datetime, str]]]:
    out: dict[date, list[tuple[datetime, datetime, str]]] = {}

    def add(start: datetime, end: datetime, label: str) -> None:
        out.setdefault(start.date(), []).append((start, end, label))

    for day in schedule.days:
        for slot in day.slots:
            add(slot.start, slot.end, f"拍摄 {slot.shot.id}")
    for item in agenda_items:
        if item.done:
            continue
        try:
            add(datetime.strptime(f"{item.date} {item.start}", "%Y-%m-%d %H:%M"),
                datetime.strptime(f"{item.date} {item.end}", "%Y-%m-%d %H:%M"), f"日程 {item.title}")
        except ValueError:
            pass
    for t in tasks:
        if t.scheduled and t.status != "完成":
            try:
                add(_dt(t.scheduled_start), _dt(t.scheduled_end), f"任务 {t.title}")
            except ValueError:
                pass
    return out


def _is_rest(day: date, profile: dict) -> bool:
    return WEEKDAY_CN[day.weekday()] in set(profile.get("rest_days", []))


def _candidate_slots(task: Task, today: date, profile: dict, busy: dict[date, list[tuple[datetime, datetime, str]]], dep_end: datetime | None) -> list[tuple[datetime, datetime]]:
    due = task.due_dt or datetime.combine(today + timedelta(days=7), time(18, 0))
    if task.due_date:
        try:
            end_day = date.fromisoformat(task.due_date)
        except ValueError:
            end_day = today + timedelta(days=7)
    else:
        end_day = today + timedelta(days=7)
    start_day = today if end_day < today else today
    if end_day < start_day:
        end_day = start_day
    preferred = _preferred(profile)
    buffer = timedelta(minutes=int(profile.get("buffer_min", 10)))
    commute = timedelta(minutes=int(profile.get("commute_min", 0)))
    duration = timedelta(minutes=max(5, task.duration_min))
    candidates: list[tuple[datetime, datetime]] = []
    day = start_day
    while day <= end_day:
        if _is_rest(day, profile):
            day += timedelta(days=1)
            continue
        try:
            work_start, work_end = _day_window(day, profile)
            lunch_start, lunch_end = _lunch(day, profile)
        except Exception:
            day += timedelta(days=1)
            continue
        cursor = work_start + commute
        step = timedelta(minutes=15)
        while cursor + duration <= work_end:
            s = cursor
            e = cursor + duration
            # 不跨午休
            if s < lunch_end and e > lunch_start:
                cursor = lunch_end
                continue
            if task.kind == "事件" and task.due_time:
                # 有明确时间的事件优先落在该时间
                target = datetime.combine(day, _hm(task.due_time, time(9, 0)))
                if not (target <= s < target + timedelta(minutes=15)):
                    cursor += step
                    continue
            if task.due_dt and e > due:
                break
            if dep_end is not None and s < dep_end + buffer + commute:
                cursor = dep_end + buffer + commute
                continue
            conflict = any(s < b_end and b_start < e for b_start, b_end, _label in busy.get(day, []))
            if not conflict:
                candidates.append((s, e))
            cursor += step
        day += timedelta(days=1)
    def score(item: tuple[datetime, datetime]):
        s, _ = item
        pref_hit = any(a <= s.time() < b for a, b in preferred)
        return (0 if pref_hit else 1, s)
    candidates.sort(key=score)
    return candidates


def plan_schedule(
    store: PersonalStore,
    schedule: Schedule,
    agenda_items: list[agenda.AgendaItem],
    today: date | None = None,
    horizon_days: int = 14,
    tasks_override: list[Task] | None = None,
) -> dict:
    """对未排任务做 CSP/回溯搜索，返回计划、未排、差异。不会改动数据。"""
    today = today or date.today()
    profile = store.profile()
    tasks = copy.deepcopy(tasks_override if tasks_override is not None else store.tasks())
    base_busy = _busy_by_day(schedule, agenda_items, [t for t in tasks if t.scheduled])
    pending = [t for t in tasks if t.status != "完成" and t.kind != "提醒" and not t.scheduled]
    # 依赖优先，再按截止/优先级
    pending.sort(key=lambda t: (t.due_date or "9999", -t.priority, len(t.dependencies)))

    assignment: dict[str, tuple[datetime, datetime] | None] = {}
    dynamic_busy = {d: list(v) for d, v in base_busy.items()}
    nodes = 0
    max_nodes = 3000
    order = pending

    def slots_for(task: Task) -> list[tuple[datetime, datetime]]:
        dep_end = None
        for d in task.dependencies:
            if d in assignment:
                pair = assignment[d]
                if pair is None:
                    return []
                dep_end = max(dep_end or pair[1], pair[1])
        return _candidate_slots(task, today, profile, dynamic_busy, dep_end)

    # 回溯搜索：每层选择一个任务；优先选候选最少的（MRV）
    remaining = list(order)

    def backtrack(rem: list[Task]) -> bool:
        nonlocal nodes
        nodes += 1
        if nodes > max_nodes or not rem:
            return True
        # 选择一个候选最少的可放置任务
        best_task = None
        best_slots = None
        for t in rem:
            slots = slots_for(t)
            if best_slots is None or len(slots) < len(best_slots):
                best_task, best_slots = t, slots
                if len(slots) == 0:
                    break
        if best_task is None or not best_slots:
            if not rem:
                return True
            # 当前排不进的任务标记未排，继续尝试其余
            t = best_task or rem[0]
            assignment[t.id] = None
            return backtrack([x for x in rem if x.id != t.id])
        t = best_task
        for s, e in best_slots:
            assignment[t.id] = (s, e)
            dynamic_busy.setdefault(s.date(), []).append((s, e, f"任务 {t.title}"))
            if backtrack([x for x in rem if x.id != t.id]):
                return True
            dynamic_busy[s.date()].remove((s, e, f"任务 {t.title}"))
        assignment[t.id] = None
        return backtrack([x for x in rem if x.id != t.id])

    try:
        backtrack(remaining)
    except RecursionError:
        pass

    before = {t.id: (t.scheduled_start, t.scheduled_end) for t in tasks}
    placed = 0
    for t in tasks:
        if t.kind == "提醒" or t.status == "完成":
            continue
        if t.id in assignment:
            pair = assignment[t.id]
            if pair is None:
                t.scheduled_start = t.scheduled_end = ""
                t.status = "待办"
            else:
                t.scheduled_start = pair[0].strftime("%Y-%m-%d %H:%M")
                t.scheduled_end = pair[1].strftime("%Y-%m-%d %H:%M")
                t.status = "已排"
                placed += 1
    diffs: list[str] = []
    for t in tasks:
        old = before.get(t.id, ("", ""))
        if (t.scheduled_start, t.scheduled_end) != old:
            if t.scheduled_start:
                diffs.append(f"{t.title}：{t.scheduled_start}–{t.scheduled_end}")
            else:
                diffs.append(f"{t.title}：未排（找不到合适的空档）")
    return {"tasks": tasks, "placed": placed, "diffs": diffs, "nodes": nodes,
            "unscheduled": [t.title for t in tasks if t.kind != "提醒" and t.status == "待办"]}


def plan_delay(store: PersonalStore, schedule: Schedule, agenda_items: list[agenda.AgendaItem], minutes: int = 30, today: date | None = None) -> dict:
    """滚动重排：把今天已排的任务整体后移，越界的交给 CSP 重排。"""
    today = today or date.today()
    tasks = copy.deepcopy(store.tasks())
    profile = store.profile()
    base_busy = _busy_by_day(schedule, agenda_items, [])
    # 先只按“拍摄 + 日程”的固定占用判断，任务之间按时间顺序依次顺延
    todays = sorted(
        [t for t in tasks if t.scheduled and t.start_dt and t.end_dt and t.start_dt.date() == today],
        key=lambda t: (t.scheduled_start, t.title),
    )
    work_start, work_end = _day_window(today, profile)
    changed = []
    cursor_end: datetime | None = None
    for t in todays:
        s, e = t.start_dt, t.end_dt
        ns = s + timedelta(minutes=minutes)
        if cursor_end is not None and ns < cursor_end:
            ns = cursor_end
        ne = ns + (e - s)
        conflict = any(ns < b_end and b_start < ne for b_start, b_end, _l in base_busy.get(today, []))
        if ne <= work_end and not conflict:
            t.scheduled_start = ns.strftime("%Y-%m-%d %H:%M")
            t.scheduled_end = ne.strftime("%Y-%m-%d %H:%M")
            cursor_end = ne
            changed.append(f"{t.title}：延后 {minutes} 分钟 → {t.scheduled_start[11:]}–{t.scheduled_end[11:]}")
        else:
            t.scheduled_start = t.scheduled_end = ""
            t.status = "待办"
            changed.append(f"{t.title}：今天放不下，交给重新排程")
    # 用 CSP 重新排被清空的任务，同时保留已顺延的
    result = plan_schedule(store, schedule, agenda_items, today, tasks_override=tasks)
    return {"tasks": result["tasks"], "diffs": changed + result["diffs"], "placed": result["placed"],
            "unscheduled": result["unscheduled"]}


# ------------------------------------------------------------------ 提醒/冲突

def _reminder_line(t: Task, due: date, due_time: str, today: date) -> str:
    delta = (due - today).days
    if delta < 0:
        return f"已逾期：{t.title}（{t.due_date}）"
    if delta == 0:
        return f"今天：{t.due_date} {due_time}　{t.title}"
    if delta == 1:
        return f"1 天后：{t.due_date} {due_time}　{t.title}"
    return f"{delta} 天后：{t.due_date} {due_time}　{t.title}"


def _reminder_time(t: Task) -> datetime | None:
    if t.remind_at:
        try:
            return datetime.strptime(t.remind_at.strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            pass
    return t.due_dt


def upcoming_reminders(store: PersonalStore, today: date | None = None) -> list[str]:
    """Return pending reminders sorted by deadline: overdue → today → tomorrow → later."""
    today = today or date.today()
    rows: list[tuple[date, str, Task]] = []
    for t in store.tasks():
        if t.status == "完成":
            continue
        if t.kind == "提醒" or t.due_date:
            try:
                due = date.fromisoformat(t.due_date)
            except ValueError:
                continue
            due_time = t.due_time or ("09:00" if t.kind == "提醒" else "18:00")
            rows.append((due, due_time, t))
    rows.sort(key=lambda x: (x[0], x[1], x[2].title))
    return [_reminder_line(t, due, due_time, today) for due, due_time, t in rows]


def reminder_due_now(store: PersonalStore, now: datetime | None = None) -> list[str]:
    """Reminder popup messages whose custom remind_at has arrived."""
    now = now or datetime.now()
    today = now.date()
    rows: list[tuple[datetime, date, str, Task]] = []
    for t in store.tasks():
        if t.status == "完成":
            continue
        if t.kind != "提醒" and not t.due_date:
            continue
        try:
            due = date.fromisoformat(t.due_date)
        except ValueError:
            continue
        due_time = t.due_time or ("09:00" if t.kind == "提醒" else "18:00")
        remind = _reminder_time(t)
        if remind is None or remind > now:
            continue
        rows.append((remind, due, due_time, t))
    rows.sort(key=lambda x: (x[0], x[3].title))
    return [_reminder_line(t, due, due_time, today) for _, due, due_time, t in rows]


def conflicts_now(store: PersonalStore, schedule: Schedule, agenda_items: list[agenda.AgendaItem], today: date | None = None) -> list[str]:
    today = today or date.today()
    out: list[str] = []
    tasks = store.tasks()
    # 任务自身的排期与拍摄/日程冲突
    for offset in (-1, 0, 1):
        day = (today + timedelta(days=offset)).isoformat()
        msgs, _ = agenda.find_conflicts(agenda_items, day, schedule, None)
        out.extend(msgs)
    for t in tasks:
        if not t.scheduled or t.status == "完成":
            continue
        s, e = t.start_dt, t.end_dt
        if not s or not e:
            continue
        for b_start, b_end, label in _busy_by_day(schedule, agenda_items, [x for x in tasks if x.id != t.id]).get(s.date(), []):
            if s < b_end and b_start < e:
                out.append(f"任务「{t.title}」与 {label} 时间冲突")
    return sorted(set(out))


def default_checklists_for(category: str) -> list[dict]:
    return [{"text": x, "done": False} for x in CHECKLISTS.get(category, [])]
