"""滚动重排：延期、雨天、临时加镜，以及可撤销。

原则：**已完成的镜头不动**，只重排受影响的部分，并把改动逐条报给用户确认。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from .models import DayPlan, Project, Schedule, Shot
from .scheduler import _diagnose, _feasible_days, _improve, _objective, _repack


def _assign_of(schedule: Schedule) -> dict[str, date]:
    return {s.shot.id: s.date for s in schedule.flat()}


def _rebuild(project: Project, assign: dict[str, date], stuck: set[str], days: list[date],
             day_offsets: dict[date, int] | None = None) -> Schedule:
    plans, failed = _repack(project, assign, days, day_offsets)
    bad = {s.id for s in failed}
    unsched = [(s, "重排后无可行日") for s in project.shots if s.id in stuck or s.id in bad or s.id not in assign]
    sched = Schedule(days=plans, unscheduled=unsched)
    if not bad and day_offsets is None:
        sched = _improve(project, sched, days)
    sched.objective = _objective(project, sched)
    return sched


def diff(old: Schedule, new: Schedule) -> list[str]:
    """逐条列出改动，供用户确认（可撤销）。"""
    before = {s.shot.id: s for s in old.flat()}
    after = {s.shot.id: s for s in new.flat()}
    out: list[str] = []
    for sid, slot in after.items():
        prev = before.get(sid)
        if prev is None:
            out.append(f"＋ {sid} 新增到 {slot.date:%m-%d} {slot.start:%H:%M}")
        elif prev.date != slot.date:
            out.append(f"↔ {sid} 从 {prev.date:%m-%d} {prev.start:%H:%M} 移到 {slot.date:%m-%d} {slot.start:%H:%M}")
        elif prev.start != slot.start:
            out.append(f"→ {sid} 同日改时间 {prev.start:%H:%M} → {slot.start:%H:%M}")
    for sid, slot in before.items():
        if sid not in after:
            out.append(f"－ {sid} 从 {slot.date:%m-%d} 移出（待排）")
    return out


def reschedule(
    project: Project,
    schedule: Schedule,
    free_ids: set[str],
    avoid: set[str] = frozenset(),
    reason: str = "",
) -> tuple[Schedule, list[str]]:
    """把 free_ids 对应的镜头放回候选池，其余不动，再重新求解受影响的镜头。"""
    assign = _assign_of(schedule)
    stuck = {s.id for s, _ in schedule.unscheduled}
    for sid in free_ids:
        assign.pop(sid, None)

    days = [d for d in project.candidates_days() if d.isoformat() not in avoid]
    # 先尝试塞回原有日子（尽量少动），塞不下再放开搜索
    freed = [s for s in project.shots if s.id in free_ids]
    freed.sort(key=lambda s: (-s.priority, -s.duration_min))
    for shot in freed:
        placed = False
        for day in days:
            if day.isoformat() in avoid:
                continue
            trial = dict(assign)
            trial[shot.id] = day
            plans, failed = _repack(project, trial, days)
            if not failed and sum(len(d.slots) for d in plans) == len(assign) + 1:
                assign = trial
                placed = True
                break
        if not placed:
            stuck.add(shot.id)

    new_sched = _rebuild(project, assign, stuck, days)
    new_sched.unscheduled = _diagnose(project, new_sched.unscheduled, days)
    changes = diff(schedule, new_sched)
    if reason:
        changes.insert(0, f"原因：{reason}")
    return new_sched, changes


def rain_day(project: Project, schedule: Schedule, day: date) -> tuple[Schedule, list[str]]:
    """预报有雨：把这天的外景镜头挪走，内景不动。"""
    target = next((d for d in schedule.days if d.date == day), None)
    if target is None:
        return schedule, [f"{day:%m-%d} 没有拍摄安排"]
    free = {s.shot.id for s in target.slots if s.shot.daylight in ("day", "golden")}
    if not free:
        return schedule, [f"{day:%m-%d} 没有外景镜头，无需改期"]
    return reschedule(project, schedule, free, avoid={day.isoformat()}, reason=f"{day:%m-%d} 降雨，外景改期")


def delay_day(project: Project, schedule: Schedule, day: date, minutes: int) -> tuple[Schedule, list[str]]:
    """当天开拍推迟 N 分钟：能顺延就顺延，顺延不下就挪到别的天。"""
    target = next((d for d in schedule.days if d.date == day), None)
    if target is None:
        return schedule, [f"{day:%m-%d} 没有拍摄安排"]

    days = project.candidates_days()
    assign = _assign_of(schedule)
    offsets = {d: (minutes if d == day else 0) for d in days}
    plans, failed = _repack(project, assign, days, offsets)
    moved = {s.id for s in failed}

    for shot in [s for s in project.shots if s.id in moved]:
        placed = False
        for cand in _feasible_days(project, shot, days):
            if cand == day or cand not in days:
                continue
            trial = dict(assign)
            trial[shot.id] = cand
            plans2, failed2 = _repack(project, trial, days, offsets)
            if not failed2:
                assign, plans, placed = trial, plans2, True
                break
        if not placed:
            assign.pop(shot.id, None)

    orig_why = {s.id: why for s, why in schedule.unscheduled}
    unsched = [
        (s, orig_why.get(s.id, "推迟后当天塞不下，且没有其他可行日"))
        for s in project.shots
        if s.id not in assign
    ]
    new_sched = Schedule(days=plans, unscheduled=unsched)
    new_sched.objective = _objective(project, new_sched)
    changes = diff(schedule, new_sched)
    changes.insert(0, f"原因：{day:%m-%d} 推迟 {minutes} 分钟开拍")
    return new_sched, changes


def add_shot(project: Project, shot: Shot) -> Project:
    """临时加镜：写回项目数据后重排。"""
    shots = [s for s in project.shots if s.id != shot.id] + [shot]
    return replace(project, shots=shots)


def snapshot(schedule: Schedule) -> dict:
    return {
        "days": [
            {
                "date": d.date.isoformat(),
                "notes": list(d.notes),
                "slots": [
                    {"shot": s.shot.id, "start": s.start.isoformat(), "end": s.end.isoformat(), "order": s.order}
                    for s in d.slots
                ],
            }
            for d in schedule.days
            if d.slots
        ],
        "unscheduled": [s.id for s, _ in schedule.unscheduled],
    }

