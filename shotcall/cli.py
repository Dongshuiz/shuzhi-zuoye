"""命令行入口：plan / export / rain / delay / chat / demo。

设计成 CLI 而不是必须开网页，是为了课堂现场稳定：
一条命令就能跑完；需要投屏时导出 HTML 或 Excel 即可。
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from . import call_sheet, nlp, reflow
from .models import Project
from .scheduler import explain, schedule
from .store import load_project
from .weather import load_weather

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "data"
DEFAULT_OUT = ROOT / "out"


def _utf8() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass


def _load(args) -> Project:
    return load_project(Path(args.data))


def _weather(project: Project, offline: bool, data_dir: str | Path) -> dict:
    end = project.start_date + timedelta(days=9)
    return load_weather(
        project.lat,
        project.lon,
        project.start_date,
        end,
        Path(data_dir) / "weather_cache.json",
        offline=offline,
    )


def _export(project: Project, sched, out: Path) -> list[str]:
    """导出通告表；没有 openpyxl 时退化成 CSV，而不是直接崩掉。"""
    out.mkdir(parents=True, exist_ok=True)
    files: list[str] = []
    try:
        files.append(str(call_sheet.to_excel(project, sched, out / "拍摄通告.xlsx")))
    except ImportError:
        files.append(str(call_sheet.to_csv(project, sched, out / "拍摄通告.csv")) + "（未装 openpyxl，已退化为 CSV）")
    files.append(str(call_sheet.to_html(project, sched, out / "拍摄通告.html")))
    return files

def cmd_plan(args) -> int:
    project = _load(args)
    weather = _weather(project, args.offline, args.data)
    sched = schedule(project, strategy=args.strategy, weather=weather)
    print(explain(project, sched))

    if weather:
        last = _last_day(project)
        shown = [(k, w) for k, w in sorted(weather.items()) if date.fromisoformat(k) <= last]
        print("\n天气：" + "；".join(f"{k[5:]} {w.brief()}" for k, w in shown))
    if args.export:
        files = _export(project, sched, Path(args.out or DEFAULT_OUT))
        print("\n已导出：\n  " + "\n  ".join(files))
    return 0


def _last_day(project: Project):
    days = project.candidates_days()
    return days[-1] if days else project.start_date


def cmd_rain(args) -> int:
    project = _load(args)
    sched = schedule(project, weather=_weather(project, args.offline, args.data), strategy=args.strategy)
    new, changes = reflow.rain_day(project, sched, date.fromisoformat(args.date))
    print("重排结果：\n" + "\n".join(changes))
    print("\n" + explain(project, new))
    return 0


def cmd_delay(args) -> int:
    project = _load(args)
    sched = schedule(project, weather=_weather(project, args.offline, args.data), strategy=args.strategy)
    new, changes = reflow.delay_day(project, sched, date.fromisoformat(args.date), args.minutes)
    print("重排结果：\n" + "\n".join(changes))
    print("\n" + explain(project, new))
    return 0


def cmd_export(args) -> int:
    project = _load(args)
    sched = schedule(project, weather=_weather(project, args.offline, args.data), strategy=args.strategy)
    files = _export(project, sched, Path(args.out or DEFAULT_OUT))
    print("已导出：\n  " + "\n  ".join(files))
    return 0


def cmd_chat(args) -> int:
    """对话式入口：说一句话 → 解析 → 执行 → 反馈。"""
    project = _load(args)
    weather = _weather(project, args.offline, args.data)
    sched = schedule(project, weather=weather, strategy=args.strategy)
    today = date.today()

    print("ShotCall 已就绪。直接说你想干什么，例如：")
    print("  “把整部片排一下” / “28 号下雨了怎么办” / “26 号推迟两小时开拍” / “导出通告表” / “退出”")
    print(f"（{project.summary()}）\n")

    while True:
        try:
            text = input("你：").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见。")
            return 0
        if not text:
            continue
        if text in ("退出", "exit", "quit", "q"):
            print("再见。")
            return 0

        intent = nlp.parse(text, today)
        if intent.ambiguity:
            print(f"助手：{intent.question}")
            try:
                answer = input("你：").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n再见。")
                return 0
            intent = nlp.apply_clarification(intent, answer, today)
            print(f"（{intent.describe()}）")

        if intent.action == "plan":
            sched = schedule(project, weather=weather, strategy=args.strategy)
            print(explain(project, sched))
        elif intent.action == "reschedule":
            dates = intent.params.get("dates", [])
            if intent.params.get("weather") or re.search(r"(雨|天气|台风)", text):
                target = date.fromisoformat(dates[0]) if dates else _next_rainy(project, weather)
                new, changes = reflow.rain_day(project, sched, target)
            elif dates:
                new, changes = reflow.delay_day(project, sched, date.fromisoformat(dates[0]), 120)
            else:
                print("助手：要改哪一天？给我一个日期，例如 11-28。")
                continue
            sched = new
            print("重排：\n" + "\n".join(changes))
            print(explain(project, sched))
        elif intent.action == "export":
            files = _export(project, sched, Path(args.out or DEFAULT_OUT))
            print("已导出：\n  " + "\n  ".join(files))
        elif intent.action == "query":
            for shot, why in sched.unscheduled:
                print(f"  {shot.id}：{why}")
            if not sched.unscheduled:
                print("  当前没有排不进的镜头。")
        else:
            print("助手：我可以帮你排拍摄顺序、处理延期/下雨改期、导出通告表。你想做哪件？")


def _next_rainy(project: Project, weather: dict) -> date:
    for day in project.candidates_days():
        w = weather.get(day.isoformat())
        if w is not None and getattr(w, "is_bad", False):
            return day
    return project.start_date


def cmd_demo(args) -> int:
    from .demo import run_demo

    return run_demo(Path(args.data), offline=args.offline)


def cmd_desktop(args) -> int:
    from .desktop import main as desktop_main

    return desktop_main([])


def cmd_web(args) -> int:
    from .webapp import serve

    serve(port=args.port, open_browser=not args.no_browser)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="shotcall", description="拍摄排程工作台")
    p.add_argument("--data", default=str(DEFAULT_DATA), help="项目数据目录")
    p.add_argument("--offline", action="store_true", default=True, help="只用本地天气缓存（默认）")
    p.add_argument("--online", dest="offline", action="store_false", help="联网拉真实预报")
    p.add_argument("--strategy", default="csp", choices=["csp", "greedy"], help="排程策略")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("plan", help="整体排程")
    sp.add_argument("--export", action="store_true", help="同时导出 Excel/HTML")
    sp.add_argument("--out", default="")
    sp.set_defaults(func=cmd_plan)

    sp = sub.add_parser("export", help="导出通告表")
    sp.add_argument("--out", default="")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("rain", help="某天下雨，外景改期")
    sp.add_argument("date")
    sp.set_defaults(func=cmd_rain)

    sp = sub.add_parser("delay", help="某天推迟开拍")
    sp.add_argument("date")
    sp.add_argument("minutes", type=int, nargs="?", default=120)
    sp.set_defaults(func=cmd_delay)

    sp = sub.add_parser("chat", help="对话式使用")
    sp.add_argument("--out", default="")
    sp.set_defaults(func=cmd_chat)

    sp = sub.add_parser("demo", help="跑 5 个演示用例（课堂用）")
    sp.set_defaults(func=cmd_demo)

    sp = sub.add_parser("desktop", help="启动桌面窗口（默认入口）")
    sp.set_defaults(func=cmd_desktop)

    sp = sub.add_parser("web", help="启动网页版工作台（可选）")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--no-browser", action="store_true")
    sp.set_defaults(func=cmd_web)
    return p


def main(argv: list[str] | None = None) -> int:
    _utf8()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

