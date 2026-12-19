"""导入：把 Excel / Word / 文本分镜表解析成项目数据。

设计原则
--------
* 先预览、后落盘：解析结果先给用户看（识别到哪些列、几场几镜），确认才写文件。
* 不猜太狠：列名对不上就留空并给 warning，不把"备注"硬塞进"画面"。
* 不认识的名字一律新建资源，不丢镜头。
* 写盘前备份 .bak，解析失败绝不覆盖原数据。
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import db

# 列名 → 字段（按优先级）
COLUMN_ALIASES: dict[str, list[str]] = {
    "scene": ["场次", "场号", "场", "场景号", "场序"],
    "shot": ["镜号", "镜头号", "镜头", "编号", "序号"],
    "size": ["景别"],
    "technique": ["拍摄手法", "手法", "运镜", "镜头运动"],
    "desc": ["画面", "画面内容", "内容", "描述", "镜头内容", "备注内容"],
    "minutes": ["时长", "预计时长", "分钟", "耗时"],
    "location": ["场地", "地点", "场景地", "拍摄地"],
    "cast": ["演员", "人物", "角色", "出镜"],
    "props": ["道具"],
    "equipment": ["器材", "设备", "辅助器材"],
    "light": ["光线", "时段", "日夜", "白天/黑夜"],
    "setup": ["机位", "机位组", "组"],
    "priority": ["优先级", "重要程度"],
}

RESOURCE_ALIASES: dict[str, list[str]] = {
    "name": ["名称", "资源", "资源名称", "名字"],
    "kind": ["类型", "类别", "种类"],
    "start": ["开始", "起始", "起", "开始时间", "可用开始"],
    "end": ["结束", "截止", "止", "结束时间", "可用结束"],
    "note": ["备注", "说明"],
}

KIND_MAP = {"场地": "location", "地点": "location", "场景": "location",
            "演员": "cast", "人物": "cast",
            "道具": "prop", "器材": "equipment", "设备": "equipment"}

DAYLIGHT_MAP = {"日": "day", "白天": "day", "昼": "day", "日戏": "day",
                "夜": "night", "晚上": "night", "夜戏": "night",
                "黄昏": "golden", "清晨": "golden", "黎明": "golden", "黄金时刻": "golden"}


@dataclass
class ParsedShot:
    scene: str
    shot: str
    size: str = ""
    technique: str = ""
    desc: str = ""
    minutes: int = 20
    location: str = ""
    cast: list[str] = field(default_factory=list)
    props: list[str] = field(default_factory=list)
    equipment: list[str] = field(default_factory=list)
    light: str = ""
    setup: str = ""
    priority: int = 0


@dataclass
class ParseResult:
    kind: str                       # shots | resources
    headers: list[str] = field(default_factory=list)
    mapping: dict[str, str] = field(default_factory=dict)     # 字段 → 原列名
    rows: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    resource_windows: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> str:
        if self.kind == "shots":
            scenes = {r["scene"] for r in self.rows}
            return f"识别到 {len(scenes)} 场 / {len(self.rows)} 镜"
        return f"识别到 {len(self.rows)} 条资源档期"


# ------------------------------------------------------------------ 表格解析

def _norm(s: Any) -> str:
    return re.sub(r"\s+", "", str(s or "")).strip()


def _match_header(row: list[str], aliases: dict[str, list[str]]) -> dict[str, int]:
    found: dict[str, int] = {}
    for idx, cell in enumerate(row):
        name = _norm(cell)
        for key, words in aliases.items():
            if key in found:
                continue
            if any(w in name for w in words):
                found[key] = idx
                break
    return found


def _find_header(rows: list[list[str]], aliases: dict[str, list[str]], need: int = 3) -> tuple[int, dict[str, int]]:
    for i, row in enumerate(rows[:15]):
        m = _match_header(row, aliases)
        if len(m) >= need:
            return i, m
    return -1, {}


def _split_names(value: str) -> list[str]:
    parts = re.split(r"[、,，/;；\s]+", str(value or ""))
    return [p for p in (x.strip() for x in parts) if p]


def _clean_scene(value: str) -> str:
    v = _norm(value)
    m = re.search(r"(\d+)", v)
    return str(int(m.group(1))) if m else v


def _clean_shot(value: str, scene: str) -> str:
    v = _norm(value)
    m = re.search(r"(\d+)\s*[-－]\s*(\d+)", v)
    if m:
        return f"{int(m.group(1))}-{int(m.group(2))}"
    m = re.match(r"^(\d+)$", v)
    if m:
        return f"{scene}-{int(m.group(1))}"
    return v


def _minutes(value: str, warn: list[str]) -> int:
    m = re.search(r"(\d+)", str(value or ""))
    if not m:
        return 20
    n = int(m.group(1))
    if n > 600:
        warn.append(f"时长 {n} 分钟看起来太大，按 20 分钟处理")
        return 20
    return max(5, n)


def parse_rows(rows: list[list[str]]) -> ParseResult:
    """从二维表解析镜头。行里允许有空行、合并单元格留下的空值。"""
    header_idx, mapping = _find_header(rows, COLUMN_ALIASES, need=3)
    warnings: list[str] = []
    if header_idx < 0:
        return ParseResult(kind="shots", warnings=["没找到表头，至少要有「场次」「镜号」「画面」这类列名"])

    headers = [str(c or "") for c in rows[header_idx]]
    mapping_names = {k: headers[i] for k, i in mapping.items()}

    shots: list[ParsedShot] = []
    last_scene = "1"
    for raw in rows[header_idx + 1:]:
        cells = [str(c or "").strip() for c in raw]
        if not any(cells):
            continue
        if _norm(cells[0]).lower() in ("合计", "总计", "小计"):
            continue

        def get(key: str) -> str:
            idx = mapping.get(key)
            return cells[idx] if idx is not None and idx < len(cells) else ""

        scene = _clean_scene(get("scene")) or last_scene
        last_scene = scene
        shot = _clean_shot(get("shot"), scene)
        desc = get("desc")
        if not shot and not desc:
            continue
        if not shot:
            shot = f"{scene}-{len([s for s in shots if s.scene == scene]) + 1}"

        light_raw = _norm(get("light"))
        light = next((v for k, v in DAYLIGHT_MAP.items() if k in light_raw), "")

        shots.append(
            ParsedShot(
                scene=scene,
                shot=shot,
                size=_norm(get("size")),
                technique=_norm(get("technique")),
                desc=desc or "（未填写画面内容）",
                minutes=_minutes(get("minutes"), warnings),
                location=_norm(get("location")),
                cast=_split_names(get("cast")),
                props=_split_names(get("props")),
                equipment=_split_names(get("equipment")),
                light=light,
                setup=_norm(get("setup")),
                priority=1 if "重要" in get("priority") or "高" in get("priority") else 0,
            )
        )

    if not shots:
        warnings.append("表头找到了，但没解析出镜头行")

    payload = [
        {
            "scene": s.scene, "shot": s.shot, "size": s.size, "technique": s.technique,
            "desc": s.desc, "minutes": s.minutes, "location": s.location,
            "cast": s.cast, "props": s.props, "equipment": s.equipment,
            "light": s.light, "setup": s.setup, "priority": s.priority,
        }
        for s in shots
    ]
    return ParseResult(kind="shots", headers=headers, mapping=mapping_names, rows=payload, warnings=warnings)


# ------------------------------------------------------------------ 文件入口

def parse_xlsx(data: bytes) -> ParseResult:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), data_only=True)
    best: ParseResult | None = None
    for ws in wb.worksheets:
        rows = [[c for c in row] for row in ws.iter_rows(values_only=True)]
        result = parse_rows(rows)
        if result.rows and (best is None or len(result.rows) > len(best.rows)):
            best = result
    return best or ParseResult(kind="shots", warnings=["这个 Excel 里没有可用的分镜表"])


def parse_docx(data: bytes) -> ParseResult:
    import docx

    doc = docx.Document(io.BytesIO(data))
    best: ParseResult | None = None
    for table in doc.tables:
        rows = [[cell.text for cell in row.cells] for row in table.rows]
        result = parse_rows(rows)
        if result.rows and (best is None or len(result.rows) > len(best.rows)):
            best = result
    if best and best.rows:
        return best

    # 没有表格：尝试按「1-1 全景 固定 画面描述」这种一行一镜的文本解析
    lines = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    rows = []
    for line in lines:
        m = re.match(r"^(\d+)\s*[-－]\s*(\d+)\s+(.*)$", line)
        if not m:
            continue
        rest = m.group(3).split()
        size = rest[0] if rest else ""
        tech = rest[1] if len(rest) > 1 else ""
        desc = " ".join(rest[2:]) if len(rest) > 2 else ""
        rows.append([m.group(1), f"{m.group(1)}-{m.group(2)}", size, tech, desc])
    if rows:
        result = parse_rows([["场次", "镜号", "景别", "拍摄手法", "画面"]] + rows)
        result.warnings.append("文档里没有表格，按“1-1 全景 固定 内容”的行格式解析")
        return result
    return ParseResult(kind="shots", warnings=["这个 Word 里既没有分镜表，也没有可识别的镜号行"])


def parse_text(data: bytes) -> ParseResult:
    text = data.decode("utf-8-sig", errors="replace")
    if "," in text.splitlines()[0] and "场" not in text[:20]:
        rows = [row for row in csv.reader(io.StringIO(text))]
    else:
        rows = [[c for c in line.split("\t")] for line in text.splitlines()]
    result = parse_rows(rows)
    if not result.rows:
        # 一行一镜：1-1 全景 固定 描述
        rows = []
        for line in text.splitlines():
            m = re.match(r"^(\d+)\s*[-－]\s*(\d+)\s*(.*)$", line.strip())
            if m:
                rows.append([m.group(1), f"{m.group(1)}-{m.group(2)}", m.group(3)])
        if rows:
            result = parse_rows([["场次", "镜号", "画面"]] + rows)
    return result


def parse_upload(filename: str, data: bytes) -> ParseResult:
    suffix = Path(filename).suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return parse_xlsx(data)
    if suffix == ".docx":
        return parse_docx(data)
    if suffix in (".txt", ".csv", ".tsv", ".md"):
        return parse_text(data)
    if suffix == ".doc":
        return ParseResult(kind="shots", warnings=["不支持老式 .doc，请另存为 .docx 再导入"])
    return ParseResult(kind="shots", warnings=[f"不支持的文件类型：{suffix or '未知'}"])


# ------------------------------------------------------------------ 资源档期

def parse_resource_rows(rows: list[list[str]]) -> ParseResult:
    header_idx, mapping = _find_header(rows, RESOURCE_ALIASES, need=2)
    if header_idx < 0:
        return ParseResult(kind="resources", warnings=["没找到档期表头，至少需要「名称」「开始」「结束」"])
    headers = [str(c or "") for c in rows[header_idx]]
    names = {k: headers[i] for k, i in mapping.items()}

    out = []
    warnings: list[str] = []
    for raw in rows[header_idx + 1:]:
        cells = [str(c or "").strip() for c in raw]
        if not any(cells):
            continue

        def get(key: str) -> str:
            idx = mapping.get(key)
            return cells[idx] if idx is not None and idx < len(cells) else ""

        name = str(get("name")).strip()
        if not name:
            continue
        kind = KIND_MAP.get(_norm(get("kind")), "")
        start, end = str(get("start")).strip(), str(get("end")).strip()
        if not start or not end:
            warnings.append(f"{name} 缺少起止时间，跳过")
            continue
        if kind == "":
            warnings.append(f"{name} 没写类型（场地/演员/道具/器材），按道具处理")
            kind = "prop"
        out.append({"name": name, "kind": kind, "start": _iso(start), "end": _iso(end), "note": get("note")})

    return ParseResult(kind="resources", headers=headers, mapping=names, rows=out, warnings=warnings)


def _iso(value: str) -> str:
    value = str(value or "").replace("T", " ").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}\d{2}:\d{2}$", value):
        value = value[:10] + " " + value[10:]
    for fmt in ("%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%Y-%m-%d", "%m-%d %H:%M"):
        try:
            dt = datetime.strptime(value.strip(), fmt)
            if fmt == "%m-%d %H:%M":
                dt = dt.replace(year=datetime.now().year)
            return dt.strftime("%Y-%m-%dT%H:%M")
        except ValueError:
            continue
    return value


def parse_resource_upload(filename: str, data: bytes) -> ParseResult:
    suffix = Path(filename).suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), data_only=True)
        best: ParseResult | None = None
        for ws in wb.worksheets:
            rows = [[c for c in row] for row in ws.iter_rows(values_only=True)]
            result = parse_resource_rows(rows)
            if result.rows and (best is None or len(result.rows) > len(best.rows)):
                best = result
        return best or ParseResult(kind="resources", warnings=["Excel 里没有可用的档期表"])
    return ParseResult(kind="resources", warnings=["档期表目前支持 .xlsx"])


# ------------------------------------------------------------------ 落盘

def _backup(path: Path) -> None:
    if path.exists():
        shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))


def apply_shots(parsed: ParseResult, data_dir: Path, title: str = "",
                resource_windows: list[dict] | None = None) -> dict:
    data_dir = Path(data_dir)
    project_path = data_dir / "project.json"
    resources_path = data_dir / "resources.json"
    proj = json.loads(project_path.read_text(encoding="utf-8"))
    res = json.loads(resources_path.read_text(encoding="utf-8"))

    # 名称 → 资源 id
    by_name: dict[str, str] = {}
    id_of: dict[str, str] = {}
    for kind, key in (("location", "locations"), ("cast", "cast"), ("prop", "props"), ("equipment", "equipment")):
        for item in res.get(key, []):
            by_name[f"{kind}:{item['name']}"] = item["id"]
            by_name.setdefault(item["name"], item["id"])

    def ensure(name: str, kind: str) -> str:
        key = f"{kind}:{name}"
        if key in by_name:
            return by_name[key]
        prefix = {"location": "L", "cast": "C", "prop": "P", "equipment": "E"}[kind]
        key_name = {"location": "locations", "cast": "cast", "prop": "props", "equipment": "equipment"}[kind]
        existing = list(res.get(key_name, []))
        rid = f"{prefix}{len(existing) + 1}"
        while rid in {i["id"] for i in existing}:
            rid += "x"
        item = {"id": rid, "name": name, "windows": [], "note": "导入时新建"}
        res.setdefault(key_name, []).append(item)
        by_name[key] = rid
        by_name.setdefault(name, rid)
        id_of[rid] = name
        return rid

    scenes: dict[str, dict] = {}
    shots = []
    for i, row in enumerate(parsed.rows):
        scene_id = row["scene"]
        loc_name = row["location"] or "未指定场地"
        loc_id = ensure(loc_name, "location")
        scenes.setdefault(scene_id, {"id": scene_id, "title": f"第{scene_id}场",
                                     "location": loc_id,
                                     "time_of_day": "night" if row["light"] == "night" else "day",
                                     "notes": ""})
        shots.append({
            "id": row["shot"],
            "scene": scene_id,
            "desc": row["desc"],
            "size": row["size"],
            "technique": row["technique"],
            "movement": "",
            "duration_min": row["minutes"],
            "location": loc_id,
            "cast": [ensure(n, "cast") for n in row["cast"]],
            "props": [ensure(n, "prop") for n in row["props"]],
            "equipment": [ensure(n, "equipment") for n in row["equipment"]],
            "daylight": row["light"],
            "setup": row["setup"],
            "priority": row["priority"],
            "must_day": "",
        })

    for item in resource_windows or []:
        kind_raw = str(item.get("kind") or "").strip()
        kind = KIND_MAP.get(kind_raw, kind_raw)
        name = str(item.get("name") or "").strip()
        start = str(item.get("start") or "").strip()
        end = str(item.get("end") or "").strip()
        if kind not in ("location", "cast", "prop", "equipment") or not name or not start or not end:
            continue
        rid = ensure(name, kind)
        key_name = {"location": "locations", "cast": "cast", "prop": "props", "equipment": "equipment"}[kind]
        target = next((x for x in res.get(key_name, []) if x.get("id") == rid), None)
        if target is None:
            continue
        windows = target.setdefault("windows", [])
        if {"start": start, "end": end} not in windows:
            windows.append({"start": start, "end": end})

    _backup(project_path)
    _backup(resources_path)
    proj["title"] = title or proj.get("title") or "未命名项目"
    proj["scenes"] = list(scenes.values())
    proj["shots"] = shots
    project_path.write_text(json.dumps(proj, ensure_ascii=False, indent=2), encoding="utf-8")
    resources_path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    db.sync_project_from_json(data_dir)

    return {"scenes": len(scenes), "shots": len(shots), "new_resources": len(id_of), "title": proj["title"]}


def apply_resources(parsed: ParseResult, data_dir: Path) -> dict:
    data_dir = Path(data_dir)
    path = data_dir / "resources.json"
    res = json.loads(path.read_text(encoding="utf-8"))
    key_of = {"location": "locations", "cast": "cast", "prop": "props", "equipment": "equipment"}

    updated = 0
    for row in parsed.rows:
        key = key_of[row["kind"]]
        target = next((x for x in res.get(key, []) if x["name"] == row["name"]), None)
        window = {"start": row["start"], "end": row["end"]}
        if target:
            target["windows"] = [window]
            updated += 1
        else:
            prefix = {"location": "L", "cast": "C", "prop": "P", "equipment": "E"}[row["kind"]]
            rid = f"{prefix}{len(res.get(key, [])) + 1}"
            res.setdefault(key, []).append({"id": rid, "name": row["name"], "windows": [window], "note": row.get("note", "导入")})
            updated += 1

    _backup(path)
    path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    db.sync_project_from_json(data_dir)
    return {"updated": updated}


# ------------------------------------------------------------------ 模板

def build_template() -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "分镜表"
    headers = ["场次", "镜号", "景别", "拍摄手法", "画面内容", "时长（分钟）", "场地", "演员", "道具", "器材", "光线"]
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E79")
    ws.append([1, "1-1", "全景", "固定", "林拖着行李箱走进老巷", 40, "城南老巷", "林（男主）", "旧行李箱", "", "日"])
    ws.append([1, "1-2", "中景", "手持", "林停步看旧照片", 30, "城南老巷", "林（男主）", "", "稳定器", "日"])
    ws.append([2, "2-1", "全景", "固定", "两人对坐，灯下沉默", 45, "出租屋", "林（男主）、周（女主）", "", "", "夜"])
    widths = [6, 8, 8, 10, 34, 12, 14, 20, 12, 12, 8]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = "A2"

    ws2 = wb.create_sheet("档期表")
    ws2.append(["名称", "类型", "开始", "结束", "备注"])
    for c in ws2[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="B45309")
    ws2.append(["城南老巷", "场地", "2026-11-25 08:00", "2026-11-25 18:00", "需报备"])
    ws2.append(["林（男主）", "演员", "2026-11-25 08:00", "2026-11-27 20:00", "27 号晚收工"])
    ws2.append(["婚戒（定制）", "道具", "2026-11-28 08:00", "2026-11-28 20:00", "28 号完工"])
    for i, w in enumerate([18, 8, 18, 18, 20], start=1):
        ws2.column_dimensions[ws2.cell(row=1, column=i).column_letter].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
