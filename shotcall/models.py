"""核心数据模型：场、镜、资源档期、约束偏好。

设计要点
--------
* 所有时间统一用 datetime（本地时区，naive），序列化用 ISO 字符串。
* 资源（场地 / 演员 / 道具 / 器材）共用一种档期表达：若干可用时间窗。
  没有档期记录 = 全程可用；有记录 = 只有窗内可用。
* 镜头（sh），不是场（scene），是排程的最小单位：一个镜头要同时占用
  场地、演员、道具、器材，并带有景别 / 手法 / 时长 / 光照要求。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable


# ---------------------------------------------------------------- 时间工具

ISO_MIN = "%Y-%m-%dT%H:%M"


def parse_dt(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


def fmt_dt(value: datetime) -> str:
    return value.strftime(ISO_MIN)


def parse_date(value: str | date) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def at(day: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime.combine(day, time(h, m))


# ---------------------------------------------------------------- 基础对象


@dataclass(frozen=True)
class Window:
    """一段可用时间。"""

    start: datetime
    end: datetime
    note: str = ""

    def contains(self, start: datetime, end: datetime) -> bool:
        return self.start <= start and end <= self.end

    def overlaps(self, other: "Window") -> bool:
        return self.start < other.end and other.start < self.end

    def clip(self, start: datetime, end: datetime) -> tuple[datetime, datetime] | None:
        lo, hi = max(self.start, start), min(self.end, end)
        return (lo, hi) if lo < hi else None


@dataclass
class Resource:
    """场地 / 演员 / 道具 / 器材。"""

    id: str
    kind: str  # location | cast | prop | equipment
    name: str
    windows: list[Window] = field(default_factory=list)
    blackouts: list[Window] = field(default_factory=list)
    commute_min: int = 0       # 仅场地有意义：转场耗时
    daily_max_min: int = 0     # 0 = 不限；演员每天最多工作分钟数
    needs_setup_min: int = 15  # 仅器材：装卸耗时
    note: str = ""

    def available(self, start: datetime, end: datetime) -> bool:
        if any(b.start < end and start < b.end for b in self.blackouts):
            return False
        if not self.windows:
            return True
        return any(w.contains(start, end) for w in self.windows)

    def free_windows(self, day: date) -> list[tuple[datetime, datetime]]:
        """某一天的可用区间（无档期记录则全天），并扣除禁排时段。"""
        if not self.windows:
            base = [(datetime.combine(day, time(0, 0)), datetime.combine(day, time(23, 59)))]
        else:
            base = []
            for w in self.windows:
                lo = datetime.combine(day, time(0, 0))
                hi = datetime.combine(day, time(23, 59))
                clipped = w.clip(lo, hi)
                if clipped:
                    base.append(clipped)
        for b in self.blackouts:
            lo = datetime.combine(day, time(0, 0))
            hi = datetime.combine(day, time(23, 59))
            clipped = b.clip(lo, hi)
            if not clipped:
                continue
            cut_lo, cut_hi = clipped
            next_base = []
            for lo, hi in base:
                if cut_hi <= lo or hi <= cut_lo:
                    next_base.append((lo, hi))
                    continue
                if lo < cut_lo:
                    next_base.append((lo, cut_lo))
                if cut_hi < hi:
                    next_base.append((cut_hi, hi))
            base = next_base
        return sorted(base)


@dataclass
class Shot:
    """分镜头脚本里的一镜。"""

    id: str                    # “1-2” 表示第 1 场第 2 镜
    scene: str                 # 场次编号，如 “1”
    desc: str                  # 画面内容
    size: str                  # 景别：远景/全景/中景/近景/特写
    technique: str             # 拍摄手法：固定/手持/滑轨/摇臂/航拍/威亚...
    movement: str = ""         # 运镜描述
    duration_min: int = 20     # 含布置的预计耗时
    cast: list[str] = field(default_factory=list)
    props: list[str] = field(default_factory=list)
    equipment: list[str] = field(default_factory=list)
    daylight: str = ""         # day | night | golden | ""（不限）
    setup: str = ""            # 机位组：同组镜头可连续拍，减少重布光
    location: str = ""
    priority: int = 0          # 越大越先排（硬档期的镜头优先级高）
    must_day: str = ""         # 限定某天拍摄（YYYY-MM-DD）

    @property
    def scene_no(self) -> int:
        head = self.scene.split("-")[0]
        return int(head) if head.isdigit() else 0

    @property
    def setup_cost(self) -> int:
        return 10 if self.setup else 0


@dataclass
class Scene:
    id: str
    title: str
    location: str
    time_of_day: str = "day"   # day | night
    notes: str = ""


@dataclass
class Preferences:
    day_start: str = "08:00"
    day_end: str = "21:00"
    lunch_start: str = "12:00"
    lunch_end: str = "13:00"
    buffer_min: int = 15              # 镜头之间的最小间隔
    max_shots_per_day: int = 6
    max_major_per_day: int = 3        # 同一天不超过 N 项主要事务
    rest_days: list[str] = field(default_factory=list)
    preferred_hours: list[str] = field(default_factory=list)  # ["09:00-11:00"]
    no_night_weekdays: list[int] = field(default_factory=list)  # 周一=0 ... 周日=6
    no_shoot_weekdays: list[int] = field(default_factory=list)  # 全天不拍
    no_shoot_dates: list[str] = field(default_factory=list)    # YYYY-MM-DD 全天禁拍
    latest_wrap: str = ""                                     # HH:MM 最晚收工
    max_work_minutes_per_day: int = 0                         # 0 表示不额外限制
    max_consecutive_shoot_days: int = 0                       # 0 表示不限制
    travel_min: int = 20              # 默认转场时间


@dataclass
class Project:
    title: str
    start_date: date
    days: int
    scenes: list[Scene] = field(default_factory=list)
    shots: list[Shot] = field(default_factory=list)
    resources: dict[str, Resource] = field(default_factory=dict)
    prefs: Preferences = field(default_factory=Preferences)
    city: str = ""
    lat: float = 0.0
    lon: float = 0.0

    # ---- 索引与工具 ----

    def resource(self, rid: str) -> Resource | None:
        return self.resources.get(rid)

    def shot_resources(self, shot: Shot) -> list[Resource]:
        out = []
        for rid in [shot.location, *shot.cast, *shot.props, *shot.equipment]:
            r = self.resources.get(rid)
            if r is not None:
                out.append(r)
        return out

    def scene_of(self, shot: Shot) -> Scene | None:
        return next((s for s in self.scenes if s.id == shot.scene), None)

    def candidates_days(self) -> list[date]:
        out = []
        d = self.start_date
        while len(out) < self.days:
            if d.isoformat() not in self.prefs.rest_days:
                out.append(d)
            d += timedelta(days=1)
        return out

    def shots_in_scene(self, scene_id: str) -> list[Shot]:
        return [s for s in self.shots if s.scene == scene_id]

    def summary(self) -> str:
        return (
            f"{self.title}：{len(self.scenes)} 场 / {len(self.shots)} 镜，"
            f"{self.days} 个可拍日，{len(self.resources)} 个资源"
        )


# ---------------------------------------------------------------- 通告单


@dataclass
class Slot:
    """排好的一镜：某天的某个时间段。"""

    shot: Shot
    date: date
    start: datetime
    end: datetime
    order: int
    location: str
    notes: list[str] = field(default_factory=list)

    def as_row(self) -> dict[str, Any]:
        return {
            "日期": self.date.isoformat(),
            "顺序": self.order,
            "镜号": self.shot.id,
            "场次": self.shot.scene,
            "景别": self.shot.size,
            "手法": self.shot.technique,
            "画面": self.shot.desc,
            "场地": self.location,
            "开始": self.start.strftime("%H:%M"),
            "结束": self.end.strftime("%H:%M"),
            "时长": self.shot.duration_min,
            "备注": "；".join(self.notes),
        }


@dataclass
class DayPlan:
    date: date
    slots: list[Slot] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def total_min(self) -> int:
        return sum(s.shot.duration_min for s in self.slots)

    def windows(self) -> list[str]:
        return [f"{s.start:%H:%M}-{s.end:%H:%M}" for s in self.slots]


@dataclass
class Schedule:
    days: list[DayPlan]
    unscheduled: list[tuple[Shot, str]] = field(default_factory=list)
    objective: dict[str, Any] = field(default_factory=dict)

    def flat(self) -> list[Slot]:
        return [s for d in self.days for s in d.slots]

    def by_shot(self) -> dict[str, Slot]:
        return {s.shot.id: s for s in self.flat()}

    def to_rows(self) -> list[dict[str, Any]]:
        rows = []
        for d in self.days:
            for s in d.slots:
                rows.append(s.as_row())
        return rows


def iter_windows(windows: Iterable[Window]) -> list[Window]:
    return sorted(windows, key=lambda w: w.start)
