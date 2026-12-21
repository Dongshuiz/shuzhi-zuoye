"""生成 ShotCall 提交用 Word 文档。"""
from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(r"D:\工作鱼\shotcall")
DOCS = ROOT / "docs"
OUT = Path(r"D:\Desktop\ShotCall-提交物")
OUT.mkdir(parents=True, exist_ok=True)
BLUE = RGBColor(0x2E, 0x53, 0xC9)
INK = RGBColor(0x1B, 0x25, 0x35)


def set_cn_font(run, name="Microsoft YaHei", size=None, bold=None, color=None):
    run.font.name = name
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    if size:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if color:
        run.font.color.rgb = color


def style_doc(doc: Document) -> None:
    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.25
    for name, size in (("Title", 28), ("Heading 1", 18), ("Heading 2", 14), ("Heading 3", 11.5)):
        style = doc.styles[name]
        style.font.name = "Microsoft YaHei"
        style._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        style.font.size = Pt(size)
        style.font.color.rgb = INK


def heading(doc, text, level=1):
    p = doc.add_paragraph(text, style=f"Heading {level}")
    p.paragraph_format.space_before = Pt(12)
    p.paragraph_format.space_after = Pt(6)
    for r in p.runs:
        set_cn_font(r, bold=True, color=BLUE if level == 1 else INK)
    return p


def para(doc, text, bold=False, size=10.5, color=None, align=None):
    p = doc.add_paragraph()
    r = p.add_run(text)
    set_cn_font(r, size=size, bold=bold, color=color)
    if align is not None:
        p.alignment = align
    return p


def bullet(doc, text):
    p = doc.add_paragraph(style="List Bullet")
    r = p.add_run(text)
    set_cn_font(r)
    return p


def table(doc, headers, rows, widths=None):
    t = doc.add_table(rows=1, cols=len(headers))
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.style = "Light Grid Accent 1"
    for i, h in enumerate(headers):
        cell = t.rows[0].cells[i]
        cell.text = ""
        r = cell.paragraphs[0].add_run(h)
        set_cn_font(r, size=9.5, bold=True)
    for row in rows:
        cells = t.add_row().cells
        for i, value in enumerate(row):
            cells[i].text = ""
            r = cells[i].paragraphs[0].add_run(str(value))
            set_cn_font(r, size=9.5)
    if widths:
        for row in t.rows:
            for i, w in enumerate(widths):
                row.cells[i].width = Cm(w)
    doc.add_paragraph()
    return t


def image(doc, path, caption, width=15.5):
    if not Path(path).exists():
        return
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run()
    run.add_picture(str(path), width=Cm(width))
    cap = doc.add_paragraph()
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = cap.add_run(caption)
    set_cn_font(r, size=9, color=RGBColor(0x64, 0x70, 0x82))


def build_report() -> Path:
    doc = Document()
    style_doc(doc)
    sec = doc.sections[0]
    sec.top_margin = Cm(2.1)
    sec.bottom_margin = Cm(2.1)
    sec.left_margin = Cm(2.4)
    sec.right_margin = Cm(2.4)

    # 封面
    for _ in range(4):
        doc.add_paragraph()
    para(doc, "ShotCall", size=36, bold=True, color=BLUE, align=WD_ALIGN_PARAGRAPH.CENTER)
    para(doc, "拍摄排程工作台", size=22, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER)
    para(doc, "个人标志性成果 · 作品说明文档", size=14, color=RGBColor(0x64, 0x70, 0x82),
         align=WD_ALIGN_PARAGRAPH.CENTER)
    for _ in range(6):
        doc.add_paragraph()
    para(doc, "《数智编程技术基础及应用》", size=12, align=WD_ALIGN_PARAGRAPH.CENTER)
    para(doc, "版本 3.0　|　2026 年 12 月", size=11, color=RGBColor(0x64, 0x70, 0x82),
         align=WD_ALIGN_PARAGRAPH.CENTER)
    doc.add_page_break()

    heading(doc, "一、问题与用户")
    para(doc, "ShotCall 面向“一个人管全部档期”的短片剧组制片、导演和编剧。拍摄排期并不是把场次按顺序填进日历：场地开放日期、演员档期、道具到货时间、光线时段、每日工时和天气会同时出现，Excel 手工挪格子很容易漏掉约束。")
    para(doc, "典型麻烦时刻：")
    bullet(doc, "场地只在几天开放，演员可用日又互相错开，人工排程容易漏资源；")
    bullet(doc, "临时下雨或演员迟到，整张通告表要重排，且需要告诉每个人改了什么；")
    bullet(doc, "个人提醒、拍摄日程、通知邮件和参考图分散在多个工具里；")
    bullet(doc, "普通聊天窗口没有本地数据、没有求解器，无法保证结果遵守约束。")
    para(doc, "三个用户故事：")
    bullet(doc, "制片说“28 号下雨了怎么办”，系统查天气、找受影响的外景镜头，给出改期预览，确认后才写入。")
    bullet(doc, "导演说“把整部片排一下”，智能体调用工具和 CSP，排不进的镜头必须说明卡在哪个资源上。")
    bullet(doc, "现场说“26 号下午林没空”，系统先做临时约束预览，确认后应用，并可撤销。")

    heading(doc, "二、设计内容")
    heading(doc, "2.1 需求说明", 2)
    para(doc, "具体用户：独立短片剧组的制片/导演，通常一个人既要管分镜，也要协调演员和场地。现在用 Excel 排期、微信问档期、备忘录记提醒；ShotCall 把这些环节放进一个有本地数据、有 AI 入口的原生桌面程序。")
    heading(doc, "2.2 范围界定", 2)
    table(doc, ["做什么", "明确不做什么"], [
        ["剧本/分镜导入；资源档期；CSP 排程；个人事务；智能体；项目库；导出", "不做网页/H5 交付；不做游戏；不做通用 shell/桌面自动点击；不做多人协同"],
    ], widths=[9.0, 8.0])
    heading(doc, "2.3 功能结构", 2)
    para(doc, "主界面分为工作台、拍摄排程、编导日程、智能体四个工作区；项目/数据层以 SQLite 9 张表为核心，JSON 作为镜像和项目库存档；`out/` 存放参考图、通告、日历和文档，随项目切换。")
    heading(doc, "2.4 界面与导航", 2)
    para(doc, "视觉规范：暖色纸面背景、深色正文、蓝色强调；标题为展示字体，正文为微软雅黑；状态栏、空状态、错误提示统一。资源面板默认收起，可记忆展开状态；小窗口统一品牌条和标题层级。")
    para(doc, "空状态与错误处理：无镜头时给出引导；无档期显示“全程可用”；AI 未配置/网络失败给明确提示并保留输入；外部访问默认询问；智能体运行中禁止切换项目；导入前自动备份。")
    image(doc, DOCS / "预览-工作台-EX.png", "图 1 工作台：个人事务、提醒与个性化记忆")
    image(doc, DOCS / "预览-排程-当前.png", "图 2 拍摄排程：按天通告表与资源档期")
    heading(doc, "2.5 数据设计", 2)
    table(doc, ["表", "作用", "主要字段"], [
        ["projects", "项目元数据与偏好", "title、start_date、days、city、preferences_json"],
        ["scenes", "场次", "scene_id、title、location、time_of_day"],
        ["shots", "镜头", "shot_id、scene、size、technique、duration_min、cast/props/equipment、daylight、must_day"],
        ["resources", "资源/档期", "resource_id、kind、name、windows_json、blackouts_json、daily_max_min"],
        ["agenda_items", "编导日程", "title、date、start、end、category、priority"],
        ["tasks", "个人任务/提醒", "title、kind、due_date、due_time、status、remind_at"],
        ["profile", "个性化记忆", "key、value_json"],
        ["history", "操作历史", "操作记录"],
        ["meta", "元数据", "schema_version"],
    ], widths=[2.8, 3.8, 10.4])
    para(doc, "读写流程：`store.py` 从 SQLite 读成 Project/Resource；`db.py` 维护表结构并支持旧库迁移；JSON 文件做项目库存档和可读镜像；项目切换时数据库、JSON、项目记忆、智能体历史、待确认约束、撤销记录和 `out/` 一起切换。")
    heading(doc, "2.6 AI 流程设计", 2)
    para(doc, "流程：用户自然语言 → OpenAI 兼容模型（默认 DeepSeek）→ 35 个工具 → AgentSession → CSP/数据校验 → 最终回答。模型负责理解意图、选择工具和解释；求解器负责约束满足、日期/资源/工时校验。模型不能跳过校验直接改排程结果。")
    para(doc, "提示词策略：项目摘要、近期对话、硬约束、风险和工具结果作为上下文；要求区分软偏好与硬约束，生成文档前确认关键信息，回答尽量短。AI 抽取剧本时，除镜头外还提取资源档期，并在预览里提示。")
    para(doc, "控制权：模型决定调用哪个工具；代码决定工具能做什么、何时必须询问、排程是否合法、何时停止。智能体有停止、重试、复制；停止在模型/工具边界生效，模型请求有超时保护。失败时给错误提示、保留输入，不崩溃。")
    heading(doc, "2.7 技术选型", 2)
    table(doc, ["选择", "理由", "备选/取舍"], [
        ["Tkinter", "原生 Windows、无浏览器壳、打包体积小", "网页/Electron 被排除；课程要求桌面本地能力"],
        ["SQLite", "本地持久化、便于项目库备份", "单 JSON 已升级为 SQLite + JSON 镜像"],
        ["PyInstaller", "单文件 exe，便于交付", "配合 Inno Setup 形成安装程序"],
        ["DeepSeek/OpenAI 兼容", "中文强、可替换、API Key 本机配置", "模型不直接排期，求解器独立"],
        ["CSP+回溯", "可解释、可复现、能报未排原因", "不将日期计算交给模型"],
        ["Pillow/openpyxl/python-docx/pypdf", "参考图、表格、Word、PDF 导入导出", "纯本地依赖"],
    ], widths=[4.5, 6.5, 6.0])
    heading(doc, "2.8 迭代计划", 2)
    table(doc, ["轮次", "目标", "结果"], [
        ["v1", "排程引擎与桌面主线", "数据模型、CSP、Tk 窗口、导入导出、项目库"],
        ["v2", "AI 进入核心、SQLite", "35 工具、自由文本导入、临时约束、权限、项目记忆"],
        ["v3", "交付形态与稳定性", "项目隔离、项目库管理、分页设置、硬约束、资源禁排、安装程序"],
    ], widths=[1.6, 6.0, 9.4])

    heading(doc, "三、方案与功能")
    para(doc, "最终形态是 Windows 原生桌面软件，核心闭环为：导入/录入 → 资源与偏好 → CSP 排程/智能体调度 → 通告/个人事务 → 通知/导出 → 项目库存档。")
    bullet(doc, "工作台：自然语言任务、提醒时间、材料清单、冲突检查、个性化记忆、天气定位。")
    bullet(doc, "拍摄排程：按天通告、资源档期/禁排/每日上限、手动 CSP、手动重排、雨天/延期预演、方案对比、风险巡检。")
    bullet(doc, "硬约束：周几不拍夜戏/全天不拍、禁拍日期、最晚收工、每日最多拍摄时长、最多连续拍摄天数、资源禁排时段。")
    bullet(doc, "智能体：自然语言工具调用、临时约束预览-确认-撤销、项目长期记忆、通知/邮件/日历草稿、外部访问权限与审计。")
    bullet(doc, "项目库：存档、切换、复制、重命名、删除、新建空项目、导入/新建前自动备份。")
    bullet(doc, "导入导出：Excel/Word/PDF 分镜、AI 自由文本、Fountain/FDX、通告表、参考图、画廊。")
    image(doc, DOCS / "预览-智能体-新功能.png", "图 3 智能体：自然语言、工具与项目记忆")
    image(doc, DOCS / "预览-排程-资源展开分类.png", "图 4 资源档期：展开查看与编辑入口")

    heading(doc, "四、安装与运行")
    para(doc, "系统环境：Windows 10/11 x64；安装程序为 Inno Setup 生成的 `ShotCall-Setup.exe`，安装到当前用户目录，不需要管理员权限。")
    para(doc, "安装步骤：双击安装程序 → 选择安装目录 → 完成 → 从开始菜单或桌面启动。首次启动后，在“设置”填写模型 API Key；不填可以浏览示例项目，但智能体不可用。")
    para(doc, "已知限制：")
    bullet(doc, "模型 API 需要网络；失败时有提示，不崩溃。")
    bullet(doc, "视觉检查需要单独配置支持图像输入的模型；不配置时不可用。")
    bullet(doc, "连续拍摄上限采用排程后硬校验，超限镜头转未排，不做自动跨日求解。")
    bullet(doc, "参考图画廊支持查看和打开原图；单张删除/重生成/历史版本尚未加入。")
    bullet(doc, "外部访问默认询问，但自由 shell 和桌面自动点击未开放。")

    heading(doc, "五、源码与视频")
    para(doc, "GitHub 仓库：https://github.com/Dongshuiz/shuzhi-zuoye （提交记录包含初始化、v1、v2、v3 四次提交）")
    para(doc, "演示视频：72 秒，已由本人配音；视频链接：https://github.com/Dongshuiz/shuzhi-zuoye/blob/main/media/ShotCall-demo-final.mp4")
    para(doc, "演示视频详细脚本见 `docs/演示视频脚本.md`；录制时必须由本人出声讲解。")

    heading(doc, "六、工具说明")
    table(doc, ["工具/技术", "用途", "为什么"], [
        ["Python 3.12", "开发语言", "生态成熟，便于本地桌面、SQLite、文档和图像处理"],
        ["Tkinter/ttk", "GUI", "原生 Windows 窗口，不依赖浏览器"],
        ["SQLite", "本地数据库", "单机、零配置、支持项目库存档"],
        ["PyInstaller", "生成 exe", "单文件交付"],
        ["Inno Setup", "Windows 安装程序", "开始菜单/桌面快捷方式/卸载"],
        ["DeepSeek / OpenAI 兼容模型", "自然语言和工具调用", "中文强、可替换；本地求解器保证约束"],
        ["Pillow", "参考图和缩略图画廊", "图像读写"],
        ["openpyxl/python-docx/pypdf", "表格/Word/PDF 导入导出", "课程要求常见文档格式"],
        ["Git/GitHub", "版本记录", "三轮迭代证据"],
    ], widths=[4.2, 6.0, 6.8])

    heading(doc, "七、AI 使用")
    para(doc, "AI 编程助手（DeepSeek Harness）在本项目中生成/辅助了界面、排程工具、SQLite/项目库、智能体工具循环、权限控制、文档和测试脚本；本人提出需求、选择方案、设定边界并运行验收。")
    para(doc, "提示词策略：先定控制权（模型负责理解，CSP 负责合法），再写具体规格；要求 AI 自查测试；要求区分硬约束/软偏好、保护数据、外部访问默认询问、项目状态隔离；重要模块必须解释原因。")
    para(doc, "本人判断与修改：坚持原生桌面而非浏览器；保留手动 CSP/重排作为兜底；要求项目记忆、历史、输出文件隔离到项目；加入硬约束和资源禁排；未开放任意 shell 和桌面点击；最后运行安装包、切换项目、导入和 AI 流程验收。完整版本见单独文件《ShotCall-AI使用说明.docx》。")

    heading(doc, "八、迭代过程")
    para(doc, "第一轮（2026-12-14）：完成数据模型、CSP、Tk 原生界面、导入导出、项目库和参考图。目标是先让排程主线确定性跑通；样例项目 11 镜排出 10 镜，未排镜头给出资源冲突原因。")
    para(doc, "第二轮（12-16 至 12-17）：AI 进入核心，加入 35 个工具、自由文本剧本导入、临时约束、风险巡检、项目记忆、SQLite 9 张表、外部访问权限和审计。目标是从“工具”变成“智能体工作台”，同时保留人工确认和手动路径。")
    para(doc, "第三轮（12-18 至 12-19）：项目状态隔离、项目库管理、设置分页、参考图画廊、导入前备份、资源禁排/每日上限、全面硬约束、安装程序与提交文档。目标是能交付、能恢复、能控制。")
    para(doc, "设计与成品差异：早期设计文档写的是网页版/规则解析，但用户明确要求原生软件后，改为 Tkinter 桌面；AI 从辅助变成核心入口；计时/约束从“偏好”细化为硬约束；数据从 JSON 升级为 SQLite + JSON 镜像。")

    heading(doc, "九、完成度对照表")
    table(doc, ["模块", "功能", "状态", "说明"], [
        ["录入", "结构化分镜/资源导入", "已完成", "Excel/Word/CSV/文本 + 预览确认 + 备份"],
        ["录入", "AI 自由文本导入", "已完成", "Word/PDF/TXT/Fountain/FDX，后台线程，资源档期写入"],
        ["排程", "CSP/手动 CSP/手动重排", "已完成", "保留手动路径，结果可解释"],
        ["排程", "雨天/延期预演、方案对比、风险巡检", "已完成", "只动受影响镜头"],
        ["资源", "可用/禁排时段、每日上限", "已完成", "资源编辑窗口；数据库 blackouts 迁移"],
        ["硬约束", "周几、日期、最晚收工、每日上限、连续天数", "已完成", "CSP/手动路径共用"],
        ["智能体", "35 工具、历史、停止/重试/复制", "已完成", "运行中禁止切项目"],
        ["智能体", "临时约束预览/确认/撤销", "已完成", "先预览再写入，可撤销"],
        ["智能体", "项目记忆、权限询问、外部访问", "已完成", "项目隔离；审计日志"],
        ["项目库", "存档/切换/复制/重命名/删除/新建", "已完成", "导入/新建前自动备份"],
        ["工作台", "任务/提醒/材料清单/冲突", "已完成", "提醒时间可配置"],
        ["编导日程", "拍摄+个人同屏、冲突标红", "已完成", "检索、增删改"],
        ["数据", "SQLite 9 张表、JSON 镜像", "已完成", "项目切换同步恢复"],
        ["导出", "通告表/提示词/参考图/参考图画廊", "已完成", "画廊只读，暂无单张历史"],
        ["安装", "Windows 安装程序", "已完成", "Inno Setup，无管理员权限"],
        ["视觉检查", "参考图检查", "部分完成", "需配置视觉模型"],
        ["硬约束", "连续休息、场次级禁排", "未完成", "列入下一步"],
    ], widths=[2.6, 5.5, 1.8, 6.8])

    heading(doc, "十、复盘")
    para(doc, "能力变化：从最初的“脚本 + 排程”学习，走到一个完整的产品闭环：本地数据库、项目库、原生 GUI、AI 编程助手协作、智能体工具循环、权限与审计、可安装交付和迭代记录。")
    para(doc, "仍存在的问题：连续拍摄上限没有自动跨日优化；连续休息和场次级禁排未实现；停止不能强制中断已发出的单次 HTTP；视觉检查依赖单独模型；参考图缺单张管理。")
    para(doc, "下一步：把硬约束变成更完整的结构化规则库；将连续休息与跨日优化纳入 CSP；给参考图增加历史和单张管理；补充更多脱敏的真实用户试用反馈；把安装包和源码发布地址补进最终文档。")

    path = OUT / "ShotCall-作品说明.docx"
    doc.save(path)
    return path


def build_ai_statement() -> Path:
    doc = Document()
    style_doc(doc)
    heading(doc, "ShotCall AI 使用说明")
    para(doc, "对应课程提交物 4：哪些部分由 AI 生成、用了哪些提示词策略、本人做了哪些判断与修改。", color=RGBColor(0x64, 0x70, 0x82))
    sections = [
        ("一、使用的 AI 与开发工具", [
            "AI 编程助手：DeepSeek Harness。",
            "模型 API：DeepSeek Chat（OpenAI 兼容接口）；参考图接口支持 OpenAI 兼容/方舟/万相。",
            "开发语言与库：Python、Tkinter、SQLite、Pillow、openpyxl、python-docx、pypdf。",
            "打包/发布：PyInstaller、Inno Setup、Git/GitHub。",
        ]),
        ("二、由 AI 生成或辅助生成的部分", [
            "Tkinter 界面布局、样式和弹窗。",
            "CSP 排程器、重排、风险归因和硬约束校验。",
            "SQLite 表结构、JSON 镜像、项目库存档和切换流程。",
            "35 个智能体工具、工具循环、系统提示、外部访问权限和审计。",
            "自由格式剧本抽取、参考图提示词、文档/邮件/日历生成。",
            "测试脚本、安装程序脚本、设计文档和本说明初稿。",
        ]),
        ("三、提示词与上下文策略", [
            "先定控制权：模型理解意图、选择工具、解释结果；排程必须由确定性 CSP 执行和校验。",
            "先规格后实现：每轮先给用户场景、数据、边界和验收标准，再让 AI 生成或修改代码。",
            "要求 AI 自查：改动后运行验证；出错时贴报错继续修，而不是猜。",
            "保护数据和安全：API Key、配置、项目记忆不进仓库；外部访问默认询问；删除/新建/导入前自动备份。",
            "要求解释取舍：说明为什么不让模型直接排、为什么保留手动路径、为什么切换项目要隔离状态。",
        ]),
        ("四、本人做的判断与修改", [
            "确定产品定位：短片拍摄排程 + 个人事务协同。",
            "明确要求原生桌面软件，不用浏览器壳；最终选择 Tkinter + SQLite。",
            "要求 AI 是核心、手动路径保留；采用模型调度工具 + CSP 求解 + 人工确认。",
            "要求项目记忆、历史、待确认约束、撤销记录和输出目录按项目隔离。",
            "提出并验收硬约束：周几、禁拍日期、最晚收工、每日上限、连续天数、资源禁排。",
            "拒绝任意 shell/桌面自动点击；外部访问走权限询问。",
            "验收真实使用细节：资源误触、提醒时间、后台导入、导入前备份、设置分页、参考图画廊、项目库、安装程序。",
            "最终由本人运行、录制演示视频并出声讲解。",
        ]),
        ("五、本人核验方式", [
            "关闭再打开程序，确认数据仍存在。",
            "切换项目确认记忆、历史、输出没有串。",
            "验证临时约束的预览、确认和撤销。",
            "设置资源禁排和项目记忆硬约束后，验证排程不再排入。",
            "安装后启动，确认安装包没有打包本机 API Key。",
            "检查未排原因和资源约束，不只阅读 AI 的回答。",
        ]),
    ]
    for title, items in sections:
        heading(doc, title, 2)
        for item in items:
            bullet(doc, item)
    path = OUT / "ShotCall-AI使用说明.docx"
    doc.save(path)
    return path


if __name__ == "__main__":
    print(build_report())
    print(build_ai_statement())
