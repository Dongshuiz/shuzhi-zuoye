"""读写项目数据：JSON 文件即“模拟应用接口”。

真实场景里这些数据来自日历 / 待办 / 剧组通讯录；这里用 JSON 充当日历、
通告、档期的数据源，保证整条工具调用链路真实可跑。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import (
    Preferences,
    Project,
    Resource,
    Scene,
    Shot,
    Window,
    parse_date,
    parse_dt,
)
from . import db

DATA_FILES = ("project.json", "resources.json", "preferences.json")


def _read(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _windows(raw: list[dict[str, Any]] | None) -> list[Window]:
    out = []
    for w in raw or []:
        out.append(Window(parse_dt(w["start"]), parse_dt(w["end"]), w.get("note", "")))
    return out


def load_resource(kind: str, raw: dict[str, Any]) -> Resource:
    defaults = {"location": 20, "cast": 0, "prop": 0, "equipment": 20}
    return Resource(
        id=raw["id"],
        kind=kind,
        name=raw.get("name", raw["id"]),
        windows=_windows(raw.get("windows")),
        blackouts=_windows(raw.get("blackouts")),
        commute_min=int(raw.get("commute_min", defaults.get(kind, 0))),
        daily_max_min=int(raw.get("daily_max_min", 0)),
        needs_setup_min=int(raw.get("needs_setup_min", defaults.get(kind, 0))),
        note=raw.get("note", ""),
    )


def load_project(folder: str | Path) -> Project:
    """从目录加载项目；运行数据以 SQLite 为主，首次/迁移时从 JSON 导入。"""
    base = Path(folder)
    db.ensure_imported(base)
    proj, res, pref_raw = db.load_project_dicts(base)
    if not proj:
        raise FileNotFoundError(f"缺少项目数据：{base}（project.json 或 {db.DB_NAME}）")

    scenes = [
        Scene(
            id=s["id"],
            title=s.get("title", ""),
            location=s.get("location", ""),
            time_of_day=s.get("time_of_day", "day"),
            notes=s.get("notes", ""),
        )
        for s in proj.get("scenes", [])
    ]

    shots = []
    for s in proj.get("shots", []):
        shots.append(
            Shot(
                id=s["id"],
                scene=str(s.get("scene", s["id"].split("-")[0])),
                desc=s.get("desc", ""),
                size=s.get("size", ""),
                technique=s.get("technique", ""),
                movement=s.get("movement", ""),
                duration_min=int(s.get("duration_min", 20)),
                cast=list(s.get("cast", [])),
                props=list(s.get("props", [])),
                equipment=list(s.get("equipment", [])),
                daylight=s.get("daylight", ""),
                setup=s.get("setup", ""),
                location=s.get("location", ""),
                priority=int(s.get("priority", 0)),
                must_day=s.get("must_day", ""),
            )
        )

    resources: dict[str, Resource] = {}
    for kind in ("locations", "cast", "props", "equipment"):
        singular = {"locations": "location", "cast": "cast",
                    "props": "prop", "equipment": "equipment"}[kind]
        for raw in res.get(kind, []):
            r = load_resource(singular, raw)
            resources[r.id] = r

    pref = Preferences(
        day_start=pref_raw.get("day_start", "08:00"),
        day_end=pref_raw.get("day_end", "21:00"),
        lunch_start=pref_raw.get("lunch_start", "12:00"),
        lunch_end=pref_raw.get("lunch_end", "13:00"),
        buffer_min=int(pref_raw.get("buffer_min", 15)),
        max_shots_per_day=int(pref_raw.get("max_shots_per_day", 6)),
        max_major_per_day=int(pref_raw.get("max_major_per_day", 3)),
        rest_days=list(pref_raw.get("rest_days", [])),
        preferred_hours=list(pref_raw.get("preferred_hours", [])),
        no_night_weekdays=[
            int(x) for x in pref_raw.get("no_night_weekdays", [])
            if str(x).isdigit() and 0 <= int(x) <= 6
        ],
        no_shoot_weekdays=[
            int(x) for x in pref_raw.get("no_shoot_weekdays", [])
            if str(x).isdigit() and 0 <= int(x) <= 6
        ],
        no_shoot_dates=list(pref_raw.get("no_shoot_dates", [])),
        latest_wrap=str(pref_raw.get("latest_wrap", "") or ""),
        max_work_minutes_per_day=int(pref_raw.get("max_work_minutes_per_day", 0) or 0),
        max_consecutive_shoot_days=int(pref_raw.get("max_consecutive_shoot_days", 0) or 0),
        travel_min=int(pref_raw.get("travel_min", 20)),
    )

    return Project(
        title=proj.get("title", "未命名项目"),
        start_date=parse_date(proj["start_date"]),
        days=int(proj.get("days", 5)),
        scenes=scenes,
        shots=shots,
        resources=resources,
        prefs=pref,
        city=proj.get("city", ""),
        lat=float(proj.get("lat", 0.0)),
        lon=float(proj.get("lon", 0.0)),
    )


def write_json(path: str | Path, payload: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
