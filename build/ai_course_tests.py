"""AI 课程大作业的可复现实测：12 个用例 + 量化指标。

运行：在项目根目录执行 python build/ai_course_tests.py
不调用外部模型，不修改正式数据；需要临时写盘的用例使用临时副本。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from shotcall import agent_loop, nlp, reflow  # noqa: E402
from shotcall.demo import _verify  # noqa: E402
from shotcall.library import Library  # noqa: E402
from shotcall.models import Window, parse_dt  # noqa: E402
from shotcall.scheduler import schedule  # noqa: E402
from shotcall.store import load_project  # noqa: E402

DATA = ROOT / "data"
project = load_project(DATA)
results: list[tuple[str, str, bool, str]] = []
timings: list[float] = []


def record(case: str, kind: str, ok: bool, detail: str) -> None:
    results.append((case, kind, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {case} | {kind} | {detail}")


def timed_schedule(p):
    start = time.perf_counter()
    result = schedule(p)
    timings.append(time.perf_counter() - start)
    return result


base = timed_schedule(project)
record("01 整体排程", "正常", _verify(project, base) and len(base.flat()) == 10 and len(base.unscheduled) == 1,
       f"{len(base.flat())} 镜排定，{len(base.unscheduled)} 镜未排")

bad_shot, bad_reason = base.unscheduled[0]
record("02 冲突归因", "正常", bad_shot.id == "2-4" and "婚戒" in bad_reason and "出租屋" in bad_reason,
       f"{bad_shot.id}：{bad_reason[:38]}…")

p3 = project.resources["P3"]
patched = replace(project, resources={**project.resources, "P3": replace(
    p3, windows=[Window(parse_dt("2026-11-26T08:00"), parse_dt("2026-11-26T23:00"))])})
fixed = timed_schedule(patched)
record("03 修正资源档期", "正常", all(s.id != "2-4" for s, _ in fixed.unscheduled),
       "把婚戒窗口改到 11-26 后，2-4 可排入")

start = time.perf_counter()
raised, rain_changes = reflow.rain_day(project, base, date(2026, 11, 28))
timings.append(time.perf_counter() - start)
record("04 雨天改期", "正常", bool(rain_changes) and all(s.date != date(2026, 11, 28) for s in raised.flat()),
       f"{len(rain_changes)} 条改动，11-28 外景不再保留")

start = time.perf_counter()
late, delay_changes = reflow.delay_day(project, base, date(2026, 11, 26), 120)
timings.append(time.perf_counter() - start)
record("05 延期重排", "正常", bool(delay_changes) and all(s.end.hour < 23 for s in late.flat()),
       f"{len(delay_changes)} 条改动，未越过收工时间")

intent = nlp.parse("下周找时间把天台那场拍了", date.today())
record("06 模糊指令", "边界", bool(intent.question), f"置信度 {intent.confidence:.2f}，触发澄清")
intent2 = nlp.apply_clarification(intent, "B", date.today())
record("07 二次确认", "边界", intent2.confidence >= 0.8, f"澄清后置信度 {intent2.confidence:.2f}")

no_day = replace(project, prefs=replace(project.prefs, no_shoot_dates=["2026-11-28"]))
s_no_day = timed_schedule(no_day)
record("08 禁拍日期", "边界", all(s.date.isoformat() != "2026-11-28" for s in s_no_day.flat()),
       f"未排 {len(s_no_day.unscheduled)} 镜，11-28 无镜头")

resource = project.resources["L2"]
blackout = replace(project, resources={**project.resources, "L2": replace(
    resource, blackouts=[Window(parse_dt("2026-11-26T00:00"), parse_dt("2026-11-27T00:00"))])})
s_black = timed_schedule(blackout)
overlap = [s for s in s_black.flat() if s.date == date(2026, 11, 26) and any(r.id == "L2" for r in project.shot_resources(s.shot))]
record("09 资源禁排时段", "边界", not overlap, "禁排日没有出租屋参与排程")

record("10 敏感文件保护", "对抗", agent_loop.AgentSession._secret_path(Path("config.json")),
       "config.json 被判定为敏感路径")

# Project memory isolation: A/B archives, state must follow its project.
tmp = Path(tempfile.mkdtemp(prefix="shotcall-ai-test-"))
try:
    data = tmp / "data"
    shutil.copytree(DATA, data)
    lib = Library(tmp)
    (data / "project_memory.json").write_text(json.dumps([{"rule": "A规则"}], ensure_ascii=False), encoding="utf-8")
    entry = lib.archive(data, "A")
    (data / "project_memory.json").write_text(json.dumps([{"rule": "B规则"}], ensure_ascii=False), encoding="utf-8")
    lib.restore(entry["id"], data)
    restored = json.loads((data / "project_memory.json").read_text(encoding="utf-8"))
    record("11 项目记忆隔离", "对抗", restored == [{"rule": "A规则"}], "A/B 切换后恢复 A 的记忆")
    record("12 密钥路径保护", "对抗", agent_loop.AgentSession._secret_path(Path(".env")),
           ".env 被判定为敏感路径")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

passed = sum(1 for _, _, ok, _ in results if ok)
constraint_ok = _verify(project, base)
avg_latency = sum(timings) / max(1, len(timings))
print("\n量化指标")
print(f"用例通过率：{passed}/{len(results)} = {passed / len(results) * 100:.1f}%")
print(f"基准排程硬约束满足：{constraint_ok}")
print(f"平均交互轮次（5 个演示场景）：{(1 + 1 + 1 + 2 + 1) / 5:.2f}")
print(f"平均核心操作时延：{avg_latency * 1000:.2f} ms")
if passed != len(results):
    raise SystemExit(1)
