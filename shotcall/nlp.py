"""自然语言 → 结构化指令。

课堂上要演示“模糊指令澄清”，所以这里刻意做成**规则 + 置信度**的可解释解析：
每一条解析都给出“我根据什么这么理解”，拿不准就反问，而不是硬猜。

真实产品里这一层可以换成 LLM 函数调用；接口保持一致即可（见 docs/设计文档.md）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

VAGUE = ["尽快", "有空", "差不多", "过几天", "回头", "看情况", "下周", "这周", "找个时间"]


@dataclass
class Intent:
    action: str                      # plan / reschedule / export / query / clarify / chat
    params: dict = field(default_factory=dict)
    ambiguity: list[str] = field(default_factory=list)
    question: str = ""
    assume: str = ""
    confidence: float = 0.0
    basis: list[str] = field(default_factory=list)

    def describe(self) -> str:
        parts = [f"意图={self.action}", f"置信度={self.confidence:.2f}"]
        if self.basis:
            parts.append("依据：" + "、".join(self.basis))
        if self.ambiguity:
            parts.append("歧义：" + "、".join(self.ambiguity))
        return " | ".join(parts)


def _dates_in(text: str, today: date) -> list[date]:
    out: list[date] = []
    for m in re.finditer(r"(\d{1,2})\s*[-月]\s*(\d{1,2})", text):
        month, day = int(m.group(1)), int(m.group(2))
        for year in (today.year, today.year + 1):
            try:
                out.append(date(year, month, day))
                break
            except ValueError:
                continue
    for word, delta in (("今天", 0), ("明天", 1), ("后天", 2), ("大后天", 3)):
        if word in text:
            out.append(today + timedelta(days=delta))
    for m in re.finditer(r"(下?)([一二三四五六日天])", text):
        if "周" not in text[max(0, m.start() - 1): m.start() + 2]:
            continue
        target = WEEKDAY[m.group(2)]
        delta = (target - today.weekday()) % 7
        if m.group(1) == "下":
            delta += 7 if delta else 7
        out.append(today + timedelta(days=delta))
    # 去重保序
    seen, uniq = set(), []
    for d in out:
        if d not in seen:
            seen.add(d)
            uniq.append(d)
    return uniq


def parse(text: str, today: date) -> Intent:
    t = text.strip()
    intent = Intent(action="chat")

    # 1) 动作识别
    if re.search(r"(排|安排|排期|计划|顺序|拍摄|开拍|拍完|拍了)", t):
        intent.action = "plan"
        intent.basis.append("出现“排/安排/拍摄”等排程动词")
    if re.search(r"(延期|推迟|改期|重排|下雨|下雨了|临时|加急|插入|改成)", t):
        intent.action = "reschedule"
        intent.basis.append("出现“延期/改期/临时/下雨”等变更词")
    if re.search(r"(导出|表格|通告|excel|xlsx|打印|发我)", t, re.I):
        intent.action = "export"
        intent.basis.append("出现“导出/表格/通告”等交付词")
    if re.search(r"(为什么|冲突|排不进|哪一天|几号)", t):
        if intent.action == "chat":
            intent.action = "query"
            intent.basis.append("出现疑问/冲突查询词")

    # 2) 实体
    shots = re.findall(r"(\d+)\s*-\s*(\d+)", t)
    if shots:
        intent.params["shots"] = [f"{a}-{b}" for a, b in shots]
        intent.basis.append(f"识别到镜号 {intent.params['shots']}")

    scenes = re.findall(r"第\s*(\d+)\s*场", t)
    if scenes:
        intent.params["scenes"] = scenes
        intent.basis.append(f"识别到场次 {scenes}")

    dates = _dates_in(t, today)
    if dates:
        intent.params["dates"] = [d.isoformat() for d in dates]
        intent.basis.append("识别到日期 " + "、".join(d.strftime("%m-%d") for d in dates))

    if re.search(r"(雨|天气|台风|下雪)", t):
        intent.params["weather"] = True
        intent.basis.append("提到天气，需要查预报")

    # 3) 模糊表述
    for word in VAGUE:
        if word in t:
            intent.ambiguity.append(word)

    if intent.action == "plan":
        intent.confidence = 0.9 if dates else 0.75
    elif intent.action == "reschedule":
        intent.confidence = 0.85 if dates else 0.6
    elif intent.action == "export":
        intent.confidence = 0.9
    elif intent.action == "query":
        intent.confidence = 0.7
    else:
        intent.confidence = 0.3

    # 4) 需要澄清的情况
    if intent.ambiguity:
        intent.question = _clarify(intent, t)
        intent.assume = _assume(intent)
        intent.confidence = min(intent.confidence, 0.5)

    return intent


def _clarify(intent: Intent, text: str) -> str:
    words = "、".join(intent.ambiguity)
    if "下周" in intent.ambiguity:
        return (
            "“下周”我按「下一个自然周（周一起）」理解，具体要排哪一天？\n"
            "  A. 下周一至周三（优先上午）\n"
            "  B. 下一个有档期的空闲日，越早越好\n"
            "  C. 你直接给日期"
        )
    if any(w in intent.ambiguity for w in ("尽快", "有空", "过几天", "找个时间", "回头")):
        return (
            f"“{words}”没有确切时间。请选一个：\n"
            "  A. 最早的可行日（不晚于三天内）\n"
            "  B. 本周内任意一天，优先上午\n"
            "  C. 给我具体日期"
        )
    return f"“{words}”含义不明确，能补一个具体日期或时间范围吗？"


def _assume(intent: Intent) -> str:
    if "下周" in intent.ambiguity:
        return "按「下一个自然周」处理，取该周内最早可行日"
    return "按「最早的可行日」处理"


def apply_clarification(intent: Intent, answer: str, today: date) -> Intent:
    """用户回答了澄清问题后，把答案并回参数。"""
    a = answer.strip().upper()
    if intent.action in ("plan", "reschedule"):
        if a.startswith("A"):
            intent.params["window"] = ("earliest", 3)
            intent.ambiguity.clear()
            intent.confidence = 0.85
            intent.basis.append("用户选择 A：最早可行日")
        elif a.startswith("B"):
            intent.params["window"] = ("week", 7)
            intent.ambiguity.clear()
            intent.confidence = 0.85
            intent.basis.append("用户选择 B：本周内")
        elif a.startswith("C"):
            intent.basis.append("用户选择 C：等待具体日期")
        else:
            dates = _dates_in(answer, today)
            if dates:
                intent.params["dates"] = [d.isoformat() for d in dates]
                intent.ambiguity.clear()
                intent.confidence = 0.9
                intent.basis.append("用户给出具体日期")
    return intent
