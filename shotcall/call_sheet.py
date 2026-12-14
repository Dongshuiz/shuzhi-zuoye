"""通告单导出：Excel（制片现场用）/ HTML（课堂投屏用）/ CSV（兜底）。"""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

from . import crew
from .models import Project, Schedule

COLUMNS = ["序号", "日期", "顺序", "镜号", "场次", "景别", "手法", "画面", "场地", "演员", "道具", "器材", "开始", "结束", "时长", "备注"]


def _names(project: Project, ids: list[str]) -> str:
    out = []
    for rid in ids:
        r = project.resource(rid)
        out.append(r.name if r else rid)
    return "、".join(out)


def rows(project: Project, schedule: Schedule) -> list[dict]:
    out = []
    for day in schedule.days:
        for slot in day.slots:
            shot = slot.shot
            equip, _missing = crew.equipment_view(project, shot)
            out.append(
                {
                    "序号": len(out) + 1,
                    "日期": day.date.isoformat(),
                    "顺序": slot.order,
                    "镜号": shot.id,
                    "场次": f"第{shot.scene}场",
                    "景别": shot.size,
                    "手法": shot.technique,
                    "画面": shot.desc,
                    "场地": _names(project, [shot.location]),
                    "演员": _names(project, shot.cast),
                    "道具": _names(project, shot.props),
                    "器材": "、".join(equip),
                    "开始": slot.start.strftime("%H:%M"),
                    "结束": slot.end.strftime("%H:%M"),
                    "时长": shot.duration_min,
                    "备注": "；".join(slot.notes),
                }
            )
    return out


def to_csv(project: Project, schedule: Schedule, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows(project, schedule):
            writer.writerow(row)
    return p


def to_excel(project: Project, schedule: Schedule, path: str | Path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="1F4E79")
    head_font = Font(color="FFFFFF", bold=True)
    day_fill = PatternFill("solid", fgColor="DEEAF6")
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    # ---- 总览 ----
    ws = wb.active
    ws.title = "总览"
    ws["A1"] = project.title
    ws["A1"].font = Font(size=16, bold=True)
    ws["A2"] = f"生成时间：{datetime.now():%Y-%m-%d %H:%M}"
    ws["A3"] = f"拍摄天数：{sum(1 for d in schedule.days if d.slots)}　镜头数：{len(schedule.flat())}　未排：{len(schedule.unscheduled)}"
    ws["A4"] = "目标：" + "，".join(f"{k}={v}" for k, v in schedule.objective.items())
    row = 6
    ws.cell(row=row, column=1, value="日期").font = head_font
    ws.cell(row=row, column=2, value="镜头数").font = head_font
    ws.cell(row=row, column=3, value="场地").font = head_font
    ws.cell(row=row, column=4, value="时段").font = head_font
    ws.cell(row=row, column=5, value="备注").font = head_font
    for c in range(1, 6):
        ws.cell(row=row, column=c).fill = head_fill
    row += 1
    for day in schedule.days:
        if not day.slots:
            continue
        locs = "、".join(dict.fromkeys(_names(project, [s.location]) for s in day.slots))
        ws.cell(row=row, column=1, value=day.date.isoformat())
        ws.cell(row=row, column=2, value=len(day.slots))
        ws.cell(row=row, column=3, value=locs)
        ws.cell(row=row, column=4, value="、".join(day.windows()))
        ws.cell(row=row, column=5, value="；".join(day.notes))
        row += 1
    for shot, why in schedule.unscheduled:
        ws.cell(row=row, column=1, value="未排")
        ws.cell(row=row, column=2, value=shot.id)
        ws.cell(row=row, column=3, value=why)
        ws.cell(row=row, column=1).font = Font(color="C00000", bold=True)
        row += 1
    for col, width in zip("ABCDE", (14, 12, 30, 40, 60)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A7"

    # ---- 通告表 ----
    ws2 = wb.create_sheet("通告表")
    for idx, name in enumerate(COLUMNS, start=1):
        cell = ws2.cell(row=1, column=idx, value=name)
        cell.fill = head_fill
        cell.font = head_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
    r = 2
    for data in rows(project, schedule):
        for idx, name in enumerate(COLUMNS, start=1):
            cell = ws2.cell(row=r, column=idx, value=data[name])
            cell.border = border
            cell.alignment = Alignment(vertical="top", wrap_text=name == "画面")
        if r % 2 == 0:
            for idx in range(1, len(COLUMNS) + 1):
                ws2.cell(row=r, column=idx).fill = day_fill
        r += 1
    widths = {"序号": 6, "日期": 12, "顺序": 6, "镜号": 8, "场次": 9, "景别": 8, "手法": 10, "画面": 34,
              "场地": 16, "演员": 12, "道具": 14, "器材": 12, "开始": 8, "结束": 8, "时长": 7, "备注": 24}
    for idx, name in enumerate(COLUMNS, start=1):
        ws2.column_dimensions[get_column_letter(idx)].width = widths[name]
    ws2.freeze_panes = "A2"
    ws2.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{r - 1}"

    # ---- 拍摄顺序 ----
    ws4 = wb.create_sheet("拍摄顺序")
    seq_cols = ["序号", "日期", "时间", "镜号", "场次", "景别", "手法", "器材", "道具", "场地", "画面"]
    ws4.append(seq_cols)
    for c in range(1, len(seq_cols) + 1):
        ws4.cell(row=1, column=c).fill = head_fill
        ws4.cell(row=1, column=c).font = head_font
    for data in rows(project, schedule):
        ws4.append([data["序号"], data["日期"], data["开始"], data["镜号"], data["场次"],
                    data["景别"], data["手法"], data["器材"], data["道具"], data["场地"], data["画面"]])
    for idx, width in enumerate((6, 12, 8, 8, 9, 8, 10, 18, 16, 16, 34), start=1):
        ws4.column_dimensions[get_column_letter(idx)].width = width
    ws4.freeze_panes = "A2"

    # ---- 材料清单 ----
    ws3 = wb.create_sheet("材料清单")
    ws3.append(["日期", "种类", "名称", "备注"])
    for c in range(1, 5):
        ws3.cell(row=1, column=c).fill = head_fill
        ws3.cell(row=1, column=c).font = head_font
    for day in schedule.days:
        seen: set[tuple[str, str]] = set()
        for slot in day.slots:
            shot = slot.shot
            for kind, ids in (("场地", [shot.location]), ("演员", shot.cast), ("道具", shot.props), ("器材", shot.equipment)):
                for rid in ids:
                    if (kind, rid) in seen:
                        continue
                    seen.add((kind, rid))
                    res = project.resource(rid)
                    ws3.append([day.date.isoformat(), kind, res.name if res else rid, res.note if res else ""])
    for col, width in zip("ABCD", (12, 8, 22, 40)):
        ws3.column_dimensions[col].width = width

    wb.save(p)
    return p


def to_html(project: Project, schedule: Schedule, path: str | Path, weather_lines: list[str] | None = None) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = []
    body.append(f"<h1>{project.title} · 拍摄通告</h1>")
    body.append(
        f"<p class='meta'>生成时间 {datetime.now():%Y-%m-%d %H:%M}　"
        f"目标：{'，'.join(f'{k}={v}' for k, v in schedule.objective.items())}</p>"
    )
    if weather_lines:
        body.append("<ul class='wx'>" + "".join(f"<li>{w}</li>" for w in weather_lines) + "</ul>")
    for day in schedule.days:
        if not day.slots:
            continue
        locs = "、".join(dict.fromkeys(_names(project, [s.location]) for s in day.slots))
        weekday = "一二三四五六日"[day.date.weekday()]
        body.append(f"<h2>{day.date:%Y-%m-%d}（周{weekday}）　{locs}</h2>")
        if day.notes:
            body.append("<p class='note'>" + "；".join(day.notes) + "</p>")
        body.append("<table><thead><tr>" + "".join(f"<th>{c}</th>" for c in COLUMNS) + "</tr></thead><tbody>")
        for slot in day.slots:
            shot = slot.shot
            cells = [
                day.date.isoformat(), slot.order, shot.id, f"第{shot.scene}场", shot.size, shot.technique,
                shot.desc, _names(project, [shot.location]), _names(project, shot.cast),
                _names(project, shot.props), _names(project, shot.equipment),
                slot.start.strftime("%H:%M"), slot.end.strftime("%H:%M"), shot.duration_min,
                "；".join(slot.notes),
            ]
            body.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
        body.append("</tbody></table>")
    if schedule.unscheduled:
        body.append("<h2 class='warn'>未排镜头</h2><ul>")
        for shot, why in schedule.unscheduled:
            body.append(f"<li><b>{shot.id}</b>（{shot.size}/{shot.technique}）：{why}</li>")
        body.append("</ul>")

    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{project.title} 拍摄通告</title>
<style>
 body{{font-family:-apple-system,"Microsoft YaHei",sans-serif;margin:32px;color:#1f2328;background:#fff}}
 h1{{font-size:22px;border-bottom:3px solid #1f4e79;padding-bottom:8px}}
 h2{{font-size:16px;margin-top:28px;color:#1f4e79;border-left:4px solid #1f4e79;padding-left:8px}}
 .meta{{color:#666;font-size:13px}}
 .note{{background:#fff8e1;border-left:4px solid #f0b400;padding:8px;font-size:13px}}
 .wx{{background:#e8f4ff;padding:10px 10px 10px 28px;font-size:13px}}
 .warn{{color:#c00000;border-left-color:#c00000}}
 table{{border-collapse:collapse;width:100%;font-size:12.5px;margin-top:8px}}
 th{{background:#1f4e79;color:#fff;font-weight:600;padding:6px 4px;text-align:left}}
 td{{border-bottom:1px solid #e5e7eb;padding:6px 4px;vertical-align:top}}
 tr:nth-child(even) td{{background:#f5f8fc}}
</style></head><body>
{''.join(body)}
</body></html>"""
    p.write_text(html, encoding="utf-8")
    return p
