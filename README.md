# ShotCall · 拍摄排程工作台

把剧本、分镜头脚本、场地 / 演员 / 道具 / 器材档期扔进去，输出**可执行的拍摄顺序**和
**每日通告表**：哪天先拍第几场第几镜、什么景别、什么手法、要哪些人、哪些道具器材、
几点开工几点收工，雨天怎么办。

> 面向剧组里"一个人管所有档期"的制片/导演：不用在 Excel 里手工挪格子，
> 也不用担心"演员只有这天有空"这类约束被漏掉。

## 30 秒上手

双击 **`ShotCall.exe`**（或 `run.cmd`）→ 直接开一个**原生窗口**，不经过浏览器、不依赖 Python。

左边是场地/演员/道具/器材的档期，中间按天列出通告，上面是导入、重排、智能体、导出。

![桌面版](docs/预览-桌面.png)

想用命令行也行：

```powershell
python -m shotcall web                  # 网页版（等同双击 run.cmd）
python -m shotcall demo                 # 5 个演示用例（课堂用）
python -m shotcall plan                 # 排整部片
python -m shotcall plan --export        # 排程并导出 Excel + HTML 通告表
python -m shotcall rain 2026-11-28      # 28 号下雨，外景改期
python -m shotcall delay 2026-11-26 120 # 26 号推迟 2 小时开机
python -m shotcall chat                 # 对话式使用
```

不联网也能演示：默认只读本地天气缓存（`data/weather_cache.json`）；加 `--online` 才拉真实预报。

## 导入分镜表（不用改 JSON）

右上角「导入」→ 选「分镜表」→ 把 Excel / Word 拖进去 → 先给你看**识别到哪些列、几场几镜** →
确认后才写盘（原文件自动备份为 `.bak`）。

表头认这些列（有哪列认哪列，缺的留空）：

```
场次 | 镜号 | 景别 | 拍摄手法 | 画面内容 | 时长 | 场地 | 演员 | 道具 | 器材 | 光线
```

- 支持 `.xlsx` / `.docx` / `.txt` / `.csv`
- 「第1场」「1」「1-1」这类写法都能归一化
- 「演员」写 `周（女主）、林（男主）` 会拆成多个资源；名字对不上现有资源的会**新建**，不丢镜头
- 点「下载模板」拿一份标准表；档期表切换顶部的「档期表」页签

![导入](docs/预览-导入.png)

## 智能体模式（方案 C）

界面右上角「智能体」打开抽屉，直接说人话：

- 「28 号下雨了怎么办」→ 它自己查项目、排一遍、发现外景、挪到备选日、导出
- 「26 号推迟两小时开拍」→ 顺延受影响镜头，其余不动
- 「把整部片排一下」→ 排完发现 2-4 排不进，改道具档期、重排、验证、导出

**两种模式**（抽屉右上 ⚙ 设置）：

| 模式 | 需要什么 | 决策来自 |
|---|---|---|
| 演示 | 无 | 固定策略（脚本），用来验证整条工具链 |
| 模型 | API key | 真模型（OpenAI 兼容接口，默认 DeepSeek） |

演示模式走的**是同一条循环**（同一个 run()、同样 6 个工具、同样 8 轮上限），
只是"决定调哪个工具"这一步由脚本给出——所以没有 key 也能验证链路和界面。
填上 key 切到模型模式，决策就交给模型，代码一行不用改。

key 存在 `config.json`（exe 旁边 / 源码根目录），只在本机，不上传。
任何 OpenAI 兼容接口都能接：DeepSeek、通义、Kimi、本地 vLLM。

![智能体](docs/预览-智能体.png)

## 打包成 exe（给没装 Python 的电脑）

已经打好一个：**`ShotCall-EXE.zip`（约 43 MB，单文件）**。解压 → 双击 `ShotCall.exe`，
弹出的是**原生窗口**，不需要浏览器、不需要 Python、不需要 DSH。
首次运行会在 exe 旁边生成 `data\`（项目数据）和 `out\`（导出）。

自己重新打包（改完代码后）：

```powershell
powershell -ExecutionPolicy Bypass -File build\build-exe.ps1
# 产物：dist\ShotCall.exe
```

采用 onefile + `--runtime-tmpdir .`：解包发生在 exe 旁边，不依赖系统 TEMP，
拷贝到别的机器也能跑。exe 没有数字签名，Windows 首次可能提示"已保护你的电脑"。

## 它到底做了什么

| 环节 | 实现 |
|---|---|
| 听懂人话 | 规则解析：动作/镜号/场次/日期/模糊词，给出置信度和依据；拿不准就反问 |
| 排顺序 | 把"第 1 场第 1 镜"这类结构化约束建成 CSP，回溯搜索定日期，再按场地/机位组排当天顺序 |
| 判冲突 | 两两检查资源档期是否有交集，直接指出"婚戒 28 号才到、出租屋 27 号后不可用" |
| 重排 | 雨天/延期只动受影响镜头，逐条给 diff，可撤销 |
| 出通告 | Excel（总览 / 通告表 / 材料清单）+ HTML（投屏）+ CSV |
| 天气 | Open-Meteo 免密接口，断网自动回落缓存，外景日给雨备提醒 |

## 目录

```
shotcall/
├─ run.cmd                  双击启动网页版（带参数则走命令行）
├─ data/                    项目数据（模拟日历/道具/档期的数据源）
│  ├─ project.json          场、镜头、景别、手法、时长
│  ├─ resources.json        场地/演员/道具/器材的可用档期
│  ├─ preferences.json      作息、缓冲、每日上限、休息日
│  └─ weather_cache.json    离线天气
├─ shotcall/                代码
│  ├─ models.py             数据模型
│  ├─ store.py              JSON 数据读写
│  ├─ scheduler.py          CSP 排程 + 局部搜索 + 冲突诊断
│  ├─ nlp.py                自然语言 → 结构化指令
│  ├─ reflow.py             延期/雨天/加镜的滚动重排 + diff
│  ├─ call_sheet.py         Excel / HTML 导出
│  ├─ weather.py            天气
│  ├─ desktop.py           桌面窗口（Tkinter，默认入口）
│  ├─ importer.py          Excel/Word 分镜表解析
│  ├─ agent_loop.py        智能体循环（工具调用 + 反思）
│  ├─ webapp.py            网页版服务（可选，备用）
│  ├─ demo.py               5 个演示用例
│  └─ cli.py                命令行
├─ web/                     网页版前端（index.html / style.css / app.js）
├─ docs/                    设计文档 + 课堂演示稿 + 界面截图
├─ out/                     导出的通告表
└─ agent/                   可选：DSH 智能体包（在聊天里用同一套引擎）
```

## 换成自己的项目

改 `data/` 三个 JSON 就行：`project.json` 写你的场和镜，`resources.json` 写谁哪天有空，
`preferences.json` 写你的作息和每天最多几镜。字段含义见 `docs/设计文档.md`。

## 环境

- Python 3.10+（只用标准库 + openpyxl 导出 Excel）
- 没有 openpyxl 时 `--export` 会退化成 CSV；`run.cmd` 会优先找 PATH 上的 python，
  找不到就用 DSH 自带的运行时。
