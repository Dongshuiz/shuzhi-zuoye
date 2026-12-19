"""项目库：把导入过的项目存档，随时切回。

目录结构（都在程序旁边，便于整包拷走）：
    projects/<id>/project.json ...   每个存档一份完整数据
    projects/library.json            索引（名称、时间、场次镜头数）

切换时先自动备份当前工作副本，再覆盖 data/，避免切丢东西。
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from . import db

FILES = (
    "project.json", "resources.json", "preferences.json", "weather_cache.json",
    "agenda.json", "personal.json",
    "project_memory.json", "agent_history.json", "pending_constraint.json", "undo_constraint.json",
)
OPTIONAL_STATE_FILES = (
    "project_memory.json", "agent_history.json", "pending_constraint.json", "undo_constraint.json",
)
INDEX = "library.json"
AUTOSAVE_ID = "_autosave"


class Library:
    def __init__(self, base_dir: str | Path):
        self.base = Path(base_dir)
        self.root = self.base / "projects"

    # ---- 索引 ----

    def entries(self) -> list[dict]:
        path = self.root / INDEX
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        return [e for e in data.get("entries", [])
                if e["id"] != AUTOSAVE_ID and (self.root / e["id"]).exists()]

    def _write_index(self, entries: list[dict]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / INDEX).write_text(
            json.dumps({"entries": entries}, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # ---- 存档 / 切换 ----

    def archive(self, data_dir: str | Path, name: str, autosave: bool = False) -> dict:
        data_dir = Path(data_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            db.export_json(data_dir)
        except Exception:
            pass
        stamp = datetime.now().strftime("%m%d-%H%M%S")
        slug = re.sub(r"[^\w\u4e00-\u9fa5]+", "-", name).strip("-")[:24] or "项目"
        entry_id = AUTOSAVE_ID if autosave else f"{slug}-{stamp}"
        target = self.root / entry_id
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        for f in FILES:
            src = data_dir / f
            if src.exists():
                shutil.copy2(src, target / f)

        # Output files (reference images, notes, ICS, exports) are project state
        # too. Archive them so switching projects cannot show another project's
        # references or generated notices.
        out_src = data_dir.parent / "out"
        out_dst = target / "out"
        if out_dst.exists():
            shutil.rmtree(out_dst)
        if out_src.exists():
            shutil.copytree(out_src, out_dst)

        counts = self._counts(target / "project.json")
        entry = {
            "id": entry_id,
            "name": name,
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            **counts,
        }
        others = [e for e in self.entries() if e["id"] != entry_id]
        if not autosave:
            others.insert(0, entry)
        else:
            others.append(entry)
        self._write_index(others)
        return entry

    def delete_entry(self, entry_id: str) -> bool:
        if entry_id == AUTOSAVE_ID:
            return False
        target = self.root / entry_id
        if target.exists():
            shutil.rmtree(target)
        entries = [e for e in self.entries() if e["id"] != entry_id]
        self._write_index(entries)
        return True

    def rename_entry(self, entry_id: str, name: str) -> bool:
        entries = self.entries()
        entry = next((e for e in entries if e["id"] == entry_id), None)
        if entry is None:
            return False
        name = name.strip()
        if not name:
            return False
        entry["name"] = name
        entry["title"] = name
        proj_path = self.root / entry_id / "project.json"
        if proj_path.exists():
            try:
                raw = json.loads(proj_path.read_text(encoding="utf-8"))
                raw["title"] = name
                proj_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        self._write_index(entries)
        return True

    def restore(self, entry_id: str, data_dir: str | Path) -> bool:
        source = self.root / entry_id
        if not source.exists():
            return False
        data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        # Never let project-specific agent state from the previous project leak
        # into an older archive that did not save these optional files.
        for name in OPTIONAL_STATE_FILES:
            dst = data_dir / name
            if not (source / name).exists() and dst.exists():
                try:
                    dst.unlink()
                except OSError:
                    pass
        for f in FILES:
            src = source / f
            if src.exists():
                shutil.copy2(src, data_dir / f)
        out_src = source / "out"
        out_dst = data_dir.parent / "out"
        if out_dst.exists():
            shutil.rmtree(out_dst)
        if out_src.exists():
            shutil.copytree(out_src, out_dst)
        try:
            db.sync_all_from_json(data_dir, mirror=False)
        except Exception:
            pass
        return True

    @staticmethod
    def _counts(project_file: Path) -> dict:
        try:
            raw = json.loads(project_file.read_text(encoding="utf-8"))
            return {
                "title": raw.get("title", ""),
                "scenes": len(raw.get("scenes", [])),
                "shots": len(raw.get("shots", [])),
            }
        except Exception:
            return {"title": "", "scenes": 0, "shots": 0}

    @staticmethod
    def label(entry: dict) -> str:
        title = entry.get("title") or entry.get("name", "")
        return f"{title}　{entry.get('shots', 0)}镜 · {entry.get('time', '')[5:]}"
