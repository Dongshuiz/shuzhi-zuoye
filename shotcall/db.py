"""本地 SQLite 存储：运行数据以数据库为主，JSON 同步镜像用于导入/导出/项目库。

表：
  projects        项目元信息 + 偏好（preferences_json）
  scenes          场次
  shots           镜头
  resources       场地/演员/道具/器材及档期
  agenda_items    编导日程
  tasks           个人任务
  profile         个性化记忆键值
  history         操作记录
  meta            元数据（版本、上次快照）

data/shotcall.db 保存全部运行数据；data/*.json 是镜像，便于项目库切换和外部查看。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ID = "current"
DB_NAME = "shotcall.db"
SCHEMA_VERSION = 1


def db_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / DB_NAME


def _connect(data_dir: str | Path) -> sqlite3.Connection:
    path = db_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def init(data_dir: str | Path) -> None:
    conn = _connect(data_dir)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                title TEXT,
                start_date TEXT,
                days INTEGER,
                city TEXT,
                lat REAL,
                lon REAL,
                preferences_json TEXT,
                updated_at TEXT
            );
            CREATE TABLE IF NOT EXISTS scenes (
                project_id TEXT,
                scene_id TEXT,
                title TEXT,
                location TEXT,
                time_of_day TEXT,
                notes TEXT,
                PRIMARY KEY (project_id, scene_id)
            );
            CREATE TABLE IF NOT EXISTS shots (
                project_id TEXT,
                shot_id TEXT,
                scene TEXT,
                description TEXT,
                size TEXT,
                technique TEXT,
                movement TEXT,
                duration_min INTEGER,
                cast_json TEXT,
                props_json TEXT,
                equipment_json TEXT,
                daylight TEXT,
                setup TEXT,
                location TEXT,
                priority INTEGER,
                must_day TEXT,
                PRIMARY KEY (project_id, shot_id)
            );
            CREATE TABLE IF NOT EXISTS resources (
                project_id TEXT,
                resource_id TEXT,
                kind TEXT,
                name TEXT,
                windows_json TEXT,
                blackouts_json TEXT,
                commute_min INTEGER,
                daily_max_min INTEGER,
                needs_setup_min INTEGER,
                note TEXT,
                PRIMARY KEY (project_id, resource_id)
            );
            CREATE TABLE IF NOT EXISTS agenda_items (
                id TEXT PRIMARY KEY,
                title TEXT,
                date TEXT,
                start TEXT,
                end TEXT,
                category TEXT,
                priority INTEGER,
                location TEXT,
                note TEXT,
                done INTEGER,
                tags_json TEXT
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                title TEXT,
                kind TEXT,
                category TEXT,
                due_date TEXT,
                due_time TEXT,
                duration_min INTEGER,
                priority INTEGER,
                status TEXT,
                scheduled_start TEXT,
                scheduled_end TEXT,
                location TEXT,
                people TEXT,
                dependencies_json TEXT,
                checklist_json TEXT,
                note TEXT,
                source TEXT,
                created_at TEXT,
                remind_at TEXT
            );
            CREATE TABLE IF NOT EXISTS profile (
                key TEXT PRIMARY KEY,
                value_json TEXT
            );
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                time TEXT,
                action TEXT,
                detail TEXT
            );
            """
        )
        try:
            conn.execute("ALTER TABLE resources ADD COLUMN blackouts_json TEXT")
        except sqlite3.OperationalError:
            pass
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()
    finally:
        conn.close()


def _read_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


# ------------------------------------------------------------------ 项目

def save_project_dicts(data_dir: str | Path, proj: dict, res: dict, pref: dict, mirror: bool = True) -> None:
    init(data_dir)
    conn = _connect(data_dir)
    try:
        conn.execute("DELETE FROM shots WHERE project_id=?", (PROJECT_ID,))
        conn.execute("DELETE FROM scenes WHERE project_id=?", (PROJECT_ID,))
        conn.execute("DELETE FROM resources WHERE project_id=?", (PROJECT_ID,))
        conn.execute(
            "INSERT OR REPLACE INTO projects(id, title, start_date, days, city, lat, lon, preferences_json, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (
                PROJECT_ID, proj.get("title", ""), proj.get("start_date", ""), int(proj.get("days", 5)),
                proj.get("city", ""), float(proj.get("lat", 0.0)), float(proj.get("lon", 0.0)),
                json.dumps(pref, ensure_ascii=False), datetime.now().isoformat(timespec="seconds"),
            ),
        )
        for s in proj.get("scenes", []):
            conn.execute(
                "INSERT OR REPLACE INTO scenes(project_id, scene_id, title, location, time_of_day, notes) VALUES(?,?,?,?,?,?)",
                (PROJECT_ID, str(s.get("id", "")), s.get("title", ""), s.get("location", ""),
                 s.get("time_of_day", "day"), s.get("notes", "")),
            )
        for s in proj.get("shots", []):
            conn.execute(
                "INSERT OR REPLACE INTO shots(project_id, shot_id, scene, description, size, technique, movement,"
                " duration_min, cast_json, props_json, equipment_json, daylight, setup, location, priority, must_day)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    PROJECT_ID, str(s.get("id", "")), str(s.get("scene", "")), s.get("desc", ""),
                    s.get("size", ""), s.get("technique", ""), s.get("movement", ""),
                    int(s.get("duration_min", 20)),
                    json.dumps(s.get("cast", []), ensure_ascii=False),
                    json.dumps(s.get("props", []), ensure_ascii=False),
                    json.dumps(s.get("equipment", []), ensure_ascii=False),
                    s.get("daylight", ""), s.get("setup", ""), s.get("location", ""),
                    int(s.get("priority", 0)), s.get("must_day", ""),
                ),
            )
        for kind, items in res.items():
            singular = {"locations": "location", "cast": "cast", "props": "prop", "equipment": "equipment"}.get(kind)
            if not singular:
                continue
            for r in items:
                conn.execute(
                    "INSERT OR REPLACE INTO resources(project_id, resource_id, kind, name, windows_json,"
                    " blackouts_json, commute_min, daily_max_min, needs_setup_min, note)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        PROJECT_ID, str(r.get("id", "")), singular, r.get("name", ""),
                        json.dumps(r.get("windows", []), ensure_ascii=False),
                        json.dumps(r.get("blackouts", []), ensure_ascii=False),
                        int(r.get("commute_min", 20 if singular == "location" else 0)),
                        int(r.get("daily_max_min", 0)),
                        int(r.get("needs_setup_min", 20 if singular == "equipment" else 0)),
                        r.get("note", ""),
                    ),
                )
        conn.commit()
    finally:
        conn.close()
    if mirror:
        _write_json(Path(data_dir) / "project.json", proj)
        _write_json(Path(data_dir) / "resources.json", res)
        _write_json(Path(data_dir) / "preferences.json", pref)


def load_project_dicts(data_dir: str | Path) -> tuple[dict, dict, dict]:
    base = Path(data_dir)
    init(base)
    conn = _connect(base)
    try:
        row = conn.execute("SELECT * FROM projects WHERE id=?", (PROJECT_ID,)).fetchone()
        if row is None:
            conn.close()
            return {}, {}, {}
        pref = json.loads(row["preferences_json"] or "{}")
        scenes = [dict(r) for r in conn.execute(
            "SELECT scene_id, title, location, time_of_day, notes FROM scenes WHERE project_id=?", (PROJECT_ID,))]
        shots = [dict(r) for r in conn.execute(
            "SELECT shot_id, scene, description, size, technique, movement, duration_min, cast_json, props_json,"
            " equipment_json, daylight, setup, location, priority, must_day FROM shots WHERE project_id=?",
            (PROJECT_ID,))]
        resources_rows = [dict(r) for r in conn.execute(
            "SELECT resource_id, kind, name, windows_json, blackouts_json, commute_min, daily_max_min,"
            " needs_setup_min, note FROM resources WHERE project_id=?", (PROJECT_ID,))]
        res: dict = {"locations": [], "cast": [], "props": [], "equipment": []}
        for r in resources_rows:
            key = {"location": "locations", "cast": "cast", "prop": "props", "equipment": "equipment"}[r["kind"]]
            item = {
                "id": r["resource_id"], "name": r["name"],
                "windows": json.loads(r["windows_json"] or "[]"),
                "blackouts": json.loads(r.get("blackouts_json") or "[]"),
                "commute_min": r["commute_min"], "daily_max_min": r["daily_max_min"],
                "needs_setup_min": r["needs_setup_min"], "note": r["note"],
            }
            res[key].append(item)
        proj = {
            "title": row["title"], "start_date": row["start_date"], "days": row["days"],
            "city": row["city"], "lat": row["lat"], "lon": row["lon"],
            "scenes": [{
                "id": s["scene_id"], "title": s["title"], "location": s["location"],
                "time_of_day": s["time_of_day"], "notes": s["notes"],
            } for s in scenes],
            "shots": [{
                "id": s["shot_id"], "scene": s["scene"], "desc": s["description"], "size": s["size"],
                "technique": s["technique"], "movement": s["movement"], "duration_min": s["duration_min"],
                "cast": json.loads(s["cast_json"] or "[]"), "props": json.loads(s["props_json"] or "[]"),
                "equipment": json.loads(s["equipment_json"] or "[]"), "daylight": s["daylight"],
                "setup": s["setup"], "location": s["location"], "priority": s["priority"],
                "must_day": s["must_day"],
            } for s in shots],
        }
        return proj, res, pref
    finally:
        conn.close()


def sync_project_from_json(data_dir: str | Path, mirror: bool = False) -> bool:
    base = Path(data_dir)
    proj = _read_json(base / "project.json")
    res = _read_json(base / "resources.json")
    pref = _read_json(base / "preferences.json")
    if proj is None or res is None or pref is None:
        return False
    save_project_dicts(base, proj, res, pref, mirror=mirror)
    return True


# ------------------------------------------------------------------ 日程

def save_agenda_items(data_dir: str | Path, items: list[dict], mirror: bool = True) -> None:
    init(data_dir)
    conn = _connect(data_dir)
    try:
        conn.execute("DELETE FROM agenda_items")
        for x in items:
            conn.execute(
                "INSERT OR REPLACE INTO agenda_items(id, title, date, start, end, category, priority, location, note, done, tags_json)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (x.get("id"), x.get("title", ""), x.get("date", ""), x.get("start", ""), x.get("end", ""),
                 x.get("category", "个人"), int(x.get("priority", 1)), x.get("location", ""), x.get("note", ""),
                 1 if x.get("done") else 0, json.dumps(x.get("tags", []), ensure_ascii=False)),
            )
        conn.commit()
    finally:
        conn.close()
    if mirror:
        _write_json(Path(data_dir) / "agenda.json", {"items": items})


def load_agenda_items(data_dir: str | Path) -> list[dict]:
    init(data_dir)
    conn = _connect(data_dir)
    try:
        rows = conn.execute("SELECT * FROM agenda_items ORDER BY date, start").fetchall()
        return [{
            "id": r["id"], "title": r["title"], "date": r["date"], "start": r["start"], "end": r["end"],
            "category": r["category"], "priority": r["priority"], "location": r["location"],
            "note": r["note"], "done": bool(r["done"]), "tags": json.loads(r["tags_json"] or "[]"),
        } for r in rows]
    finally:
        conn.close()


def sync_agenda_from_json(data_dir: str | Path, mirror: bool = False) -> None:
    raw = _read_json(Path(data_dir) / "agenda.json")
    if raw is None:
        return
    save_agenda_items(data_dir, raw.get("items", []), mirror=mirror)


# ------------------------------------------------------------------ 个人事务

def save_personal(data_dir: str | Path, data: dict, mirror: bool = True) -> None:
    init(data_dir)
    conn = _connect(data_dir)
    try:
        conn.execute("DELETE FROM tasks")
        for x in data.get("tasks", []):
            conn.execute(
                "INSERT OR REPLACE INTO tasks(id, title, kind, category, due_date, due_time, duration_min, priority,"
                " status, scheduled_start, scheduled_end, location, people, dependencies_json, checklist_json,"
                " note, source, created_at, remind_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    x.get("id"), x.get("title", ""), x.get("kind", "任务"), x.get("category", "个人"),
                    x.get("due_date", ""), x.get("due_time", ""), int(x.get("duration_min", 30)),
                    int(x.get("priority", 1)), x.get("status", "待办"), x.get("scheduled_start", ""),
                    x.get("scheduled_end", ""), x.get("location", ""), x.get("people", ""),
                    json.dumps(x.get("dependencies", []), ensure_ascii=False),
                    json.dumps(x.get("checklist", []), ensure_ascii=False),
                    x.get("note", ""), x.get("source", ""), x.get("created_at", ""), x.get("remind_at", ""),
                ),
            )
        conn.execute("DELETE FROM profile")
        for k, v in (data.get("profile") or {}).items():
            conn.execute("INSERT OR REPLACE INTO profile(key, value_json) VALUES(?,?)",
                         (k, json.dumps(v, ensure_ascii=False)))
        conn.execute("DELETE FROM history")
        for h in data.get("history", []):
            conn.execute("INSERT INTO history(time, action, detail) VALUES(?,?,?)",
                         (h.get("time", ""), h.get("action", ""), h.get("detail", "")))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('last_snapshot', ?)",
                     (json.dumps(data.get("last_snapshot"), ensure_ascii=False),))
        conn.commit()
    finally:
        conn.close()
    if mirror:
        _write_json(Path(data_dir) / "personal.json", data)


def load_personal(data_dir: str | Path) -> dict:
    init(data_dir)
    conn = _connect(data_dir)
    try:
        tasks = [{
            "id": r["id"], "title": r["title"], "kind": r["kind"], "category": r["category"],
            "due_date": r["due_date"], "due_time": r["due_time"], "duration_min": r["duration_min"],
            "priority": r["priority"], "status": r["status"], "scheduled_start": r["scheduled_start"],
            "scheduled_end": r["scheduled_end"], "location": r["location"], "people": r["people"],
            "dependencies": json.loads(r["dependencies_json"] or "[]"),
            "checklist": json.loads(r["checklist_json"] or "[]"),
            "note": r["note"], "source": r["source"], "created_at": r["created_at"], "remind_at": r["remind_at"],
        } for r in conn.execute("SELECT * FROM tasks")]
        profile = {r["key"]: json.loads(r["value_json"] or "null") for r in conn.execute("SELECT key, value_json FROM profile")}
        history = [{"time": r["time"], "action": r["action"], "detail": r["detail"]}
                   for r in conn.execute("SELECT time, action, detail FROM history ORDER BY id")]
        snap_row = conn.execute("SELECT value FROM meta WHERE key='last_snapshot'").fetchone()
        snap = json.loads(snap_row["value"]) if snap_row and snap_row["value"] else None
        return {"profile": profile, "tasks": tasks, "history": history, "last_snapshot": snap}
    finally:
        conn.close()


def sync_personal_from_json(data_dir: str | Path, mirror: bool = False) -> None:
    raw = _read_json(Path(data_dir) / "personal.json")
    if raw is None:
        return
    save_personal(data_dir, raw, mirror=mirror)


def export_json(data_dir: str | Path) -> None:
    """把数据库内容导出为 JSON 镜像（项目库存档前调用）。"""
    base = Path(data_dir)
    proj, res, pref = load_project_dicts(base)
    if proj:
        _write_json(base / "project.json", proj)
        _write_json(base / "resources.json", res)
        _write_json(base / "preferences.json", pref)
    _write_json(base / "agenda.json", {"items": load_agenda_items(base)})
    _write_json(base / "personal.json", load_personal(base))


def sync_all_from_json(data_dir: str | Path, mirror: bool = False) -> None:
    sync_project_from_json(data_dir, mirror=mirror)
    sync_agenda_from_json(data_dir, mirror=mirror)
    sync_personal_from_json(data_dir, mirror=mirror)


def ensure_imported(data_dir: str | Path) -> None:
    """首次运行 / 从旧 JSON 升级：把 JSON 导入数据库。"""
    base = Path(data_dir)
    init(base)
    conn = _connect(base)
    try:
        has_project = conn.execute("SELECT 1 FROM projects WHERE id=? LIMIT 1", (PROJECT_ID,)).fetchone() is not None
        has_agenda = conn.execute("SELECT 1 FROM agenda_items LIMIT 1").fetchone() is not None
        has_tasks = conn.execute("SELECT 1 FROM tasks LIMIT 1").fetchone() is not None
    finally:
        conn.close()
    if not has_project:
        sync_project_from_json(base, mirror=False)
    if not has_agenda:
        sync_agenda_from_json(base, mirror=False)
    if not has_tasks:
        sync_personal_from_json(base, mirror=False)
