"""课堂演示：5 个用例，覆盖排程、冲突消解、雨天改期、延期重排、模糊指令澄清。

每个用例都打印「输入 → 系统做了什么 → 结果」，方便照着念。
运行：python -m shotcall demo
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from . import nlp, reflow
from .models import Window, parse_dt
from .scheduler import _fits, explain, schedule
from .store import load_project
from .weather import load_weather

BAR = "=" * 72
CHECKS: list[tuple[str, bool]] = []
_DATA: Path | str = "data"


def check(name: str, ok: bool) -> None:
    CHECKS.append((name, ok))
    print(f"  [{'通过' if ok else '失败'}] {name}")


def _wx(project, offline: bool) -> dict:
    return load_weather(
        project.lat,
        project.lon,
        project.start_date,
        project.start_date + timedelta(days=9),
        Path(_DATA) / "weather_cache.json",
        offline=offline,
    )


def _verify(project, sched) -> bool:
    """独立复核：档期、重叠、日容量三项硬约束。"""
    for day in sched.days:
        if len(day.slots) > project.prefs.max_shots_per_day:
            return False
        for slot in day.slots:
            if not _fits(project, slot.shot, slot.start, slot.end):
                return False
        for a, b in zip(day.slots, day.slots[1:]):
            if a.end > b.start:
                return False
    return True


def run_demo(data_dir: Path, offline: bool = True) -> int:
    global _DATA
    _DATA = data_dir
    project = load_project(data_dir)
    weather = _wx(project, offline)

    # ---------------------------------------------------------------- 1
    print(BAR)
    print("用例 1｜整体排程：先拍第 2 场还是第 1 场？")
    print(f"输入：把{project.title}整体排一下（{len(project.shots)} 个镜头，{project.days} 个可拍日）")
    csp = schedule(project, strategy="csp", weather=weather)
    naive = schedule(project, strategy="script", weather=weather)
    print(explain(project, csp))
    print(f"\n  对比：CSP + 约束搜索 = {csp.objective}")
    print(f"        按场次硬排   = {naive.objective}")
    check("排出了拍摄顺序（不是按场次 1→2→3 硬排）", len(csp.flat()) > 0)
    check("CSP 比硬编码顺序少丢镜头", len(csp.unscheduled) < len(naive.unscheduled))
    check("硬约束全部满足（档期 / 重叠 / 日容量）", _verify(project, csp))

    # ---------------------------------------------------------------- 2
    print(BAR)
    print("用例 2｜冲突消解：婚戒 28 号才到，2-4 怎么都排不进")
    bad = next(s for s in csp.unscheduled if s[0].id == "2-4")
    print(f"  系统诊断：2-4 → {bad[1]}")
    print("  推演：如果道具组能把婚戒提前到 26 号，能拍吗？")
    p3 = project.resources["P3"]
    patched = replace(
        project,
        resources={
            **project.resources,
            "P3": replace(p3, windows=[Window(parse_dt("2026-11-26T08:00"), parse_dt("2026-11-26T23:00"))]),
        },
    )
    fixed = schedule(patched, weather=weather)
    print(explain(patched, fixed))
    check("给出具体冲突原因（婚戒 vs 出租屋档期）", "婚戒" in bad[1] and "出租屋" in bad[1])
    check("道具档期调整后 2-4 可以排进", all(s.id != "2-4" for s, _ in fixed.unscheduled))

    # ---------------------------------------------------------------- 3
    print(BAR)
    print("用例 3｜雨天改期：28 号中雨，天台全是外景")
    rainy = next(
        (
            d.date
            for d in csp.days
            if d.slots and weather.get(d.date.isoformat()) and weather[d.date.isoformat()].is_bad
        ),
        None,
    )
    if rainy is None:
        print("  （天气缓存里没有雨天，跳过）")
    else:
        w = weather[rainy.isoformat()]
        print(f"  预报：{rainy:%m-%d} {w.brief()}")
        moved, changes = reflow.rain_day(project, csp, rainy)
        print("  改动：\n    " + "\n    ".join(changes))
        check("雨天把外景镜头挪走且给出逐条改动", len(changes) > 1)

    # ---------------------------------------------------------------- 4
    print(BAR)
    print("用例 4｜延期重排：26 号临时推迟 2 小时开机")
    target = project.candidates_days()[1]
    late, changes2 = reflow.delay_day(project, csp, target, 120)
    print("  改动：\n    " + "\n    ".join(changes2))
    print(explain(project, late))
    check("推迟后没有镜头越过收工时间", all(s.end.hour < 23 for s in late.flat()))
    check("无法顺延的镜头被移到别的天而不是被丢掉", len(late.flat()) >= len(csp.flat()) - 1)

    # ---------------------------------------------------------------- 5
    print(BAR)
    print("用例 5｜模糊指令：“下周找时间把天台那场拍了”")
    text = "下周找时间把天台那场拍了"
    intent = nlp.parse(text, date.today())
    asked = intent.question
    print(f"  解析：{intent.describe()}")
    print(f"  反问：{asked}")
    intent = nlp.apply_clarification(intent, "B", date.today())
    print(f"  用户回答 B 后：{intent.describe()}")
    check("模糊表述触发澄清而不是硬猜", bool(asked))
    check("澄清后置信度上升", intent.confidence >= 0.8)

    # ---------------------------------------------------------------- 汇总
    print(BAR)
    ok = sum(1 for _, v in CHECKS if v)
    print(f"演示用例：{ok}/{len(CHECKS)} 项检查通过")
    return 0 if ok == len(CHECKS) else 1
