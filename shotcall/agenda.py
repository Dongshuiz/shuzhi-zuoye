"""编导个人日程：把每天的个人安排和拍摄通告放在同一条时间线上。

与拍摄排程的关系
----------------
* 拍摄通告来自 scheduler 的 Schedule，是只读的“固定占用”；
* 本模块管理个人事项（会议/审片/写作/休息/提醒等），可增删改、标记完成；
* 两者重叠时给出冲突提示，但不自动改动拍摄排程。

数据存在 data/agenda.json（随项目库一起备份/切换）。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .models import Preferences, Schedule
from . import db

CATEGORIES = ["拍摄", "会议", "审片", "写作", "休息", "提醒", "个人"]
PRIORITIES = {0: "低", 1: "中", 2: "高"}


@dataclass
class AgendaItem:
    id: str
    title: str
    date: str                 # YYYY-MM-DD
    start: str                # HH:MM
    end: str                  # HH:MM
    category: str = "个人"
    priority: int = 1
    location: str = ""
    note: str = ""
    done: bool = False
    tags: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "id": self.id, "title": self.title, "date": self.date,
            "start": self.start, "end": self.end, "category": self.category,
            "priority": self.priority, "location": self.location,
            "note": self.note, "done": self.done, "tags": self.tags,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "AgendaItem":
        return cls(
            id=str(raw.get("id") or uuid.uuid4().hex[:10]),
            title=str(raw.get("title", "未命名")),
            date=str(raw.get("date", "")),
            start=str(raw.get("start", "09:00")),
            end=str(raw.get("end", "10:00")),
            category=str(raw.get("category", "个人")),
            priority=int(raw.get("priority", 1)),
            location=str(raw.get("location", "")),
            note=str(raw.get("note", "")),
            done=bool(raw.get("done", False)),
            tags=list(raw.get("tags", [])),
        )

    @property
    def start_dt(self) -> datetime:
        return datetime.strptime(f"{self.date} {self.start}", "%Y-%m-%d %H:%M")

    @property
    def end_dt(self) -> datetime:
        return datetime.strptime(f"{self.date} {self.end}", "%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ 读写

def _path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "agenda.json"


def load_items(data_dir: str | Path) -> list[AgendaItem]:
    db.ensure_imported(data_dir)
    return [AgendaItem.from_dict(x) for x in db.load_agenda_items(data_dir)]


def save_items(data_dir: str | Path, items: list[AgendaItem]) -> None:
    db.save_agenda_items(data_dir, [x.as_dict() for x in items], mirror=True)


def new_id() -> str:
    return "ag-" + uuid.uuid4().hex[:10]


# ------------------------------------------------------------------ 查询

def items_on(items: list[AgendaItem], day: str) -> list[AgendaItem]:
    return sorted((x for x in items if x.date == day), key=lambda x: (x.start, x.title))


def parse_day(value: str) -> date:
    return date.fromisoformat(value.strip())


def valid_times(start: str, end: str) -> bool:
    try:
        s = datetime.strptime(start, "%H:%M")
        e = datetime.strptime(end, "%H:%M")
        return s < e
    except ValueError:
        return False


def overlap(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


# ------------------------------------------------------------------ 冲突

def find_conflicts(
    items: list[AgendaItem],
    day: str,
    schedule: Schedule,
    prefs: Preferences | None = None,
) -> tuple[list[str], set[str]]:
    """检查个人事项之间、以及与拍摄通告之间的时间重叠。

    返回 (提示消息, 冲突的 agenda item id 集合)。
    """
    messages: list[str] = []
    conflicted: set[str] = set()
    active = [x for x in items_on(items, day) if not x.done]
    for item in active:
        if not valid_times(item.start, item.end):
            messages.append(f"{item.title}：开始/结束时间无效")
            conflicted.add(item.id)

    # 个人事项两两重叠
    for i, a in enumerate(active):
        for b in active[i + 1:]:
            try:
                if overlap(a.start_dt, a.end_dt, b.start_dt, b.end_dt):
                    messages.append(f"{a.start}–{a.end}「{a.title}」与 {b.start}–{b.end}「{b.title}」重叠")
                    conflicted.update({a.id, b.id})
            except ValueError:
                continue

    # 与当天拍摄通告重叠
    shoot_day = next((d for d in schedule.days if d.date.isoformat() == day), None)
    if shoot_day:
        for item in active:
            try:
                for slot in shoot_day.slots:
                    if overlap(item.start_dt, item.end_dt, slot.start, slot.end):
                        messages.append(
                            f"「{item.title}」{item.start}–{item.end} 与拍摄 {slot.shot.id} "
                            f"{slot.start:%H:%M}–{slot.end:%H:%M} 冲突"
                        )
                        conflicted.add(item.id)
                        break
            except ValueError:
                continue

    if prefs and day in prefs.rest_days and active:
        messages.append(f"{day} 是设定的休息日，当天有 {len(active)} 项个人安排")
    return messages, conflicted


def day_state_label(items: list[AgendaItem], day: str) -> str:
    day_items = items_on(items, day)
    if not day_items:
        return ""
    done = sum(1 for x in day_items if x.done)
    return f"{len(day_items)} 项" + (f"（完成 {done}）" if done else "")
