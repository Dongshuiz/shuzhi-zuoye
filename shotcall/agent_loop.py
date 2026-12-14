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

import json
import re
import urllib.request
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import reflow
from .models import Window, parse_dt
from .scheduler import schedule
from .store import load_project, write_json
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
]

KIND_FILE = {"location": "locations", "cast": "cast", "prop": "props", "equipment": "equipment"}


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

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.reset()

    def reset(self) -> None:
        self.project = load_project(self.data_dir)
        end = self.project.start_date + timedelta(days=9)
        self.weather = load_weather(
            self.project.lat, self.project.lon, self.project.start_date, end,
            self.data_dir / "weather_cache.json", offline=True,
        )
        self.schedule = schedule(self.project, weather=self.weather)

    # ---- 工具 ----

    def get_project(self) -> str:
        p = self.project
        res = []
        for r in p.resources.values():
            if r.windows:
                spans = "、".join(f"{w.start:%m-%d %H:%M}–{w.end:%m-%d %H:%M}" for w in r.windows)
            else:
                spans = "全程"
            res.append(f"{r.id} {r.name}（{r.kind}）：{spans}")
        shots = [f"{s.id} 第{s.scene}场 {s.size}/{s.technique} 场景={s.location} 人={','.join(s.cast) or '无'} 道具={','.join(s.props) or '无'} 器材={','.join(s.equipment) or '无'}" for s in p.shots]
        return (
            f"项目：{p.title}；{len(p.scenes)} 场 / {len(p.shots)} 镜；"
            f"可拍日 {', '.join(d.isoformat() for d in p.candidates_days())}\n"
            f"资源：\n" + "\n".join(res) + "\n镜头：\n" + "\n".join(shots)
        )

    def plan_schedule(self) -> str:
        self.schedule = schedule(self.project, weather=self.weather)
        return self._brief()

    def _brief(self) -> str:
        s = self.schedule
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

    def reschedule_delay(self, day: str, minutes: int) -> str:
        new, changes = reflow.delay_day(self.project, self.schedule, date.fromisoformat(day), int(minutes))
        self.schedule = new
        return "\n".join(changes) + "\n" + self._brief()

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
                    return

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

SYSTEM = """你是剧组里的制片助理，服务对象是拍短片的导演兼摄影。
你能调用工具：get_project、plan_schedule、reschedule_rain、reschedule_delay、update_resource_window、export_sheets。

规则：
1. 排程不许自己算，一律调工具；不确定就先 get_project。
2. 如果 plan_schedule 返回"未排"的镜头，必须说明卡在哪两个资源上，并尝试一种修复
   （例如 update_resource_window 改档期），然后重新 plan_schedule 验证；最多试两次。
3. 任何改期都要说清哪镜从哪天挪到哪天。
4. 不擅自放宽每日上限；不编造天气。
5. 最后用中文给一段结论，包含：排了几天、哪天拍什么、还有什么没解决。"""


def run(text: str, data_dir: str | Path, provider: Provider | None = None) -> dict:
    session = AgentSession(data_dir)
    provider = provider or DemoProvider(text)

    messages: list[dict] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": text},
    ]
    events: list[dict] = []
    final = ""

    for _ in range(MAX_ROUNDS):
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
            result = session.call(c["name"], c["args"])
            events.append(Event("tool", name=c["name"], args=c["args"], result=result).as_dict())
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": result})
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
