"""方案 C：把 agent 循环装进程序里。

结构
----
AgentSession   —— 持有项目/天气/排程，暴露 6 个工具
Provider       —— 模型接口：OpenAI 兼容（DeepSeek 等） / 演示模式（无 key 也能跑）
run()          —— 循环：模型决定调工具 → 执行 → 把结果喂回去 → 直到它说"完事"

设计原则
--------
* 工具是硬的：所有排程都走 scheduler.py，模型不能"心算"。
* 循环有上限：最多 6 轮，防止死循环烧钱。
* 每一步都留痕：thought / tool / final，前端逐条显示，便于课堂讲"它在想什么"。
"""

from __future__ import annotations

import base64
import copy
import json
import mimetypes
import os
import re
import shutil
import subprocess
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from . import agenda, assistant, db, reflow
from .models import Window, parse_dt
from .scheduler import schedule
from .store import load_project, write_json
from . import db
from .weather import load_weather

MAX_ROUNDS = 8

# ------------------------------------------------------------------ 工具定义

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_project",
            "description": "读取当前项目：场次、镜头数、每个场地/演员/道具/器材的可用档期。改任何东西前先看它。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "plan_schedule",
            "description": "按约束排一次完整的拍摄顺序，返回每天拍哪些镜、以及排不进的镜头和原因。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reschedule_rain",
            "description": "某天预报有雨时，把当天外景镜头挪到其他可行日，内景不动。",
            "parameters": {
                "type": "object",
                "properties": {"day": {"type": "string", "description": "日期，YYYY-MM-DD"}},
                "required": ["day"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reschedule_delay",
            "description": "某天推迟开拍 N 分钟，能顺延的顺延，顺延不下的挪到别的天。",
            "parameters": {
                "type": "object",
                "properties": {
                    "day": {"type": "string", "description": "日期，YYYY-MM-DD"},
                    "minutes": {"type": "integer", "description": "推迟分钟数"},
                },
                "required": ["day", "minutes"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_resource_window",
            "description": "修改某个资源的可用档期（例如把道具提前到货），会写入 resources.json。",
            "parameters": {
                "type": "object",
                "properties": {
                    "resource_id": {"type": "string"},
                    "start": {"type": "string", "description": "YYYY-MM-DDTHH:MM"},
                    "end": {"type": "string", "description": "YYYY-MM-DDTHH:MM"},
                },
                "required": ["resource_id", "start", "end"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_sheets",
            "description": "导出通告表（Excel 和 HTML）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_personal_state",
            "description": "读取个人事务状态：任务、今日个人日程、个性化记忆（作息/通勤/偏好）、提醒与冲突。处理个人事务前先读它。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_task",
            "description": "新增一个结构化个人任务/提醒/事件，写入 SQLite 待办。用户的一句话可以拆成多次调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "kind": {"type": "string", "enum": ["任务", "提醒", "事件"]},
                    "category": {"type": "string", "description": "个人/报销/论文/会议/出行/账单/邮件/购物"},
                    "due_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "due_time": {"type": "string", "description": "HH:MM"},
                    "remind_at": {"type": "string", "description": "提醒时间 YYYY-MM-DD HH:MM；不填按截止时间"},
                    "duration_min": {"type": "integer"},
                    "priority": {"type": "integer", "description": "0低 1中 2高"},
                    "location": {"type": "string"},
                    "people": {"type": "string"},
                    "checklist": {"type": "array", "items": {"type": "string"}},
                    "dependencies": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_personal_tasks",
            "description": "用 CSP/回溯搜索给未排个人任务找时间，遵守工作时段/午休/通勤/缓冲/偏好/休息日，避开拍摄与编导日程。默认只返回预览；只有用户明确确认/要求直接应用时才传 apply=true。",
            "parameters": {
                "type": "object",
                "properties": {"apply": {"type": "boolean", "description": "true 才写入数据库，可撤销"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "complete_task",
            "description": "把某个个人任务标记为已完成。",
            "parameters": {
                "type": "object",
                "properties": {"task_id": {"type": "string"}},
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_checklist",
            "description": "勾选/取消某个任务的材料清单项；如果材料不存在则加入。",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "item": {"type": "string"},
                    "done": {"type": "boolean"},
                },
                "required": ["task_id", "item"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_memory",
            "description": "更新个性化记忆：工作开始/结束、午休、缓冲、通勤分钟、偏好时段、休息日。",
            "parameters": {
                "type": "object",
                "properties": {
                    "work_start": {"type": "string"},
                    "work_end": {"type": "string"},
                    "lunch_start": {"type": "string"},
                    "lunch_end": {"type": "string"},
                    "buffer_min": {"type": "integer"},
                    "commute_min": {"type": "integer"},
                    "preferred_hours": {"type": "array", "items": {"type": "string"}},
                    "rest_days": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询个人天气或拍摄地天气。只在已缓存的天气日期范围内返回，不要编造预报；个人天气只作参考，不自动改任务。",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "日期，YYYY-MM-DD；默认今天"},
                    "target": {"type": "string", "enum": ["personal", "project", "both"], "description": "查个人天气/拍摄地天气/两者"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_agenda",
            "description": "按关键词、字段、类型、日期范围、时间段检索编导日程，包括拍摄、个人日程、个人任务。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string"},
                    "field": {"type": "string", "enum": ["all", "title", "location", "people", "note", "type"]},
                    "type": {"type": "string", "enum": ["all", "拍摄", "个人日程", "个人任务"]},
                    "start_date": {"type": "string", "description": "YYYY-MM-DD，默认今天"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD，默认未来 7 天"},
                    "start_time": {"type": "string", "description": "HH:MM，默认 00:00"},
                    "end_time": {"type": "string", "description": "HH:MM，默认 23:59"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_free_time",
            "description": "在日期范围内找个人空闲时段，排除拍摄、个人日程和已排个人任务；默认遵守作息/午休/休息日。",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "YYYY-MM-DD，默认今天"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD，默认未来 7 天"},
                    "day_start": {"type": "string", "description": "每天开始时间 HH:MM，默认个人作息开始"},
                    "day_end": {"type": "string", "description": "每天结束时间 HH:MM，默认个人作息结束"},
                    "min_minutes": {"type": "integer", "description": "最短空闲分钟数，默认 60"},
                    "avoid_lunch": {"type": "boolean", "description": "是否避开个人午休，默认 true"},
                    "avoid_rest": {"type": "boolean", "description": "是否避开个人休息日，默认 true"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "change_resource_availability",
            "description": "处理临时约束：让某个资源在指定时段不可用（例如演员某天下午没空），扣减它的可用档期，重排并给出变化预览。只保存待确认约束，不直接写入；用户确认后调用 apply_pending_constraint。",
            "parameters": {
                "type": "object",
                "properties": {
                    "resource": {"type": "string", "description": "资源 id 或名称，例如 C1 或 林（男主）"},
                    "start": {"type": "string", "description": "不可用开始时间，YYYY-MM-DDTHH:MM"},
                    "end": {"type": "string", "description": "不可用结束时间，YYYY-MM-DDTHH:MM"},
                },
                "required": ["resource", "start", "end"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apply_pending_constraint",
            "description": "应用上一条已预览的临时约束，写入资源档期并重新排程。只有用户明确确认时才调用。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_pending_constraint",
            "description": "取消尚未确认的临时约束，不写入任何数据。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "undo_last_constraint",
            "description": "撤销上一次已应用的临时约束，恢复该资源此前的完整档期窗口并重新排程。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "preview_rain",
            "description": "预演某天下雨后的改期结果，但不写入排程；用于回答“会怎样”的多方案/What-if问题。",
            "parameters": {
                "type": "object",
                "properties": {"day": {"type": "string", "description": "日期 YYYY-MM-DD"}},
                "required": ["day"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "preview_delay",
            "description": "预演某天推迟开拍 N 分钟后的重排结果，但不写入排程。",
            "parameters": {
                "type": "object",
                "properties": {
                    "day": {"type": "string", "description": "日期 YYYY-MM-DD"},
                    "minutes": {"type": "integer", "description": "推迟分钟数"},
                },
                "required": ["day", "minutes"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_schedule_variants",
            "description": "对比 CSP 与按剧本顺序两种排程策略的结果和未排镜头，供选择方案。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scan_risks",
            "description": "主动巡检：检查未排镜头、坏天气、逾期/临近提醒、个人日程冲突和待确认约束，返回风险清单。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember_project_rule",
            "description": "把用户对当前项目的长期偏好记下来，例如“周日不拍夜戏”“尽量不换场地”。用于以后规划和解释。",
            "parameters": {
                "type": "object",
                "properties": {"rule": {"type": "string", "description": "一条长期项目偏好"}},
                "required": ["rule"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_project_memory",
            "description": "读取当前项目已保存的长期偏好。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_document",
            "description": "保存 AI 生成的拍摄通告文案、群通知、材料清单或说明文档到 out/notes。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "文档标题/文件名"},
                    "content": {"type": "string", "description": "Markdown 或纯文本内容"},
                },
                "required": ["title", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_image",
            "description": "查看参考图、分镜草图或场地照片，回答画面内容、构图、是否符合镜头描述等问题。需要配置支持图像输入的视觉模型。",
            "parameters": {
                "type": "object",
                "properties": {
                    "shot": {"type": "string", "description": "镜头号，例如 1-1；优先读取它的参考图"},
                    "image": {"type": "string", "description": "图片文件路径；没有 shot 时使用"},
                    "question": {"type": "string", "description": "要检查什么，例如“构图是否适合全景，和描述是否一致”"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "列出本地或云盘同步目录中的文件和文件夹。会触发外部访问确认。",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "目录路径，留空用项目根目录"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_local_file",
            "description": "读取本地或云盘同步目录中的文本文件（剧本、笔记、CSV 等），会触发外部访问确认。",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "文件路径"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_local_file",
            "description": "把文本写入本地文件，会触发外部访问确认。不要写 config.json 或密钥文件。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件路径"},
                    "content": {"type": "string", "description": "文本内容"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_local_file",
            "description": "用系统默认软件打开一个本地文件（例如导出的 Excel、HTML、参考图、ICS 日历）。会触发外部访问确认。",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "文件路径"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_application",
            "description": "启动一个本地外部程序或用系统默认程序打开文件夹；会触发外部访问确认。",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "可执行文件或文件夹路径"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_url",
            "description": "在系统浏览器中打开一个网页或 mailto 链接；会触发外部访问确认。",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "http(s) 或 mailto 链接"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_calendar",
            "description": "把当前拍摄排程导出为 out/拍摄日历.ics，可再用 open_local_file 打开到系统日历。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_email_draft",
            "description": "生成邮件草稿 .eml 到 out/notes，不发送；会触发外部访问确认。",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "收件人，可空"},
                    "subject": {"type": "string", "description": "主题"},
                    "body": {"type": "string", "description": "正文"},
                },
                "required": ["subject", "body"],
            },
        },
    },
]

KIND_FILE = {"location": "locations", "cast": "cast", "prop": "props", "equipment": "equipment"}

EXTERNAL_TOOL_LABELS = {
    "list_directory": "浏览目录",
    "read_local_file": "读取本地文件",
    "write_local_file": "写入本地文件",
    "open_local_file": "用默认软件打开文件",
    "open_application": "启动外部程序",
    "open_url": "打开浏览器 / 链接",
    "export_calendar": "生成日历文件",
    "save_email_draft": "生成邮件草稿",
}


@dataclass
class Event:
    type: str            # thought | tool | final
    text: str = ""
    name: str = ""
    args: dict = field(default_factory=dict)
    result: str = ""

    def as_dict(self) -> dict:
        return {"type": self.type, "text": self.text, "name": self.name, "args": self.args, "result": self.result}


# ------------------------------------------------------------------ 工具执行

class AgentSession:
    """一次对话的状态：项目 + 排程 + 可调用的动作。"""

    def __init__(self, data_dir: str | Path, approval=None):
        self.data_dir = Path(data_dir)
        self.approval = approval
        self.reset()

    def reset(self) -> None:
        self.project = load_project(self.data_dir)
        end = self.project.start_date + timedelta(days=9)
        self.weather = load_weather(
            self.project.lat, self.project.lon, self.project.start_date, end,
            self.data_dir / "weather_cache.json", offline=True,
        )
        cfg = {}
        try:
            cfg = json.loads((self.data_dir.parent / "config.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        try:
            lat = float(cfg.get("weather_lat") or cfg.get("weather_auto_lat") or self.project.lat or 0)
            lon = float(cfg.get("weather_lon") or cfg.get("weather_auto_lon") or self.project.lon or 0)
        except (TypeError, ValueError):
            lat, lon = float(self.project.lat or 0), float(self.project.lon or 0)
        self.personal_city = str(
            cfg.get("weather_city") or cfg.get("weather_auto_city") or self.project.city or ""
        ).strip()
        today = date.today()
        self.personal_weather = load_weather(
            lat, lon, today, today + timedelta(days=9),
            self.data_dir / "weather_personal_cache.json", offline=True,
        )
        self.schedule = schedule(self.project, weather=self.weather)

    # ---- 工具 ----

    def get_project(self) -> str:
        p = self.project
        res = []
        for r in p.resources.values():
            if r.windows:
                spans = "、".join(self._window_preview_text(w) for w in r.windows)
            else:
                spans = "全程"
            res.append(f"{r.id} {r.name}（{r.kind}）：{spans}")
        shots = [f"{s.id} 第{s.scene}场 {s.size}/{s.technique} 场景={s.location} 人={','.join(s.cast) or '无'} 道具={','.join(s.props) or '无'} 器材={','.join(s.equipment) or '无'}" for s in p.shots]
        return (
            f"项目：{p.title}；{len(p.scenes)} 场 / {len(p.shots)} 镜；"
            f"可拍日 {', '.join(d.isoformat() for d in p.candidates_days())}\n"
            f"资源：\n" + "\n".join(res) + "\n镜头：\n" + "\n".join(shots)
            + "\n项目长期偏好：\n" + self.get_project_memory()
        )

    def plan_schedule(self) -> str:
        self.schedule = schedule(self.project, weather=self.weather)
        return self._brief()

    def _brief(self, schedule_obj=None) -> str:
        s = schedule_obj or self.schedule
        days = [
            f"{d.date.isoformat()}：{len(d.slots)} 镜（" + "、".join(x.shot.id for x in d.slots) + "）"
            for d in s.days if d.slots
        ]
        open_ = [f"{x.id}：{why}" for x, why in s.unscheduled]
        return (
            "排程结果：" + json.dumps(s.objective, ensure_ascii=False) + "\n"
            + "\n".join(days)
            + ("\n未排：\n" + "\n".join(open_) if open_ else "\n未排：无")
        )

    def reschedule_rain(self, day: str) -> str:
        new, changes = reflow.rain_day(self.project, self.schedule, date.fromisoformat(day))
        self.schedule = new
        return "\n".join(changes) + "\n" + self._brief()

    def preview_rain(self, day: str) -> str:
        new, changes = reflow.rain_day(self.project, self.schedule, date.fromisoformat(day))
        return "雨天改期预演（尚未应用）：\n" + "\n".join(changes) + "\n" + self._brief(new)

    def reschedule_delay(self, day: str, minutes: int) -> str:
        new, changes = reflow.delay_day(self.project, self.schedule, date.fromisoformat(day), int(minutes))
        self.schedule = new
        return "\n".join(changes) + "\n" + self._brief()

    def preview_delay(self, day: str, minutes: int) -> str:
        new, changes = reflow.delay_day(self.project, self.schedule, date.fromisoformat(day), int(minutes))
        return "延期预演（尚未应用）：\n" + "\n".join(changes) + "\n" + self._brief(new)

    def compare_schedule_variants(self) -> str:
        lines = []
        for strategy in ("csp", "script"):
            try:
                result = schedule(self.project, strategy=strategy, weather=self.weather)
            except Exception as exc:
                lines.append(f"{strategy}：失败（{exc}）")
                continue
            days = "；".join(
                f"{d.date:%m-%d} {len(d.slots)} 镜" for d in result.days if d.slots
            )
            open_ = "、".join(s.id for s, _ in result.unscheduled) or "无"
            lines.append(f"{strategy}：{days or '无排程'}；未排 {open_}；目标 {result.objective}")
        return "排程方案对比（均未写入）：\n" + "\n".join(lines)

    def update_resource_window(self, resource_id: str, start: str, end: str) -> str:
        res = self.project.resources.get(resource_id)
        if res is None:
            return f"没有这个资源：{resource_id}"
        res.windows = [Window(parse_dt(start), parse_dt(end), "由智能体修改")]
        self._persist_resource(resource_id, start, end)
        self.project = load_project(self.data_dir)
        self.schedule = schedule(self.project, weather=self.weather)
        return f"已把 {res.name} 的档期改为 {start} ~ {end}（已写入 resources.json）\n" + self._brief()

    def _persist_resource(self, resource_id: str, start: str, end: str) -> None:
        path = self.data_dir / "resources.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        for kind, key in KIND_FILE.items():
            for item in raw.get(key, []):
                if item.get("id") == resource_id:
                    item["windows"] = [{"start": start, "end": end}]
                    item["note"] = item.get("note", "") + "（智能体修改）"
                    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
                    db.sync_project_from_json(self.data_dir)
                    return

    def _find_resource(self, ref: str):
        ref = str(ref or "").strip()
        if not ref:
            return None
        resource = self.project.resources.get(ref)
        if resource is not None:
            return resource
        exact = [r for r in self.project.resources.values() if r.name == ref]
        if exact:
            return exact[0]
        partial = [r for r in self.project.resources.values() if ref in r.name or r.name in ref]
        return partial[0] if len(partial) == 1 else None

    @staticmethod
    def _windows_equal(left, right) -> bool:
        return len(left) == len(right) and all(
            a.start == b.start and a.end == b.end for a, b in zip(left, right)
        )

    def _windows_after_blackout(self, resource, start: datetime, end: datetime):
        base = list(resource.windows)
        if not base:
            base = [
                Window(datetime.combine(day, time(0, 0)), datetime.combine(day, time(23, 59)),
                       "默认可用")
                for day in self.project.candidates_days()
            ]
        result = []
        for window in base:
            if end <= window.start or start >= window.end:
                result.append(window)
                continue
            if window.start < start:
                result.append(Window(window.start, min(window.end, start), window.note))
            if end < window.end:
                result.append(Window(max(window.start, end), window.end, window.note))
        result = [w for w in result if w.start < w.end]
        if not result:
            # windows=[] means "always available" in the data model, so use a
            # zero-length sentinel window to represent "fully unavailable".
            result = [Window(start, start, "完全不可用")]
        result.sort(key=lambda w: (w.start, w.end))
        return result

    @staticmethod
    def _slot_text(slot) -> str:
        if slot.start.date() == slot.end.date():
            return f"{slot.start:%m-%d %H:%M}–{slot.end:%H:%M}"
        return f"{slot.start:%m-%d %H:%M}–{slot.end:%m-%d %H:%M}"

    @staticmethod
    def _window_preview_text(window) -> str:
        if window.start == window.end:
            return "不可用"
        if window.start.date() == window.end.date():
            return f"{window.start:%m-%d %H:%M}–{window.end:%H:%M}"
        return f"{window.start:%m-%d %H:%M}–{window.end:%m-%d %H:%M}"

    def _schedule_diff(self, before, after) -> list[str]:
        bmap, amap = before.by_shot(), after.by_shot()
        lines = []
        for sid in sorted(set(bmap) | set(amap)):
            b, a = bmap.get(sid), amap.get(sid)
            if b is None and a is not None:
                lines.append(f"{sid}：未排 → {self._slot_text(a)}")
            elif b is not None and a is None:
                lines.append(f"{sid}：{self._slot_text(b)} → 未排")
            elif b is not None and a is not None and (b.date, b.start, b.end) != (a.date, a.start, a.end):
                lines.append(f"{sid}：{self._slot_text(b)} → {self._slot_text(a)}")
        return lines

    def _pending_path(self):
        return self.data_dir / "pending_constraint.json"

    def _load_pending(self) -> dict | None:
        path = self._pending_path()
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and data.get("resource_id") else None
        except Exception:
            return None

    def _save_pending(self, pending: dict) -> None:
        self._pending_path().write_text(
            json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _clear_pending(self) -> None:
        try:
            self._pending_path().unlink()
        except FileNotFoundError:
            pass

    def pending_constraint_summary(self) -> str:
        pending = self._load_pending()
        if not pending:
            return ""
        return (
            f"{pending.get('resource_name', pending.get('resource_id'))}："
            f"{pending.get('start')} ~ {pending.get('end')} 不可用；"
            f"预览影响 {pending.get('preview_changes', 0)} 个镜头"
        )

    def _persist_windows(self, resource_id: str, windows) -> bool:
        path = self.data_dir / "resources.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        for kind, key in KIND_FILE.items():
            for item in raw.get(key, []):
                if item.get("id") == resource_id:
                    item["windows"] = [
                        {"start": w.start.strftime("%Y-%m-%dT%H:%M"),
                         "end": w.end.strftime("%Y-%m-%dT%H:%M")}
                        for w in windows
                    ]
                    item["note"] = (item.get("note") or "") + "（智能体临时约束）"
                    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
                    db.sync_project_from_json(self.data_dir)
                    return True
        return False

    def change_resource_availability(self, args: dict) -> str:
        resource = self._find_resource(str(args.get("resource") or ""))
        if resource is None:
            return "没有找到这个资源；请先用 get_project 查看资源 id 或名称。"
        try:
            start = parse_dt(str(args.get("start") or ""))
            end = parse_dt(str(args.get("end") or ""))
        except Exception:
            return "时间格式应是 YYYY-MM-DDTHH:MM，例如 2026-11-26T14:00。"
        if start >= end:
            return "不可用结束时间必须晚于开始时间。"
        new_windows = self._windows_after_blackout(resource, start, end)
        if self._windows_equal(resource.windows, new_windows):
            return f"{resource.name} 在这一时段本来就没有可用档期，不需要变更。"
        preview_project = copy.deepcopy(self.project)
        preview_resource = preview_project.resources.get(resource.id)
        preview_resource.windows = new_windows
        preview_schedule = schedule(preview_project, weather=self.weather)
        diffs = self._schedule_diff(self.schedule, preview_schedule)
        pending = {
            "resource_id": resource.id,
            "resource_name": resource.name,
            "start": start.strftime("%Y-%m-%dT%H:%M"),
            "end": end.strftime("%Y-%m-%dT%H:%M"),
            "windows": [{"start": w.start.strftime("%Y-%m-%dT%H:%M"),
                         "end": w.end.strftime("%Y-%m-%dT%H:%M")} for w in new_windows],
            "preview_changes": len(diffs),
        }
        self._save_pending(pending)
        window_text = "、".join(self._window_preview_text(w) for w in new_windows[:4])
        if len(new_windows) > 4:
            window_text += f" 等 {len(new_windows)} 段"
        lines = [
            "临时约束预览（尚未写入）：",
            f"· {resource.name} 在 {start:%Y-%m-%d %H:%M}–{end:%H:%M} 不可用",
            f"· 调整后的可用档期：{window_text}",
            "· 重排变化：" + ("；".join(diffs[:20]) if diffs else "排程没有变化"),
        ]
        if len(diffs) > 20:
            lines[-1] += f"（共 {len(diffs)} 项）"
        open_lines = [f"{s.id}：{why}" for s, why in preview_schedule.unscheduled]
        if open_lines:
            lines.append("· 未排：" + "；".join(open_lines[:10]))
        lines.append("请回复“确认”应用这次变更，或回复“取消”放弃。")
        return "\n".join(lines)

    def apply_pending_constraint(self) -> str:
        pending = self._load_pending()
        if not pending:
            return "没有待确认的临时约束。"
        resource_id = str(pending.get("resource_id") or "")
        resource = self.project.resources.get(resource_id)
        if resource is None:
            self._clear_pending()
            return f"找不到资源 {resource_id}，已放弃这次待确认变更。"
        try:
            windows = [
                Window(parse_dt(item["start"]), parse_dt(item["end"]), "智能体临时约束")
                for item in pending.get("windows", [])
            ]
        except Exception:
            self._clear_pending()
            return "待确认变更的数据已损坏，已放弃。"
        if not windows:
            self._clear_pending()
            return "待确认变更没有可用档期，已放弃。"
        before = self.schedule
        previous_windows = [
            {"start": w.start.strftime("%Y-%m-%dT%H:%M"),
             "end": w.end.strftime("%Y-%m-%dT%H:%M")}
            for w in resource.windows
        ]
        resource.windows = windows
        if not self._persist_windows(resource_id, windows):
            self._clear_pending()
            return f"写入资源 {resource_id} 失败，未应用。"
        self._undo_path().write_text(
            json.dumps({
                "resource_id": resource_id,
                "resource_name": resource.name,
                "previous_windows": previous_windows,
                "applied_start": pending.get("start"),
                "applied_end": pending.get("end"),
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.project = load_project(self.data_dir)
        self.schedule = schedule(self.project, weather=self.weather)
        diffs = self._schedule_diff(before, self.schedule)
        self._clear_pending()
        open_lines = [f"{s.id}：{why}" for s, why in self.schedule.unscheduled]
        lines = [
            f"已应用临时约束：{resource_id} 在 {pending.get('start')} ~ {pending.get('end')} 不可用。",
            "排程变化：" + ("；".join(diffs[:20]) if diffs else "没有变化"),
        ]
        if len(diffs) > 20:
            lines[-1] += f"（共 {len(diffs)} 项）"
        if open_lines:
            lines.append("仍排不进：" + "；".join(open_lines[:10]))
        lines.append("资源档期已写入，可在拍摄排程页查看。")
        return "\n".join(lines)

    def _undo_path(self):
        return self.data_dir / "undo_constraint.json"

    def _load_undo(self) -> dict | None:
        path = self._undo_path()
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and data.get("resource_id") else None
        except Exception:
            return None

    def _clear_undo(self) -> None:
        try:
            self._undo_path().unlink()
        except FileNotFoundError:
            pass

    def undo_constraint_summary(self) -> str:
        undo = self._load_undo()
        if not undo:
            return ""
        return f"{undo.get('resource_name', undo.get('resource_id'))} 的一次临时约束"

    def undo_last_constraint(self) -> str:
        undo = self._load_undo()
        if not undo:
            return "没有可撤销的临时约束。"
        resource_id = str(undo.get("resource_id") or "")
        resource = self.project.resources.get(resource_id)
        if resource is None:
            self._clear_undo()
            return f"找不到资源 {resource_id}，无法撤销。"
        try:
            previous = [
                Window(parse_dt(item["start"]), parse_dt(item["end"]), "撤销后恢复")
                for item in undo.get("previous_windows", [])
            ]
        except Exception:
            self._clear_undo()
            return "撤销记录已损坏，无法恢复。"
        before = self.schedule
        resource.windows = previous
        if not self._persist_windows(resource_id, previous):
            self._clear_undo()
            return f"写入资源 {resource_id} 失败，未撤销。"
        self.project = load_project(self.data_dir)
        self.schedule = schedule(self.project, weather=self.weather)
        diffs = self._schedule_diff(before, self.schedule)
        self._clear_undo()
        lines = [
            f"已撤销临时约束：{resource_id} 的档期已恢复到操作前。",
            "排程变化：" + ("；".join(diffs[:20]) if diffs else "没有变化"),
        ]
        return "\n".join(lines)

    def cancel_pending_constraint(self) -> str:
        pending = self._load_pending()
        self._clear_pending()
        if pending:
            return f"已取消待确认的临时约束：{pending.get('resource_name', pending.get('resource_id'))}。"
        return "没有待确认的临时约束。"

    def export_sheets(self) -> str:
        from . import call_sheet

        out = self.data_dir.parent / "out"
        out.mkdir(parents=True, exist_ok=True)
        try:
            call_sheet.to_excel(self.project, self.schedule, out / "拍摄通告.xlsx")
            x = "拍摄通告.xlsx"
        except ImportError:
            x = ""
        call_sheet.to_html(self.project, self.schedule, out / "拍摄通告.html")
        return f"已导出到 {out}：{x}、拍摄通告.html"

    # ---- 个人事务工具 ----

    def get_personal_state(self) -> str:
        store = assistant.PersonalStore(self.data_dir)
        tasks = store.tasks()
        profile = store.profile()
        items = agenda.load_items(self.data_dir)
        reminders = assistant.upcoming_reminders(store, date.today())
        conflicts = assistant.conflicts_now(store, self.schedule, items, date.today())
        task_lines = []
        for t in tasks:
            missing = sum(1 for x in t.checklist if not x.get("done"))
            task_lines.append(
                f"{t.id}｜{t.title}｜{t.kind}/{t.category}｜截止 {t.due_date} {t.due_time}｜"
                f"优先级{assistant.PRIORITY_LABEL.get(t.priority, '中')}｜{t.status}｜{t.display_time()}｜"
                f"材料 {len(t.checklist)} 项缺 {missing}"
            )
        agenda_lines = []
        for x in agenda.items_on(items, date.today().isoformat()):
            agenda_lines.append(f"{x.start}–{x.end} {x.title}（{x.category}）")
        return (
            "个人事务状态：\n任务：\n" + ("\n".join(task_lines) or "（空）") +
            "\n今日日程：\n" + ("\n".join(agenda_lines) or "（空）") +
            "\n记忆：" + json.dumps(profile, ensure_ascii=False) +
            "\n提醒：" + ("；".join(reminders) or "无") +
            "\n冲突：" + ("；".join(conflicts) or "无")
        )

    def add_task(self, args: dict) -> str:
        store = assistant.PersonalStore(self.data_dir)
        title = str(args.get("title") or "").strip()
        if not title:
            return "缺少任务标题"
        kind = str(args.get("kind") or "任务")
        if kind not in ("任务", "提醒", "事件"):
            kind = "任务"
        category = str(args.get("category") or assistant._category(title))
        due_s = str(args.get("due_date") or "")
        try:
            due = date.fromisoformat(due_s) if due_s else date.today() + timedelta(days=1)
        except ValueError:
            due = date.today() + timedelta(days=1)
        due_time = str(args.get("due_time") or ("09:00" if kind == "提醒" else ("18:00" if kind == "任务" else "")))
        remind_at = str(args.get("remind_at") or "").strip() or f"{due.isoformat()} {due_time or '09:00'}"
        try:
            datetime.strptime(remind_at, "%Y-%m-%d %H:%M")
        except ValueError:
            remind_at = f"{due.isoformat()} {due_time or '09:00'}"
        try:
            duration = max(5, int(args.get("duration_min") or 30))
            priority = min(2, max(0, int(args.get("priority") if args.get("priority") is not None else 1)))
        except (TypeError, ValueError):
            duration, priority = 30, 1
        raw_check = args.get("checklist")
        if isinstance(raw_check, list) and raw_check:
            checklist = [{"text": str(x), "done": False} for x in raw_check]
        else:
            checklist = assistant.default_checklists_for(category)
        task = assistant.Task(
            id=assistant._new_id(), title=title, kind=kind, category=category,
            due_date=due.isoformat(), due_time=due_time, duration_min=duration,
            priority=priority, status="待办", location=str(args.get("location") or ""),
            people=str(args.get("people") or ""), checklist=checklist,
            dependencies=[str(x) for x in (args.get("dependencies") or [])],
            note="由智能体创建", source="agent", created_at=date.today().isoformat(),
            remind_at=remind_at,
        )
        tasks = store.tasks()
        tasks.append(task)
        store.apply_tasks(tasks, "智能体新增任务")
        return f"已新增任务 {task.id}：{task.title}（{task.kind}/{task.category}，截止 {task.due_date} {task.due_time}）"

    def schedule_personal_tasks(self, apply: bool = False) -> str:
        store = assistant.PersonalStore(self.data_dir)
        items = agenda.load_items(self.data_dir)
        res = assistant.plan_schedule(store, self.schedule, items, date.today())
        lines = list(res.get("diffs") or [])[:12]
        if res.get("unscheduled"):
            lines.append("仍排不进：" + "、".join(res["unscheduled"]))
        head = "个人任务排程结果"
        body = "\n".join("· " + x for x in lines) if lines else "没有需要排程的任务"
        if apply:
            store.apply_tasks(res["tasks"], "智能体应用个人排程")
            return f"{head}（已应用，可在工作台撤销）：\n{body}"
        return f"{head}（预览，尚未写入；用户确认后可传 apply=true 应用）：\n{body}"

    def complete_task(self, task_id: str) -> str:
        store = assistant.PersonalStore(self.data_dir)
        tasks = store.tasks()
        target = next((t for t in tasks if t.id == task_id), None)
        if target is None:
            return f"没有这个任务：{task_id}"
        target.status = "完成"
        store.apply_tasks(tasks, "智能体完成任务")
        return f"已完成：{target.title}"

    def update_checklist(self, task_id: str, item: str, done: bool = True) -> str:
        store = assistant.PersonalStore(self.data_dir)
        tasks = store.tasks()
        target = next((t for t in tasks if t.id == task_id), None)
        if target is None:
            return f"没有这个任务：{task_id}"
        if not any(x.get("text") == item for x in target.checklist):
            target.checklist.append({"text": item, "done": False})
        for x in target.checklist:
            if x.get("text") == item:
                x["done"] = bool(done)
        store.apply_tasks(tasks, "智能体更新材料清单")
        return f"已{'勾选' if done else '取消'}：{target.title} / {item}"

    def update_memory(self, args: dict) -> str:
        store = assistant.PersonalStore(self.data_dir)
        profile = store.profile()
        changed = []
        for key in ("work_start", "work_end", "lunch_start", "lunch_end"):
            if args.get(key):
                profile[key] = str(args[key])
                changed.append(key)
        for key in ("buffer_min", "commute_min"):
            if args.get(key) is not None:
                try:
                    profile[key] = max(0, int(args[key]))
                    changed.append(key)
                except (TypeError, ValueError):
                    pass
        for key in ("preferred_hours", "rest_days"):
            if isinstance(args.get(key), list):
                profile[key] = [str(x) for x in args[key]]
                changed.append(key)
        store.save_profile(profile)
        store.log("智能体更新记忆", "、".join(changed) or "无变化")
        return "记忆已更新：" + ("、".join(changed) or "无变化")

    # ---- 天气 / 日程检索 / 空档 ----

    def get_weather(self, args: dict) -> str:
        raw_day = str(args.get("date") or "").strip()
        try:
            day = date.fromisoformat(raw_day) if raw_day else date.today()
        except ValueError:
            return "日期格式应是 YYYY-MM-DD"
        target = str(args.get("target") or "both")
        parts = []
        if target in ("personal", "both"):
            w = self.personal_weather.get(day.isoformat())
            if w is None and not self.personal_city:
                w = self.weather.get(day.isoformat())
            if w is None:
                parts.append(f"个人天气 {day.isoformat()}：暂无预报（先在界面刷新天气）")
            else:
                temp = f"{w.temp_max:.0f}°C" if w.temp_max is not None else "—"
                parts.append(
                    f"个人天气 {day.isoformat()}（{self.personal_city or '个人地点'}）："
                    f"{w.text}，最高 {temp}，降水概率 {w.rain_prob}%"
                )
        if target in ("project", "both"):
            w = self.weather.get(day.isoformat())
            if w is None:
                parts.append(f"拍摄地天气 {day.isoformat()}：暂无预报")
            else:
                temp = f"{w.temp_max:.0f}°C" if w.temp_max is not None else "—"
                parts.append(
                    f"拍摄地天气 {day.isoformat()}（{self.project.city or '项目地点'}）："
                    f"{w.text}，最高 {temp}，降水概率 {w.rain_prob}%"
                )
        parts.append("提醒：个人天气只作参考，不会自动修改个人任务或拍摄排程。")
        return "\n".join(parts)

    def _timeline_events(self) -> list[dict]:
        events: list[dict] = []
        for day in self.schedule.days:
            for slot in day.slots:
                shot = slot.shot
                cast = "、".join(self._resource_name(x) for x in shot.cast)
                props = "、".join(self._resource_name(x) for x in shot.props)
                equip = "、".join(self._resource_name(x) for x in shot.equipment)
                events.append({
                    "date": slot.start.date(), "start": slot.start, "end": slot.end,
                    "type": "拍摄", "type_text": f"拍摄 {shot.size}/{shot.technique}",
                    "title": f"{shot.id} {shot.desc}", "location": self._resource_name(shot.location),
                    "people": cast, "note": f"道具 {props}；器材 {equip}", "state": "通告",
                })
        for x in agenda.load_items(self.data_dir):
            try:
                start = datetime.strptime(f"{x.date} {x.start}", "%Y-%m-%d %H:%M")
                end = datetime.strptime(f"{x.date} {x.end}", "%Y-%m-%d %H:%M")
            except ValueError:
                continue
            events.append({
                "date": start.date(), "start": start, "end": end,
                "type": "个人日程", "type_text": f"个人日程 {x.category}",
                "title": x.title, "location": x.location, "people": "", "note": x.note,
                "state": "完成" if x.done else "待办",
            })
        for t in assistant.PersonalStore(self.data_dir).tasks():
            if t.status == "完成":
                continue
            if t.scheduled and t.start_dt and t.end_dt:
                events.append({
                    "date": t.start_dt.date(), "start": t.start_dt, "end": t.end_dt,
                    "type": "个人任务", "type_text": f"个人任务 {t.category}",
                    "title": t.title, "location": t.location, "people": t.people, "note": t.note,
                    "state": "已排",
                })
            elif t.due_date:
                try:
                    due = datetime.combine(date.fromisoformat(t.due_date),
                                           datetime.strptime(t.due_time or "18:00", "%H:%M").time())
                except ValueError:
                    continue
                events.append({
                    "date": due.date(), "start": due, "end": due + timedelta(minutes=1),
                    "type": "个人任务", "type_text": f"个人任务 {t.category}",
                    "title": t.title, "location": t.location, "people": t.people, "note": t.note,
                    "state": "逾期" if t.overdue else "截止",
                })
        return events

    def _resource_name(self, rid: str) -> str:
        r = self.project.resource(rid) if rid else None
        return r.name if r else (rid or "")

    def search_agenda(self, args: dict) -> str:
        start_raw = str(args.get("start_date") or "").strip()
        end_raw = str(args.get("end_date") or "").strip()
        try:
            start_day = date.fromisoformat(start_raw) if start_raw else date.today()
            end_day = date.fromisoformat(end_raw) if end_raw else start_day + timedelta(days=6)
            t_start = datetime.strptime(str(args.get("start_time") or "00:00"), "%H:%M").time()
            t_end = datetime.strptime(str(args.get("end_time") or "23:59"), "%H:%M").time()
        except ValueError:
            return "日期/时间格式不对：日期用 YYYY-MM-DD，时间用 HH:MM。"
        if start_day > end_day or t_start >= t_end:
            return "日期或时间范围不合法（结束应晚于开始）。"
        keyword = str(args.get("keyword") or "").strip().casefold()
        field = str(args.get("field") or "all")
        type_filter = str(args.get("type") or "all")
        field_map = {"title": "标题", "location": "地点", "people": "人员", "note": "备注", "type": "类型"}
        field_label = field_map.get(field, "全部")
        lines = []
        for ev in self._timeline_events():
            if not (start_day <= ev["date"] <= end_day):
                continue
            if type_filter != "all" and ev["type"] != type_filter:
                continue
            if not (ev["start"] < datetime.combine(ev["date"], t_end)
                    and ev["end"] > datetime.combine(ev["date"], t_start)):
                continue
            if keyword:
                fields = {
                    "标题": ev["title"], "地点": ev["location"], "人员": ev["people"],
                    "备注": ev["note"], "类型": ev["type_text"],
                }
                haystack = " ".join(fields.values()) if field_label == "全部" else fields.get(field_label, "")
                if keyword not in haystack.casefold():
                    continue
            time_text = f"{ev['start']:%H:%M}–{ev['end']:%H:%M}"
            if ev["type"] == "个人任务" and ev["state"] in ("截止", "逾期"):
                time_text = f"{ev['start']:%H:%M} 截止"
            lines.append(
                f"{ev['date'].isoformat()} {time_text}｜{ev['type']}｜{ev['title']}"
                + (f"｜地点 {ev['location']}" if ev["location"] else "")
                + f"｜{ev['state']}"
            )
        if not lines:
            return "没有找到匹配的事件。"
        more = f"\n（仅显示前 40 条，共 {len(lines)} 条）" if len(lines) > 40 else ""
        return "\n".join(lines[:40]) + more

    def find_free_time(self, args: dict) -> str:
        start_raw = str(args.get("start_date") or "").strip()
        end_raw = str(args.get("end_date") or "").strip()
        store = assistant.PersonalStore(self.data_dir)
        profile = store.profile()
        try:
            start_day = date.fromisoformat(start_raw) if start_raw else date.today()
            end_day = date.fromisoformat(end_raw) if end_raw else start_day + timedelta(days=6)
            t_start = datetime.strptime(
                str(args.get("day_start") or profile.get("work_start", "09:00")), "%H:%M").time()
            t_end = datetime.strptime(
                str(args.get("day_end") or profile.get("work_end", "18:00")), "%H:%M").time()
            min_minutes = max(5, int(args.get("min_minutes") or 60))
        except (TypeError, ValueError):
            return "日期/时间或最短时长格式不对。"
        if start_day > end_day or t_start >= t_end:
            return "日期或时间范围不合法（结束应晚于开始）。"
        avoid_lunch = bool(args.get("avoid_lunch", True))
        avoid_rest = bool(args.get("avoid_rest", True))
        items = agenda.load_items(self.data_dir)
        tasks = store.tasks()
        busy = assistant._busy_by_day(self.schedule, items, tasks)
        lines = []
        day = start_day
        while day <= end_day:
            if avoid_rest and assistant._is_rest(day, profile):
                day += timedelta(days=1)
                continue
            win_start = datetime.combine(day, t_start)
            win_end = datetime.combine(day, t_end)
            intervals = []
            for b_start, b_end, _label in busy.get(day, []):
                if b_end > win_start and b_start < win_end:
                    intervals.append((max(win_start, b_start), min(win_end, b_end)))
            if avoid_lunch:
                lunch_start, lunch_end = assistant._lunch(day, profile)
                if lunch_end > win_start and lunch_start < win_end:
                    intervals.append((max(win_start, lunch_start), min(win_end, lunch_end)))
            merged = []
            for s, e in sorted(intervals):
                if merged and s <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], e))
                else:
                    merged.append((s, e))
            cursor = win_start
            for s, e in merged:
                if s - cursor >= timedelta(minutes=min_minutes):
                    lines.append(f"{day.isoformat()} {cursor:%H:%M}–{s:%H:%M}（{int((s-cursor).total_seconds()//60)} 分钟）")
                cursor = max(cursor, e)
            if win_end - cursor >= timedelta(minutes=min_minutes):
                lines.append(f"{day.isoformat()} {cursor:%H:%M}–{win_end:%H:%M}（{int((win_end-cursor).total_seconds()//60)} 分钟）")
            day += timedelta(days=1)
        if not lines:
            return "这个范围内没有符合条件的空闲时段。"
        more = f"\n（仅显示前 40 条，共 {len(lines)} 条）" if len(lines) > 40 else ""
        return "空闲时段（已排除拍摄、个人日程和已排任务）：\n" + "\n".join(lines[:40]) + more

    # ---- 项目长期记忆 / 风险巡检 / 文档 ----

    def _project_memory_path(self):
        return self.data_dir / "project_memory.json"

    def _load_project_memory(self) -> list[dict]:
        path = self._project_memory_path()
        if not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [x for x in raw if isinstance(x, dict) and x.get("rule")]
        except Exception:
            pass
        return []

    def _save_project_memory(self, rules: list[dict]) -> None:
        self._project_memory_path().write_text(
            json.dumps(rules[-50:], ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def list_project_rules(self) -> list[dict]:
        return list(self._load_project_memory())

    def get_project_memory(self) -> str:
        rules = self._load_project_memory()
        if not rules:
            return "没有保存的长期项目偏好。"
        return "\n".join(
            f"· {x.get('rule')}" + ("（硬约束）" if x.get("hard") else "")
            + (f"（{x.get('created')}）" if x.get("created") else "")
            for x in rules
        )

    def _hard_night_weekdays(self, rule: str) -> list[int]:
        if any(word in rule for word in ("尽量", "最好", "希望", "尽可能", "可以", "建议")):
            return []
        if not any(word in rule for word in ("不能", "不可", "禁止", "不得", "不要", "不拍", "别")):
            return []
        if not any(word in rule for word in ("夜戏", "夜景", "晚上", "夜间")):
            return []
        weekdays = []
        for token, index in (
            ("周一", 0), ("星期一", 0), ("周二", 1), ("星期二", 1),
            ("周三", 2), ("星期三", 2), ("周四", 3), ("星期四", 3),
            ("周五", 4), ("星期五", 4), ("周六", 5), ("星期六", 5),
            ("周日", 6), ("星期日", 6), ("星期天", 6), ("周天", 6),
        ):
            if token in rule and index not in weekdays:
                weekdays.append(index)
        return weekdays

    def _hard_shoot_weekdays(self, rule: str) -> list[int]:
        if any(word in rule for word in ("尽量", "最好", "希望", "尽可能", "可以", "建议")):
            return []
        if not any(word in rule for word in ("不能", "不可", "禁止", "不得", "不要", "不拍", "不排", "休息", "别")):
            return []
        if any(word in rule for word in ("夜戏", "夜景", "晚上", "夜间")):
            return []
        weekdays = []
        for token, index in (
            ("周一", 0), ("星期一", 0), ("周二", 1), ("星期二", 1),
            ("周三", 2), ("星期三", 2), ("周四", 3), ("星期四", 3),
            ("周五", 4), ("星期五", 4), ("周六", 5), ("星期六", 5),
            ("周日", 6), ("星期日", 6), ("星期天", 6), ("周天", 6),
        ):
            if token in rule and index not in weekdays:
                weekdays.append(index)
        return weekdays

    def _hard_no_shoot_dates(self, rule: str) -> list[str]:
        if any(word in rule for word in ("尽量", "最好", "希望", "尽可能", "可以", "建议")):
            return []
        if not any(word in rule for word in ("不能", "禁止", "不得", "不要", "不拍", "不排", "禁拍", "别")):
            return []
        if any(word in rule for word in ("夜戏", "夜景", "晚上", "夜间")):
            return []
        dates = []
        for raw in re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", rule):
            try:
                date.fromisoformat(raw)
            except ValueError:
                continue
            if raw not in dates:
                dates.append(raw)
        return dates

    def _hard_latest_wrap(self, rule: str) -> str:
        if not any(word in rule for word in ("最晚", "收工", "结束", "前")):
            return ""
        if any(word in rule for word in ("尽量", "最好", "希望", "尽可能", "建议")):
            return ""
        match = re.search(r"(\d{1,2})[:：](\d{2})", rule)
        if match:
            hour, minute = int(match.group(1)), int(match.group(2))
        else:
            match = re.search(r"(\d{1,2})\s*点(?:\s*(\d{1,2})\s*分?)?", rule)
            if not match:
                return ""
            hour, minute = int(match.group(1)), int(match.group(2) or 0)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
        return ""

    def _hard_max_minutes(self, rule: str) -> int:
        if not any(word in rule for word in ("最多", "不超过", "上限", "不超过")):
            return 0
        match = re.search(r"(\d+(?:\.\d+)?)\s*(小时|h|H)", rule)
        if match:
            return max(0, int(round(float(match.group(1)) * 60)))
        match = re.search(r"(\d+)\s*(分钟|分)", rule)
        if match:
            return int(match.group(1))
        return 0

    def _hard_max_consecutive_days(self, rule: str) -> int:
        if any(word in rule for word in ("尽量", "最好", "希望", "尽可能", "建议")):
            return 0
        if "连续" not in rule or "休息" in rule:
            return 0
        if not any(word in rule for word in ("最多", "不超过", "上限", "不能超过", "不得超过")):
            return 0
        match = re.search(r"(\d+)\s*天", rule)
        if not match:
            return 0
        value = int(match.group(1))
        return value if value > 0 else 0

    def _write_hard_rules(
        self,
        weekdays: list[int],
        shoot_weekdays: list[int] | None = None,
        dates: list[str] | None = None,
        latest_wrap: str = "",
        max_minutes: int = 0,
        max_consecutive: int = 0,
    ) -> None:
        path = self.data_dir / "preferences.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except Exception:
            raw = {}
        raw["no_night_weekdays"] = sorted(set(weekdays))
        if shoot_weekdays is not None:
            raw["no_shoot_weekdays"] = sorted(set(shoot_weekdays))
        if dates is not None:
            raw["no_shoot_dates"] = sorted(set(dates))
        raw["latest_wrap"] = latest_wrap
        raw["max_work_minutes_per_day"] = max(0, int(max_minutes))
        raw["max_consecutive_shoot_days"] = max(0, int(max_consecutive))
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            db.sync_project_from_json(self.data_dir)
        except Exception:
            pass
        self.project = load_project(self.data_dir)
        self.schedule = schedule(self.project, weather=self.weather)

    def _apply_hard_memory_rule(self, rule: str) -> bool:
        weekdays = self._hard_night_weekdays(rule)
        shoot_weekdays = self._hard_shoot_weekdays(rule)
        dates = self._hard_no_shoot_dates(rule)
        latest = self._hard_latest_wrap(rule)
        max_minutes = self._hard_max_minutes(rule)
        max_consecutive = self._hard_max_consecutive_days(rule)
        if not weekdays and not shoot_weekdays and not dates and not latest and not max_minutes and not max_consecutive:
            return False
        current_latest = self.project.prefs.latest_wrap
        if current_latest and latest:
            latest = min(current_latest, latest)
        elif not latest:
            latest = current_latest
        current_max = self.project.prefs.max_work_minutes_per_day
        if current_max and max_minutes:
            max_minutes = min(current_max, max_minutes)
        elif not max_minutes:
            max_minutes = current_max
        current_consecutive = self.project.prefs.max_consecutive_shoot_days
        if current_consecutive and max_consecutive:
            max_consecutive = min(current_consecutive, max_consecutive)
        elif not max_consecutive:
            max_consecutive = current_consecutive
        self._write_hard_rules(
            list(self.project.prefs.no_night_weekdays) + weekdays,
            list(self.project.prefs.no_shoot_weekdays) + shoot_weekdays,
            list(self.project.prefs.no_shoot_dates) + dates,
            latest,
            max_minutes,
            max_consecutive,
        )
        return True

    def _recompute_hard_rules(self) -> None:
        weekdays = []
        shoot_weekdays = []
        dates = []
        latest_values = []
        max_values = []
        max_consecutive_values = []
        for item in self._load_project_memory():
            if item.get("hard"):
                rule = str(item.get("rule") or "")
                weekdays.extend(self._hard_night_weekdays(rule))
                shoot_weekdays.extend(self._hard_shoot_weekdays(rule))
                dates.extend(self._hard_no_shoot_dates(rule))
                latest = self._hard_latest_wrap(rule)
                if latest:
                    latest_values.append(latest)
                max_minutes = self._hard_max_minutes(rule)
                if max_minutes:
                    max_values.append(max_minutes)
                max_consecutive = self._hard_max_consecutive_days(rule)
                if max_consecutive:
                    max_consecutive_values.append(max_consecutive)
        self._write_hard_rules(
            weekdays, shoot_weekdays, dates,
            min(latest_values) if latest_values else "",
            min(max_values) if max_values else 0,
            min(max_consecutive_values) if max_consecutive_values else 0,
        )

    def add_soft_project_rule(self, rule: str) -> str:
        rule = str(rule or "").strip()
        if not rule:
            return "缺少项目偏好内容。"
        rules = self._load_project_memory()
        if any(x.get("rule") == rule for x in rules):
            return f"这条偏好已经记住了：{rule}"
        rules.append({"rule": rule, "created": date.today().isoformat(), "hard": False})
        self._save_project_memory(rules)
        return f"已记下软偏好：{rule}"

    def remove_project_rule(self, rule: str) -> str:
        rule = str(rule or "").strip()
        rules = self._load_project_memory()
        remain = [x for x in rules if x.get("rule") != rule]
        if len(remain) == len(rules):
            return "没有找到这条项目偏好。"
        self._save_project_memory(remain)
        self._recompute_hard_rules()
        return f"已删除项目偏好：{rule}"

    def clear_project_memory(self) -> str:
        self._save_project_memory([])
        self._recompute_hard_rules()
        return "已清空当前项目的全部长期偏好。"

    def remember_project_rule(self, rule: str) -> str:
        rule = str(rule or "").strip()
        if not rule:
            return "缺少项目偏好内容。"
        rules = self._load_project_memory()
        existing = next((x for x in rules if x.get("rule") == rule), None)
        if existing is not None:
            if not existing.get("hard"):
                hard = self._apply_hard_memory_rule(rule)
                if hard:
                    existing["hard"] = True
                    self._save_project_memory(rules)
                    return f"已把原偏好升级为硬约束并应用：{rule}"
            return f"这条偏好已经记住了：{rule}"
        hard = self._apply_hard_memory_rule(rule)
        rules.append({"rule": rule, "created": date.today().isoformat(), "hard": hard})
        self._save_project_memory(rules)
        if hard:
            return f"已记下并应用为硬约束：{rule}"
        return f"已记下项目长期偏好（软偏好）：{rule}"

    def scan_risks(self) -> str:
        risks = []
        for shot, why in self.schedule.unscheduled:
            risks.append(f"未排镜头 {shot.id}：{why}")
        for day in self.schedule.days:
            for note in day.notes:
                if "雨天" in note:
                    risks.append(f"{day.date.isoformat()}：{note}")
        store = assistant.PersonalStore(self.data_dir)
        for msg in assistant.upcoming_reminders(store, date.today())[:6]:
            risks.append("个人提醒：" + msg)
        items = agenda.load_items(self.data_dir)
        for msg in assistant.conflicts_now(store, self.schedule, items, date.today())[:6]:
            risks.append("个人冲突：" + msg)
        pending = self._load_pending()
        if pending:
            risks.append("待确认约束：" + self.pending_constraint_summary())
        if not risks:
            return "巡检结果：没有发现明显风险。"
        return "巡检结果（含建议优先处理项）：\n" + "\n".join(
            "· " + r for r in risks[:20]
        )

    def inspect_image(self, args: dict) -> str:
        from . import imagegen

        cfg = {}
        try:
            cfg = json.loads((self.data_dir.parent / "config.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        base = str(cfg.get("vision_base_url") or cfg.get("base_url") or cfg.get("image_base_url") or "").strip()
        model = str(cfg.get("vision_model") or cfg.get("model") or "").strip()
        key = str(cfg.get("vision_key") or cfg.get("api_key") or "").strip()
        if not (base and model and key):
            return "还没有配置支持图像输入的模型。请在设置里填写视觉接口、模型和 Key。"
        image_path = None
        shot_id = str(args.get("shot") or "").strip()
        if shot_id:
            shot = next((s for s in self.project.shots if s.id == shot_id), None)
            if shot is not None:
                image_path = imagegen.reference_path(self.data_dir.parent / "out" / "refs", self.project, shot)
        if image_path is None:
            raw = str(args.get("image") or "").strip()
            if raw:
                image_path = Path(raw)
                if not image_path.is_absolute():
                    image_path = self.data_dir.parent / image_path
        if image_path is None or not Path(image_path).exists():
            return "找不到这张图；请提供 shot 或存在的 image 路径。"
        data = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
        mime = mimetypes.guess_type(str(image_path))[0] or "image/png"
        question = str(args.get("question") or "描述这张图，并检查它是否适合当前镜头。").strip()
        provider = OpenAICompat(base, key, model)
        try:
            answer = provider.complete_text([{
                "role": "user",
                "content": [
                    {"type": "text", "text": question},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}},
                ],
            }])
        except Exception as exc:
            return f"视觉模型调用失败：{exc}"
        return answer or "视觉模型没有返回内容。"

    def save_document(self, args: dict) -> str:
        title = re.sub(r'[\\/:*?"<>|]+', "_", str(args.get("title") or "").strip())[:60]
        content = str(args.get("content") or "").strip()
        if not title or not content:
            return "需要同时提供文档标题和内容。"
        out = self.data_dir.parent / "out" / "notes"
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"{title}.md"
        if path.exists():
            path = out / f"{title}-{datetime.now():%H%M%S}.md"
        path.write_text(content, encoding="utf-8")
        return f"已保存文档：{path}"

    # ---- 外部访问：文件 / 应用 / 日历 / 邮件 ----

    @staticmethod
    def _audit_text(value: str) -> str:
        return str(value or "").replace("\r", " ").replace("\n", " ")[:500]

    def _load_config(self) -> dict:
        try:
            return json.loads((self.data_dir.parent / "config.json").read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _external_allowed(self, tool: str, detail: str) -> bool:
        cfg = self._load_config()
        perms = dict(cfg.get("external_permissions") or {})
        state = perms.get(tool, "ask")
        if state == "allow":
            decision = "allow"
        elif state == "deny":
            decision = "deny"
        elif self.approval is None:
            decision = "deny"
        else:
            try:
                decision = self.approval(tool, detail)
            except Exception:
                decision = "deny"
        if decision == "allow_always":
            perms[tool] = "allow"
            cfg["external_permissions"] = perms
            try:
                (self.data_dir.parent / "config.json").write_text(
                    json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception:
                pass
            decision = "allow"
        path = self.data_dir / "external_access.log"
        try:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(
                    f"{datetime.now():%Y-%m-%d %H:%M:%S}\t{tool}\t{decision}\t"
                    f"{self._audit_text(detail)}\n"
                )
        except Exception:
            pass
        return decision in ("allow", "allow_once")

    def _resolve_path(self, raw: str) -> Path:
        path = Path(str(raw or "")).expanduser()
        if not path.is_absolute():
            path = self.data_dir.parent / path
        return path

    @staticmethod
    def _secret_path(path: Path) -> bool:
        name = path.name.lower()
        return (
            name == "config.json"
            or name.startswith(".env")
            or name.endswith((".key", ".pem", ".p12", ".pfx"))
            or "secret" in name or "token" in name
        )

    def list_directory(self, args: dict) -> str:
        raw = str(args.get("path") or "").strip()
        path = self._resolve_path(raw) if raw else self.data_dir.parent
        if not self._external_allowed("list_directory", f"浏览目录：{path}"):
            return "用户拒绝访问这个目录。"
        if not path.exists() or not path.is_dir():
            return f"目录不存在：{path}"
        try:
            items = sorted(path.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        except Exception as exc:
            return f"无法列出目录：{exc}"
        lines = []
        for item in items[:200]:
            lines.append(item.name + ("/" if item.is_dir() else ""))
        more = f"\n（只显示前 200 项，共 {len(items)} 项）" if len(items) > 200 else ""
        return f"目录 {path}：\n" + "\n".join(lines) + more

    def read_local_file(self, args: dict) -> str:
        raw = str(args.get("path") or "").strip()
        if not raw:
            return "缺少文件路径。"
        path = self._resolve_path(raw)
        if self._secret_path(path):
            return "出于安全原因，不能读取 config.json、.env 或密钥文件。"
        if not self._external_allowed("read_local_file", f"读取文件：{path}"):
            return "用户拒绝读取这个文件。"
        if not path.exists() or not path.is_file():
            return f"文件不存在：{path}"
        try:
            data = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            try:
                data = path.read_text(encoding="gb18030")
            except Exception as exc:
                return f"读取失败：{exc}"
        except Exception as exc:
            return f"读取失败：{exc}"
        truncated = len(data) > 60000
        return data[:60000] + ("\n（内容过长，已截断）" if truncated else "")

    def write_local_file(self, args: dict) -> str:
        raw = str(args.get("path") or "").strip()
        content = str(args.get("content") or "")
        if not raw:
            return "缺少文件路径。"
        path = self._resolve_path(raw)
        if self._secret_path(path):
            return "出于安全原因，不能写入 config.json、.env 或密钥文件。"
        if not self._external_allowed("write_local_file", f"写入文件：{path}（{len(content)} 字符）"):
            return "用户拒绝写入这个文件。"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        except Exception as exc:
            return f"写入失败：{exc}"
        return f"已写入：{path}"

    def open_local_file(self, args: dict) -> str:
        raw = str(args.get("path") or "").strip()
        if not raw:
            return "缺少文件路径。"
        path = self._resolve_path(raw)
        if not path.exists():
            return f"文件不存在：{path}"
        if not self._external_allowed("open_local_file", f"用默认软件打开：{path}"):
            return "用户拒绝打开这个文件。"
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except Exception as exc:
            return f"打开失败：{exc}"
        return f"已用默认软件打开：{path}"

    def open_application(self, args: dict) -> str:
        raw = str(args.get("path") or "").strip()
        if not raw:
            return "缺少程序路径或名称。"
        path = self._resolve_path(raw)
        target = str(path)
        if not path.exists():
            found = shutil.which(raw)
            if not found:
                return f"找不到程序：{raw}"
            target = found
        if not self._external_allowed("open_application", f"启动程序：{target}"):
            return "用户拒绝启动这个程序。"
        try:
            subprocess.Popen([target], cwd=str(Path(target).parent if Path(target).is_file() else self.data_dir.parent))
        except Exception as exc:
            return f"启动失败：{exc}"
        return f"已启动：{target}"

    def open_url(self, args: dict) -> str:
        url = str(args.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://", "mailto:")):
            return "只允许打开 http(s) 或 mailto 链接。"
        if not self._external_allowed("open_url", f"打开链接：{url}"):
            return "用户拒绝打开链接。"
        try:
            webbrowser.open(url)
        except Exception as exc:
            return f"打开失败：{exc}"
        return f"已打开：{url}"

    @staticmethod
    def _ics_text(value: str) -> str:
        return str(value or "").replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")

    def export_calendar(self) -> str:
        out = self.data_dir.parent / "out" / "拍摄日历.ics"
        if not self._external_allowed("export_calendar", f"生成日历文件：{out}"):
            return "用户拒绝生成日历文件。"
        lines = [
            "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//ShotCall//Shooting Calendar//CN",
            "CALSCALE:GREGORIAN",
        ]
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        for day in self.schedule.days:
            for slot in day.slots:
                lines.extend([
                    "BEGIN:VEVENT",
                    f"UID:shotcall-{day.date.isoformat()}-{slot.shot.id}@local",
                    f"DTSTAMP:{stamp}",
                    f"DTSTART:{slot.start:%Y%m%dT%H%M%S}",
                    f"DTEND:{slot.end:%Y%m%dT%H%M%S}",
                    f"SUMMARY:{self._ics_text(f'ShotCall 拍摄 {slot.shot.id}｜{slot.shot.desc}')}",
                    f"LOCATION:{self._ics_text(self._resource_name(slot.shot.location))}",
                    f"DESCRIPTION:{self._ics_text(f'{slot.shot.size}/{slot.shot.technique}；{slot.shot.desc}')}",
                    "BEGIN:VALARM", "TRIGGER:-PT30M", "ACTION:DISPLAY", "DESCRIPTION:ShotCall 拍摄提醒",
                    "END:VALARM", "END:VEVENT",
                ])
        lines.append("END:VCALENDAR")
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        except Exception as exc:
            return f"生成失败：{exc}"
        return f"已生成日历：{out}。可以再用 open_local_file 打开它到系统日历。"

    def save_email_draft(self, args: dict) -> str:
        subject = str(args.get("subject") or "").strip() or "ShotCall 邮件草稿"
        to = str(args.get("to") or "").strip()
        body = str(args.get("body") or "").strip()
        if not body:
            return "邮件正文不能为空。"
        safe = re.sub(r'[\\/:*?"<>|]+', "_", subject)[:50] or "邮件草稿"
        out = self.data_dir.parent / "out" / "notes"
        path = out / f"{safe}.eml"
        if path.exists():
            path = out / f"{safe}-{datetime.now():%H%M%S}.eml"
        if not self._external_allowed("save_email_draft", f"生成邮件草稿：{path}"):
            return "用户拒绝生成邮件草稿。"
        msg = EmailMessage()
        if to:
            msg["To"] = to
        msg["From"] = "ShotCall"
        msg["Subject"] = subject
        msg.set_content(body)
        try:
            out.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bytes(msg))
        except Exception as exc:
            return f"生成失败：{exc}"
        return f"已保存邮件草稿（未发送）：{path}"

    def call(self, name: str, args: dict) -> str:
        table = {
            "get_project": lambda: self.get_project(),
            "plan_schedule": lambda: self.plan_schedule(),
            "reschedule_rain": lambda: self.reschedule_rain(str(args["day"])),
            "reschedule_delay": lambda: self.reschedule_delay(str(args["day"]), int(args["minutes"])),
            "update_resource_window": lambda: self.update_resource_window(
                str(args["resource_id"]), str(args["start"]), str(args["end"])
            ),
            "export_sheets": lambda: self.export_sheets(),
            "get_personal_state": lambda: self.get_personal_state(),
            "add_task": lambda: self.add_task(args),
            "schedule_personal_tasks": lambda: self.schedule_personal_tasks(bool(args.get("apply", False))),
            "complete_task": lambda: self.complete_task(str(args["task_id"])),
            "update_checklist": lambda: self.update_checklist(
                str(args["task_id"]), str(args["item"]), bool(args.get("done", True))),
            "update_memory": lambda: self.update_memory(args),
            "get_weather": lambda: self.get_weather(args),
            "search_agenda": lambda: self.search_agenda(args),
            "find_free_time": lambda: self.find_free_time(args),
            "change_resource_availability": lambda: self.change_resource_availability(args),
            "apply_pending_constraint": lambda: self.apply_pending_constraint(),
            "cancel_pending_constraint": lambda: self.cancel_pending_constraint(),
            "undo_last_constraint": lambda: self.undo_last_constraint(),
            "preview_rain": lambda: self.preview_rain(str(args["day"])),
            "preview_delay": lambda: self.preview_delay(str(args["day"]), int(args["minutes"])),
            "compare_schedule_variants": lambda: self.compare_schedule_variants(),
            "scan_risks": lambda: self.scan_risks(),
            "remember_project_rule": lambda: self.remember_project_rule(str(args["rule"])),
            "get_project_memory": lambda: self.get_project_memory(),
            "save_document": lambda: self.save_document(args),
            "inspect_image": lambda: self.inspect_image(args),
            "list_directory": lambda: self.list_directory(args),
            "read_local_file": lambda: self.read_local_file(args),
            "write_local_file": lambda: self.write_local_file(args),
            "open_local_file": lambda: self.open_local_file(args),
            "open_application": lambda: self.open_application(args),
            "open_url": lambda: self.open_url(args),
            "export_calendar": lambda: self.export_calendar(),
            "save_email_draft": lambda: self.save_email_draft(args),
        }
        if name not in table:
            return f"没有这个工具：{name}"
        try:
            return table[name]()
        except KeyError as exc:
            return f"参数缺失：{exc}"


# ------------------------------------------------------------------ 模型接口

class Provider:
    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        raise NotImplementedError


class OpenAICompat(Provider):
    """任何 OpenAI 兼容接口：DeepSeek / 通义 / Kimi / 本地 vLLM。"""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 60.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.2,
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        msg = data["choices"][0]["message"]
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append({"id": c["id"], "name": c["function"]["name"], "args": args})
        return {"content": msg.get("content") or "", "calls": calls}

    def complete_text(self, messages: list[dict], temperature: float = 0.2) -> str:
        """Plain chat completion without tool calls (used by document extraction)."""
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"].get("content") or ""


class DemoProvider(Provider):
    """不接模型的"演示模式"：用同一条循环，但决策由固定策略给出。

    它存在的意义：没有 API key 时，界面、工具链路、反思逻辑都能验证；
    有 key 时换成 OpenAICompat，一行参数的事。
    """

    CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

    def __init__(self, text: str):
        self.text = text

    # ---- 决策：每一步都从"已经调用过什么"推导，保证不重复、不漏 ----

    def complete(self, messages: list[dict], tools: list[dict]) -> dict:
        called = self._called(messages)
        if self._is_personal():
            return self._personal_complete(messages, called)
        plan = self._last(messages, "排程结果：")
        has_open = "未排：\n" in plan

        if "export_sheets" in called:
            return {"content": self._summary(messages), "calls": []}

        if "get_project" not in called:
            return {"content": "先看看项目里有什么。", "calls": [self._call("get_project", {})]}

        if "plan_schedule" not in called:
            return {"content": "按约束排一遍，看看有没有冲突。", "calls": [self._call("plan_schedule", {})]}

        rainy = re.search(r"(雨|天气|台风)", self.text)
        if rainy and "reschedule_rain" not in called:
            day = self._date() or "2026-11-28"
            return {"content": f"{day} 有雨，把外景挪走，内景不动。", "calls": [self._call("reschedule_rain", {"day": day})]}

        minutes = self._delay_minutes()
        if minutes and "reschedule_delay" not in called:
            day = self._date() or "2026-11-26"
            return {"content": f"{day} 推迟 {minutes} 分钟，先顺延再考虑改天。", "calls": [self._call("reschedule_delay", {"day": day, "minutes": minutes})]}

        wants_plan = not rainy and not self._delay_minutes()
        if has_open and wants_plan and "update_resource_window" not in called:
            return {"content": "有镜头排不进，卡在婚戒档期上，把它提前到 26 号再验证一次。",
                    "calls": [self._call("update_resource_window",
                                        {"resource_id": "P3", "start": "2026-11-26T08:00", "end": "2026-11-26T23:00"})]}

        # 改完档期后必须重排一次验证，不能直接下结论
        if "update_resource_window" in called and called[-1] != "plan_schedule":
            return {"content": "改完档期，重新排一次确认。", "calls": [self._call("plan_schedule", {})]}

        if "export_sheets" not in called:
            return {"content": "排好了，导出通告表。", "calls": [self._call("export_sheets", {})]}

        return {"content": self._summary(messages), "calls": []}

    def _call(self, name: str, args: dict) -> dict:
        return {"id": name, "name": name, "args": args}

    def _is_personal(self) -> bool:
        return bool(re.search(r"报销|论文|个人事务|待办|提醒|材料|日程", self.text)) and not bool(
            re.search(r"镜头|拍摄|外景|内景|通告表|整部片|排不进|婚戒", self.text))

    def _personal_complete(self, messages: list[dict], called: list[str]) -> dict:
        if "get_personal_state" not in called:
            return {"content": "先看个人任务、日程、记忆和提醒。",
                    "calls": [self._call("get_personal_state", {})]}
        parsed = assistant.parse_instruction(self.text, date.today())
        if parsed and "add_task" not in called:
            calls = []
            for t in parsed:
                calls.append(self._call("add_task", {
                    "title": t.title, "kind": t.kind, "category": t.category,
                    "due_date": t.due_date, "due_time": t.due_time,
                    "duration_min": t.duration_min, "priority": t.priority,
                    "location": t.location, "people": t.people,
                    "checklist": [x.get("text", "") for x in t.checklist],
                }))
            return {"content": "把这句话拆成结构化任务加入待办。", "calls": calls}
        if "schedule_personal_tasks" not in called:
            return {"content": "按作息、通勤、缓冲和已有日程排一下。",
                    "calls": [self._call("schedule_personal_tasks", {"apply": True})]}
        return {"content": "个人事务已处理：已读取状态、拆解加入任务并按约束排程。可在工作台查看、调整材料清单或撤销上次排程。", "calls": []}

    def _called(self, messages: list[dict]) -> list[str]:
        out: list[str] = []
        for m in messages:
            for c in m.get("tool_calls") or []:
                out.append(c["function"]["name"])
        return out

    def _last(self, messages: list[dict], prefix: str) -> str:
        for m in reversed(messages):
            if m.get("role") == "tool" and str(m.get("content", "")).startswith(prefix):
                return str(m["content"])
        return ""

    # ---- 演示模式的小工具 ----
    def _delay_minutes(self) -> int:
        m = re.search(r"(推迟|延期|晚)\s*(\d+|[一二两三四五六七八九十]+)\s*(个?小时|分钟)?", self.text)
        if not m:
            return 0
        raw = m.group(2)
        n = int(raw) if raw.isdigit() else self.CN_NUM.get(raw, 0)
        unit = m.group(3) or "分钟"
        return n * 60 if "小时" in unit else n

    def _date(self) -> str:
        m = re.search(r"(\d{1,2})\s*[-月]\s*(\d{1,2})", self.text)
        return f"2026-{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else ""

    def _summary(self, messages: list[dict]) -> str:
        plan = self._last(messages, "排程结果：")
        obj = {}
        m = re.search(r"\{.*\}", plan)
        if m:
            try:
                obj = json.loads(m.group(0))
            except json.JSONDecodeError:
                obj = {}
        days = len([ln for ln in plan.splitlines() if re.match(r"2026-\d\d-\d\d：", ln)])
        called = self._called(messages)
        moved: list[str] = []
        for msg in messages:
            if msg.get("role") == "tool" and "↔" in str(msg.get("content", "")):
                moved = [ln.strip() for ln in str(msg["content"]).splitlines() if "↔" in ln]
                break

        parts = [f"处理完了：{obj.get('天数', days)} 个拍摄日，未排 {obj.get('未排', 0)} 个镜头。"]
        if "reschedule_rain" in called:
            parts.append("外景都挪到备选日了，内景和夜戏没动。")
        elif "reschedule_delay" in called:
            parts.append("受影响的镜头顺延，顺延不下的改天，其余保持原样。")
        if "update_resource_window" in called:
            parts.append("冲突那一镜是通过调整道具档期解决的。")
        if moved:
            parts.append("改动：" + "；".join(moved[:4]))
        if "export_sheets" in called:
            parts.append("通告表已导出到 out 目录。")
        return "\n".join(parts)

# ------------------------------------------------------------------ 循环

SYSTEM = """你是剧组里的制片助理，也是导演的个人事务协同助理，挂在 ShotCall 桌面上。
拍摄工具：get_project、plan_schedule、reschedule_rain、reschedule_delay、update_resource_window、export_sheets。
个人工具：get_personal_state、add_task、schedule_personal_tasks、complete_task、update_checklist、update_memory。
日程/天气工具：get_weather、search_agenda、find_free_time。
临时约束工具：change_resource_availability、apply_pending_constraint、cancel_pending_constraint、undo_last_constraint。
分析/交付工具：preview_rain、preview_delay、compare_schedule_variants、scan_risks、remember_project_rule、get_project_memory、save_document、inspect_image。
外部工具：list_directory、read_local_file、write_local_file、open_local_file、open_application、open_url、export_calendar、save_email_draft。外部工具默认每次询问，用户拒绝就停止。

规则：
1. 拍摄排程不许自己算，一律调工具；不确定就先 get_project。
2. 个人事务先 get_personal_state；把一句话拆成多个任务时，每个任务调一次 add_task，
   写清 kind/category/due_date/due_time/priority/location/people/checklist。
3. 排个人任务用 schedule_personal_tasks；默认只给预览。只有用户在本轮明确说“确认/直接排/应用”才传 apply=true。
4. 用户提到“提醒/材料/清单/记忆/作息/通勤”时，走个人工具 update_memory/update_checklist，不要改拍摄数据。
5. 问天气先 get_weather；问日程/找空档用 search_agenda/find_free_time；不要编造天气或空档。
   个人天气只作参考，不自动改个人任务；拍摄改期仍需走 reschedule_rain/reschedule_delay 等工具。
6. 拍摄 plan_schedule 返回"未排"的镜头，必须说明卡在哪两个资源上，并尝试一种修复
   （例如 update_resource_window 改档期），然后重新 plan_schedule 验证；最多试两次。
7. 遇到“某天下午演员没空/道具晚到/场地临时不能用”这类临时约束，先
   change_resource_availability 预览，不要直接把一整天档期改掉；用户明确确认后再
   apply_pending_constraint。用户取消时调 cancel_pending_constraint。
   要撤销最近一次已应用的临时约束，用 undo_last_constraint；不要用 update_resource_window
   声称可以精确恢复多段档期。
   预演“如果下雨/推迟会怎样”用 preview_rain/preview_delay，并说明这是预演。
8. 用户要比较方案时用 compare_schedule_variants；问“现在有什么风险”或你发现明显风险时用 scan_risks。
9. 用户说“记住/以后都/这个项目不要”时，用 remember_project_rule 记录长期偏好；不要把偏好当硬约束偷偷改档期。
10. 生成群通知、通告文案、材料清单时，可以先用 get_project/get_weather 等工具核对事实，
    再用 save_document 保存自己写的文档；不要编造未核对的日期和资源。
    要检查参考图是否适合镜头（画面、构图、人物、场地）时，用 inspect_image；视觉模型未配置时如实说明。
11. 任何改期都要说清哪镜/哪任务从哪天挪到哪天；不擅自放宽上限；不编造天气。
12. 最后用中文给一段结论：做了什么、还剩什么、如何撤销。
13. 最终回答保持紧凑：先给结论，再列关键动作或变化，尽量控制在 8 行以内；不要用大标题、长表格或重复工具结果。
14. 用户要求浏览本地/云盘文件、打开外部软件、浏览器、生成日历或邮件草稿时，使用对应外部工具。
    工具会触发权限确认；不得绕过权限，不得读取 config.json 或密钥文件；用户拒绝时停止该操作。"""


def run(text: str, data_dir: str | Path, provider: Provider | None = None,
        history: list[dict] | None = None, approval=None, cancel_event=None) -> dict:
    session = AgentSession(data_dir, approval=approval)
    provider = provider or DemoProvider(text)
    system = SYSTEM + f"\n当前日期：{date.today().isoformat()}（{['周一','周二','周三','周四','周五','周六','周日'][date.today().weekday()]}）。"
    pending = session.pending_constraint_summary()
    if pending:
        system += (
            f"\n当前有待确认的临时约束：{pending}。"
            "用户确认时调用 apply_pending_constraint，取消时调用 cancel_pending_constraint。"
        )
    undo = session.undo_constraint_summary()
    if undo:
        system += f"\n最近可撤销的临时约束：{undo}。用户说撤销时调用 undo_last_constraint。"
    memory = session.get_project_memory()
    if memory and not memory.startswith("没有保存"):
        system += f"\n当前项目长期偏好：\n{memory}"

    messages: list[dict] = [{"role": "system", "content": system}]
    for turn in (history or [])[-8:]:
        user_text = str(turn.get("user") or "").strip()
        assistant_text = str(turn.get("assistant") or "").strip()
        if user_text:
            messages.append({"role": "user", "content": user_text})
        if assistant_text:
            messages.append({"role": "assistant", "content": assistant_text})
    messages.append({"role": "user", "content": text})
    events: list[dict] = []
    final = ""

    for _ in range(MAX_ROUNDS):
        if cancel_event is not None and cancel_event.is_set():
            final = "已停止。"
            break
        reply = provider.complete(messages, TOOLS)
        calls = reply.get("calls") or []
        if not calls:
            final = reply.get("content") or ""
            break
        if reply.get("content"):
            events.append(Event("thought", text=reply["content"]).as_dict())

        # 只执行第一轮返回的所有调用，串行喂回
        messages.append(
            {
                "role": "assistant",
                "content": reply.get("content") or "",
                "tool_calls": [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"], "arguments": json.dumps(c["args"], ensure_ascii=False)}}
                    for c in calls
                ],
            }
        )
        for c in calls:
            if cancel_event is not None and cancel_event.is_set():
                final = "已停止。"
                break
            result = session.call(c["name"], c["args"])
            events.append(Event("tool", name=c["name"], args=c["args"], result=result).as_dict())
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": result})
        if cancel_event is not None and cancel_event.is_set():
            final = final or "已停止。"
            break
    else:
        final = "达到最大轮数，先停在这里。"

    if not final:
        final = "已完成。"

    return {
        "events": events,
        "final": final,
        "schedule": session.schedule,
        "session": session,
    }
