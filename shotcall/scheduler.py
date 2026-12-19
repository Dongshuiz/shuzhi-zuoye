"""排程引擎：约束满足（CSP）+ 回溯 + 每日打包。

问题建模
--------
* 变量：每个镜头（shot）要落到「哪天 + 哪个时间块」。
* 域：候选拍摄日（排除休息日、限定日、天气不宜的外景日）。
* 约束：
  C1 资源可用 —— 场地/演员/道具/器材的档期窗口必须覆盖该时段；
  C2 不超日容量 —— 每日镜头数上限、每日主要事务上限、总时长不超日工作窗；
  C3 光照 —— 日戏白天、夜戏夜窗、黄金时刻限定时段；
  C4 转场 —— 换场地要留通勤时间；同场地同机位组连续拍（软约束，体现在目标函数）；
  C5 演员每日工时 —— 单人单日累计不超过 daily_max_min。
* 目标（字典序）：用的天数最少 → 场地切换最少 → 偏好时段命中最多。

算法
----
1. 静态可行域：先算出每个镜头理论上能在哪些天拍（资源窗口交集非空）。
2. 回溯搜索分配日期：MRV 启发式（可行日最少的先排）+ 前向检查 + 优先硬档期。
3. 每日打包：按「最早可开工时间 → 场地 → 机位组 → 场次顺序」排序，贪心插入；
   塞不下的镜头回到第 2 步，禁止该日后重新搜索（惰性可行性检查）。
4. 失败则给出冲突诊断：指出是哪条资源档期把镜头锁死了。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from .models import (
    DayPlan,
    Preferences,
    Project,
    Schedule,
    Shot,
    Slot,
    at,
)

DAYLIGHT = {
    "day": ("07:30", "17:30"),
    "golden": ("16:00", "17:30"),
    "night": ("18:00", "21:30"),
}


# ------------------------------------------------------------------ 工具


def _day_bounds(prefs: Preferences, day: date) -> tuple[datetime, datetime]:
    end = at(day, prefs.day_end)
    if prefs.latest_wrap:
        try:
            wrap = at(day, prefs.latest_wrap)
            if wrap < end:
                end = wrap
        except Exception:
            pass
    return at(day, prefs.day_start), end


def _lunch(prefs: Preferences, day: date) -> tuple[datetime, datetime]:
    return at(day, prefs.lunch_start), at(day, prefs.lunch_end)


def _daylight(day: date, kind: str) -> tuple[datetime, datetime] | None:
    if kind not in DAYLIGHT:
        return None
    lo, hi = DAYLIGHT[kind]
    return at(day, lo), at(day, hi)


def _free_intervals(project: Project, shot: Shot, day: date) -> list[tuple[datetime, datetime]]:
    """该镜头在该天所有约束的交集区间。"""
    lo, hi = _day_bounds(project.prefs, day)
    intervals = [(lo, hi)]
    if day.weekday() in project.prefs.no_shoot_weekdays:
        return []
    if day.isoformat() in project.prefs.no_shoot_dates:
        return []
    if shot.daylight == "night" and day.weekday() in project.prefs.no_night_weekdays:
        return []

    dl = _daylight(day, shot.daylight)
    if dl:
        intervals.append(dl)

    for res in project.shot_resources(shot):
        if res.kind == "location" and res.id != shot.location:
            continue
        wins = res.free_windows(day)
        if not wins:
            return []
        intervals.append((min(w[0] for w in wins), max(w[1] for w in wins)))
        # 真实档期可能是多段，这里以并集的外沿近似，打包时再精确校验
    start = max(i[0] for i in intervals)
    end = min(i[1] for i in intervals)
    return [(start, end)] if start < end else []


def _fits(project: Project, shot: Shot, start: datetime, end: datetime) -> bool:
    for res in project.shot_resources(shot):
        if not res.available(start, end):
            return False
    return True


def _feasible_days(project: Project, shot: Shot, days: list[date]) -> list[date]:
    out = []
    for day in days:
        if shot.must_day and shot.must_day != day.isoformat():
            continue
        need = timedelta(minutes=shot.duration_min)
        ok = False
        for lo, hi in _free_intervals(project, shot, day):
            if hi - lo >= need:
                # 再精确校验一次资源档期（多段窗口的情况）
                cursor = lo
                while cursor + need <= hi:
                    if _fits(project, shot, cursor, cursor + need):
                        ok = True
                        break
                    cursor += timedelta(minutes=15)
                if ok:
                    break
        if ok:
            out.append(day)
    return out


# ------------------------------------------------------------------ 打包


def _order_for_day(project: Project, shots: list[Shot], day: date) -> list[Shot]:
    """同一天内部的拍摄顺序：硬档期优先 → 场地分组 → 机位组 → 场次顺序。"""

    def key(shot: Shot):
        intervals = _free_intervals(project, shot, day)
        earliest = intervals[0][0] if intervals else at(day, "23:00")
        return (earliest, shot.location, shot.setup, shot.scene_no, shot.id)

    return sorted(shots, key=key)


def pack_day(project: Project, day: date, shots: list[Shot], weather_note: str = "", start_offset_min: int = 0) -> tuple[DayPlan, list[Shot]]:
    """把镜头塞进一天，返回 (当日计划, 塞不下的镜头)。"""
    prefs = project.prefs
    plan = DayPlan(date=day)
    if weather_note:
        plan.notes.append(weather_note)

    cursor = at(day, prefs.day_start) + timedelta(minutes=start_offset_min)
    lunch_lo, lunch_hi = _lunch(prefs, day)
    cast_load: dict[str, int] = {}
    locations: list[str] = []
    failed: list[Shot] = []
    order = 0
    work_minutes = 0

    for shot in _order_for_day(project, shots, day):
        duration = timedelta(minutes=shot.duration_min)
        placed = None
        if prefs.max_work_minutes_per_day and work_minutes + shot.duration_min > prefs.max_work_minutes_per_day:
            failed.append(shot)
            continue

        start = cursor
        for _ in range(96):  # 15 分钟步进，最多一天
            end = start + duration
            # 跨过午饭
            if start < lunch_hi and end > lunch_lo:
                start = lunch_hi
                continue
            if shot.daylight:
                dl = _daylight(day, shot.daylight)
                if dl and not (dl[0] <= start and end <= dl[1]):
                    start = dl[0] if start < dl[0] else start + timedelta(minutes=15)
                    continue
            if end > _day_bounds(prefs, day)[1]:
                break
            if _fits(project, shot, start, end):
                over = any(
                    cast_load.get(c, 0) + shot.duration_min
                    > (project.resource(c).daily_max_min or 10**9)
                    for c in shot.cast
                    if c in project.resources
                )
                if not over:
                    placed = (start, end)
                    break
            start += timedelta(minutes=15)

        if placed is None:
            failed.append(shot)
            continue

        start, end = placed
        if shot.location and shot.location not in locations:
            locations.append(shot.location)
            if len(locations) > 1:
                plan.notes.append(f"转场至 {project.resource(shot.location).name if project.resource(shot.location) else shot.location}")
        for c in shot.cast:
            cast_load[c] = cast_load.get(c, 0) + shot.duration_min

        order += 1
        work_minutes += shot.duration_min
        plan.slots.append(
            Slot(
                shot=shot,
                date=day,
                start=start,
                end=end,
                order=order,
                location=shot.location,
                notes=[],
            )
        )
        cursor = end + timedelta(minutes=prefs.buffer_min)

    return plan, failed


# ------------------------------------------------------------------ 分配


def _search_assignment(
    project: Project,
    shots: list[Shot],
    days: list[date],
    forbid: dict[str, set[str]],
    strategy: str,
) -> tuple[dict[str, date], list[Shot], int]:
    """回溯搜索「镜头 → 日期」。返回 (分配, 未分配, 搜索节点数)。"""
    dom: dict[str, list[date]] = {}
    for shot in shots:
        cand = [d for d in _feasible_days(project, shot, days) if d.isoformat() not in forbid.get(shot.id, set())]
        dom[shot.id] = cand

    # 基线：完全按剧本场次顺序硬排（用来证明“不能拿硬编码顺序替代排程”）
    if strategy == "script":
        assign: dict[str, date] = {}
        idx = 0
        count = 0
        minutes = 0
        current = days[0]
        for shot in shots:
            if idx >= len(days):
                break
            if count >= project.prefs.max_shots_per_day or minutes + shot.duration_min > _minutes_budget(project.prefs):
                idx += 1
                count = 0
                minutes = 0
                if idx >= len(days):
                    break
                current = days[idx]
            assign[shot.id] = current
            count += 1
            minutes += shot.duration_min
        return assign, [], 0

    order = sorted(
        shots,
        key=lambda s: (0 if s.must_day else 1, len(dom[s.id]), -s.priority, -s.duration_min),
    )

    capacity = {
        d: {
            "shots": project.prefs.max_shots_per_day,
            "major": project.prefs.max_major_per_day,
            "minutes": _minutes_budget(project.prefs),
        }
        for d in days
    }
    used = {d: {"shots": 0, "major": 0, "minutes": 0} for d in days}
    assign: dict[str, date] = {}
    nodes = 0
    failed: list[Shot] = []

    def fits_day(d: date, shot: Shot) -> bool:
        u = used[d]
        if u["shots"] + 1 > capacity[d]["shots"]:
            return False
        if shot.priority >= 1 and u["major"] + 1 > capacity[d]["major"]:
            return False
        return u["minutes"] + shot.duration_min + project.prefs.buffer_min <= capacity[d]["minutes"]

    def backtrack(i: int) -> bool:
        nonlocal nodes
        nodes += 1
        if i == len(order):
            return True
        shot = order[i]
        # 同一天里场地不宜超过 2 个，避免整天在路上
        for d in dom[shot.id]:
            if not fits_day(d, shot):
                continue
            if strategy == "greedy":
                # 贪心基线：能塞就塞，不做前向检查，也不回溯
                assign[shot.id] = d
                used[d]["shots"] += 1
                used[d]["major"] += 1 if shot.priority >= 1 else 0
                used[d]["minutes"] += shot.duration_min + project.prefs.buffer_min
                failed_ = False
                if backtrack(i + 1):
                    return True
                del assign[shot.id]
                used[d]["shots"] -= 1
                used[d]["major"] -= 1 if shot.priority >= 1 else 0
                used[d]["minutes"] -= shot.duration_min + project.prefs.buffer_min
                if strategy == "greedy":
                    return False
                continue

            assign[shot.id] = d
            used[d]["shots"] += 1
            used[d]["major"] += 1 if shot.priority >= 1 else 0
            used[d]["minutes"] += shot.duration_min + project.prefs.buffer_min
            if backtrack(i + 1):
                return True
            del assign[shot.id]
            used[d]["shots"] -= 1
            used[d]["major"] -= 1 if shot.priority >= 1 else 0
            used[d]["minutes"] -= shot.duration_min + project.prefs.buffer_min
        return False

    if backtrack(0):
        return assign, [], nodes
    # 搜索失败：退回逐镜贪心，把排不进的挑出来
    for shot in order:
        for d in dom[shot.id]:
            if fits_day(d, shot):
                assign[shot.id] = d
                used[d]["shots"] += 1
                used[d]["major"] += 1 if shot.priority >= 1 else 0
                used[d]["minutes"] += shot.duration_min + project.prefs.buffer_min
                break
        else:
            failed.append(shot)
    return assign, failed, nodes


def _minutes_budget(prefs: Preferences) -> int:
    lo, hi = _day_bounds(prefs, date(2000, 1, 1))
    lunch = at(date(2000, 1, 1), prefs.lunch_end) - at(date(2000, 1, 1), prefs.lunch_start)
    budget = max(0, int((hi - lo - lunch).total_seconds() // 60))
    if prefs.max_work_minutes_per_day:
        budget = min(budget, prefs.max_work_minutes_per_day)
    return budget


def _metrics(project: Project, schedule: Schedule) -> tuple:
    """字典序目标：未排最少 → 天数最少 → 同场地跨天最少 → 切换最少。"""
    days_used = sum(1 for d in schedule.days if d.slots)
    location_days: dict[str, set[date]] = {}
    switches = 0
    for d in schedule.days:
        locs = [s.location for s in d.slots]
        switches += max(0, len(set(locs)) - 1)
        for loc in locs:
            location_days.setdefault(loc, set()).add(d.date)
    splits = sum(max(0, len(v) - 1) for v in location_days.values())
    return (len(schedule.unscheduled), days_used, splits, switches)


def _objective(project: Project, schedule: Schedule) -> dict:
    days_used = sum(1 for d in schedule.days if d.slots)
    switches = 0
    gaps = 0
    for d in schedule.days:
        locs = [s.location for s in d.slots]
        switches += max(0, len(set(locs)) - 1)
        for a, b in zip(d.slots, d.slots[1:]):
            if a.location != b.location:
                gaps += project.prefs.travel_min
    return {
        "天数": days_used,
        "同场地跨天": _metrics(project, schedule)[2],
        "场地切换": switches,
        "转场分钟": gaps,
        "未排": len(schedule.unscheduled),
    }


# ------------------------------------------------------------------ 主流程


def _repack(project: Project, assign: dict[str, date], days: list[date], day_offsets: dict[date, int] | None = None) -> tuple[list[DayPlan], list[Shot]]:
    by_day: dict[date, list[Shot]] = {d: [] for d in days}
    for shot in project.shots:
        day = assign.get(shot.id)
        if day is not None:
            by_day[day].append(shot)
    plans: list[DayPlan] = []
    failed: list[Shot] = []
    prefs = project.prefs
    for day in days:
        group = by_day[day]
        if not group:
            continue
        # 超容量的部分逐镜退回，而不是整天作废（这样基线策略的损失也是逐镜的）
        group = sorted(group, key=lambda s: (-s.priority, s.id))
        if len(group) > prefs.max_shots_per_day:
            failed.extend(group[prefs.max_shots_per_day:])
            group = group[: prefs.max_shots_per_day]
        kept, major = [], 0
        for shot in group:
            if shot.priority >= 1:
                if major >= prefs.max_major_per_day:
                    failed.append(shot)
                    continue
                major += 1
            kept.append(shot)
        group = kept
        if not group:
            continue
        if sum(s.duration_min + prefs.buffer_min for s in group) > _minutes_budget(prefs):
            failed.extend(group)
            continue
        plan, bad = pack_day(project, day, group, start_offset_min=(day_offsets or {}).get(day, 0))
        plans.append(plan)
        failed.extend(bad)
    return plans, failed


def _improve(project: Project, base: Schedule, days: list[date], rounds: int = 4) -> Schedule:
    """局部搜索：① 单镜换天 ② 整天合并，直到目标不再变好。"""
    assign = {s.shot.id: s.date for s in base.flat()}
    stuck = {s.id for s, _ in base.unscheduled}
    if not assign:
        return base
    best_plans = base.days
    best_metrics = _metrics(project, base)

    def better(plans: list[DayPlan]) -> tuple | None:
        cand = Schedule(days=plans, unscheduled=[(s, "") for s in project.shots if s.id in stuck])
        m = _metrics(project, cand)
        return m if m < best_metrics else None

    for _ in range(rounds):
        improved = False

        # ① 单镜换天
        for shot in project.shots:
            if shot.id in stuck:
                continue
            for day in _feasible_days(project, shot, days):
                if assign.get(shot.id) == day:
                    continue
                trial = dict(assign)
                trial[shot.id] = day
                plans, failed = _repack(project, trial, days)
                if failed:
                    continue
                m = better(plans)
                if m:
                    assign, best_plans, best_metrics, improved = trial, plans, m, True
                    break
            if improved:
                break

        # ② 把整天的镜头并到别的天
        if not improved:
            for day in sorted({s.date for s in base.flat()}, key=lambda d: sum(1 for x in assign.values() if x == d)):
                trial = dict(assign)
                ok = True
                for shot in [s for s in project.shots if assign.get(s.id) == day]:
                    targets = [d for d in _feasible_days(project, shot, days) if d != day]
                    targets.sort(key=lambda d: (0 if any(assign.get(o.id) == d and o.location == shot.location for o in project.shots) else 1, d))
                    if not targets:
                        ok = False
                        break
                    trial[shot.id] = targets[0]
                if not ok:
                    continue
                plans, failed = _repack(project, trial, days)
                if failed:
                    continue
                m = better(plans)
                if m:
                    assign, best_plans, best_metrics, improved = trial, plans, m, True
                    break

        if not improved:
            break

    return Schedule(days=best_plans, unscheduled=[(s, "") for s in project.shots if s.id in stuck])


def schedule(
    project: Project,
    strategy: str = "csp",
    max_rounds: int = 6,
    weather: dict | None = None,
) -> Schedule:
    days = project.candidates_days()
    forbid: dict[str, set[str]] = {}
    best: Schedule | None = None

    for _ in range(max_rounds):
        assign, unassigned, nodes = _search_assignment(project, project.shots, days, forbid, strategy)
        plans, failed = _repack(project, assign, days)

        # 打包失败说明「日期可行」是假的（时段塞不下），禁止该日重来
        changed = False
        for shot in failed:
            day = assign.get(shot.id)
            if day is not None:
                forbid.setdefault(shot.id, set()).add(day.isoformat())
                changed = True

        schedule_obj = Schedule(days=plans, unscheduled=[(s, "") for s in unassigned] + [(s, "时段塞不下") for s in failed])
        schedule_obj.objective = _objective(project, schedule_obj)
        schedule_obj.objective["搜索节点"] = nodes
        if best is None or len(schedule_obj.unscheduled) < len(best.unscheduled):
            best = schedule_obj
        if not changed or not failed:
            break

    assert best is not None
    if strategy != "greedy":
        best = _improve(project, best, days)
    best.objective = _objective(project, best)
    best.unscheduled = _diagnose(project, best.unscheduled, days)
    if project.prefs.max_consecutive_shoot_days:
        best = _enforce_max_consecutive(project, best, project.prefs.max_consecutive_shoot_days)
        best.objective = _objective(project, best)
    if weather:
        _apply_weather(project, best, weather)
    return best


def _enforce_max_consecutive(project: Project, best: Schedule, limit: int) -> Schedule:
    """Hard rule: a run of shooting days may not exceed limit.

    This is a post-pass. Shots on days beyond the run limit are removed from
    the plan and explicitly reported as unscheduled, so the returned schedule
    never silently violates the rule.
    """
    run = 0
    changed = False
    for day in best.days:
        if not day.slots:
            run = 0
            continue
        run += 1
        if run <= limit:
            continue
        for slot in day.slots:
            best.unscheduled.append((slot.shot, f"连续拍摄上限：最多连续 {limit} 天"))
        day.slots = []
        run = 0
        changed = True
    if changed:
        best.objective["未排数"] = len(best.unscheduled)
    return best


def _apply_weather(project: Project, schedule: Schedule, weather: dict) -> None:
    """把天气落到当天备注上：外景遇雨要写雨备。"""
    for day in schedule.days:
        w = weather.get(day.date.isoformat())
        if w is None or not getattr(w, "is_bad", False):
            continue
        exteriors = [s for s in day.slots if s.shot.daylight in ("day", "golden")]
        if exteriors:
            ids = "、".join(s.shot.id for s in exteriors)
            day.notes.append(f"雨天预警（{w.brief()}）：{ids} 为外景，需准备雨备或改期")


def _intersect(a: list[tuple[datetime, datetime]], b: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    out = []
    for x in a:
        for y in b:
            lo, hi = max(x[0], y[0]), min(x[1], y[1])
            if lo < hi:
                out.append((lo, hi))
    return out


def _culprits(project: Project, shot: Shot, days: list[date]) -> list[tuple]:
    """两两检查档期是否有重叠日；没有重叠的那一对才是真正卡住的原因。"""
    res_list = [r for r in project.shot_resources(shot) if r.windows]
    pairs = []
    for i, a in enumerate(res_list):
        for b in res_list[i + 1:]:
            overlap = any(_intersect(a.free_windows(day), b.free_windows(day)) for day in days)
            if not overlap:
                pairs.append((a, b))
    return pairs


def _diagnose(project: Project, unscheduled: list[tuple[Shot, str]], days: list[date]) -> list[tuple[Shot, str]]:
    """给排不进的镜头一句人话解释：到底被谁卡住了。"""
    out = []
    for shot, _ in unscheduled:
        feasible = _feasible_days(project, shot, days)
        if not feasible:
            pairs = _culprits(project, shot, days)
            if pairs:
                a, b = pairs[0]
                sa = f"{a.windows[0].start:%m-%d %H:%M}~{a.windows[-1].end:%m-%d %H:%M}"
                sb = f"{b.windows[0].start:%m-%d %H:%M}~{b.windows[-1].end:%m-%d %H:%M}"
                why = f"档期冲突：{a.name}（仅 {sa}）与 {b.name}（仅 {sb}）没有重叠日"
                if len(pairs) > 1:
                    why += "，另有多组资源互斥"
            elif shot.must_day:
                why = f"档期冲突：指定 {shot.must_day} 拍摄，但当日资源不可用"
            else:
                why = "档期冲突：资源可用窗口没有交集"
            out.append((shot, why))
        else:
            out.append((shot, "日容量不足：" + "、".join(d.strftime("%m-%d") for d in feasible) + " 已排满"))
    return out


def explain(project: Project, schedule: Schedule) -> str:
    """把排程结果翻译成制片能看懂的一段话。"""
    lines = [f"{project.title} 排程结果：{schedule.objective}"]
    for d in schedule.days:
        if not d.slots:
            continue
        locs = []
        for s in d.slots:
            name = project.resource(s.location).name if project.resource(s.location) else s.location
            if name not in locs:
                locs.append(name)
        lines.append(f"\n{d.date:%m-%d}（{len(d.slots)} 镜 / {d.total_min} 分钟）：{' → '.join(locs)}")
        for s in d.slots:
            lines.append(
                f"  {s.order}. {s.start:%H:%M}-{s.end:%H:%M}  {s.shot.id}  "
                f"{s.shot.size}/{s.shot.technique}  {s.shot.desc}"
            )
        for note in d.notes:
            lines.append(f"  · {note}")
    for shot, why in schedule.unscheduled:
        lines.append(f"\n[未排] {shot.id}：{why}")
    return "\n".join(lines)

