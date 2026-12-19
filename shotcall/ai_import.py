"""AI 自由格式剧本/分镜导入：从 Word / PDF / 纯文本中抽取镜头结构。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .importer import ParseResult

MAX_CHARS = 30000


def read_document(path: str | Path) -> str:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in (".txt", ".md", ".csv", ".fountain"):
        raw = path.read_bytes()
        for encoding in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")
    if suffix == ".fdx":
        from xml.etree import ElementTree as ET

        raw = path.read_bytes()
        root = ET.fromstring(raw)
        parts = []
        for el in root.iter():
            tag = el.tag.split("}")[-1]
            if tag in ("Text", "SceneHeading") and el.text and el.text.strip():
                parts.append(el.text.strip())
        return "\n".join(parts)
    if suffix == ".docx":
        from docx import Document

        doc = Document(str(path))
        parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    parts.append(" | ".join(cells))
        return "\n".join(parts)
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    raise ValueError("AI 导入支持 .docx / .pdf / .txt / .md")


PROMPT = """你是短片/影视分镜统筹。请把用户提供的剧本文本或分镜草稿整理成可排程的结构化镜头清单。
只输出一个 JSON 对象，不要 markdown 代码块，不要解释。格式：
{
  "title": "片名，文本没有就给空字符串",
  "shots": [
    {
      "scene": "场次编号，如 1",
      "shot": "镜号，如 1-1",
      "size": "景别：远景/全景/中景/近景/特写之一",
      "technique": "拍摄手法：固定/手持/滑轨/稳定器/摇臂/航拍/威亚之一",
      "desc": "画面内容",
      "minutes": 20,
      "location": "场地名称",
      "cast": ["演员或角色名"],
      "props": ["道具名"],
      "equipment": ["器材名"],
      "light": "day/night/golden 之一",
      "setup": "",
      "priority": 0
    }
  ]
}
规则：
- 不编造文本里没有的场地、人物、道具；不确定就留空。
- 没有明确镜号时，按场次顺序补 1-1、1-2、2-1。
- 一个镜头拆一行，尽量把描述完整写进 desc。
- minutes 是预计分钟数整数；没有依据给 20。
- 文本中有临时可用时间/演员档期，可另给 "resources": [{"name":"", "kind":"location|cast|prop|equipment", "start":"YYYY-MM-DDTHH:MM", "end":"YYYY-MM-DDTHH:MM"}]；没有就省略。
"""


def extract_shots(text: str, provider, filename: str = "") -> tuple[str, ParseResult]:
    text = (text or "").strip()
    if not text:
        raise ValueError("文档没有可提取的文字")
    content = provider.complete_text([
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": f"文件名：{filename}\n\n{text[:MAX_CHARS]}"},
    ])
    start = content.find("{")
    end = content.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型没有返回 JSON：" + content[:300])
    payload = json.loads(content[start:end + 1])
    shots = payload.get("shots") if isinstance(payload, dict) else None
    if not isinstance(shots, list) or not shots:
        raise ValueError("模型返回的 JSON 里没有 shots")
    rows = []
    used = set()
    for i, raw in enumerate(shots):
        if not isinstance(raw, dict):
            continue
        scene = str(raw.get("scene") or "1").strip() or "1"
        shot = str(raw.get("shot") or "").strip()
        if not shot:
            n = sum(1 for r in rows if r["scene"] == scene) + 1
            shot = f"{scene}-{n}"
        if shot in used:
            shot = f"{shot}-{i + 1}"
        used.add(shot)
        cast = raw.get("cast") or []
        props = raw.get("props") or []
        equipment = raw.get("equipment") or []
        rows.append({
            "scene": scene,
            "shot": shot,
            "size": str(raw.get("size") or "中景"),
            "technique": str(raw.get("technique") or "固定"),
            "desc": str(raw.get("desc") or "").strip(),
            "minutes": max(5, int(raw.get("minutes") or 20)),
            "location": str(raw.get("location") or "").strip(),
            "cast": [str(x) for x in cast if str(x).strip()] if isinstance(cast, list) else [str(cast)],
            "props": [str(x) for x in props if str(x).strip()] if isinstance(props, list) else [str(props)],
            "equipment": [str(x) for x in equipment if str(x).strip()] if isinstance(equipment, list) else [str(equipment)],
            "light": str(raw.get("light") or "day"),
            "setup": str(raw.get("setup") or ""),
            "priority": int(raw.get("priority") or 0),
        })
    title = str(payload.get("title") or "").strip() or Path(filename).stem
    resource_windows = []
    for item in payload.get("resources", []) if isinstance(payload.get("resources"), list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        kind = str(item.get("kind") or "").strip()
        start = str(item.get("start") or "").strip()
        end = str(item.get("end") or "").strip()
        if name and kind in ("location", "cast", "prop", "equipment") and start and end:
            resource_windows.append({"name": name, "kind": kind, "start": start, "end": end})
    warnings = ["由 AI 从自由文本提取，请核对镜头、场地和人员；确认后才会写入。"]
    if resource_windows:
        warnings.append(f"AI 还提取到 {len(resource_windows)} 条资源档期；确认导入后会一并写入。")
    parsed = ParseResult(
        kind="shots",
        mapping={"desc": "AI 自由文本提取"},
        rows=rows,
        warnings=warnings,
        resource_windows=resource_windows,
    )
    return title, parsed
