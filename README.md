# ShotCall · 拍摄排程工作台

源码仓库：https://github.com/Dongshuiz/shuzhi-zuoye  
演示视频：https://github.com/Dongshuiz/shuzhi-zuoye/blob/main/media/ShotCall-demo-final.mp4

面向独立短片剧组的 Windows 原生桌面应用：把分镜、场地/演员/道具/器材档期、个人事务和临时变化放进同一个本地工作台，用 CSP 校验拍摄计划，用智能体听懂自然语言并调用工具。

## 当前版本

- 版本：3.0
- 主交付：`ShotCall-Setup.exe`（Inno Setup 安装程序）
- 运行环境：Windows 10/11 x64
- 技术栈：Python、Tkinter、SQLite、PyInstaller、Inno Setup
- 数据：`data/shotcall.db` 9 张表 + JSON 项目库镜像

## 主要功能

- **拍摄排程**：按天通告表、手动 CSP、手动重排、雨天/延期预演、方案对比、风险巡检。
- **资源档期**：可用窗口、禁排时段、每日工作上限、转场/装卸时间；资源按场地/演员/道具/器材分类。
- **智能体**：默认 DeepSeek / OpenAI 兼容模型，35 个工具；自然语言改档期、临时约束预览-确认-撤销、项目长期记忆、通知/邮件/日历/文档生成、外部访问权限与审计。
- **AI 导入**：Excel/Word/PDF/TXT/Markdown/Fountain/FDX 分镜；自由文本经模型抽取，资源档期也写入项目。
- **工作台**：个人任务、截止日、提醒时间、材料清单、冲突检查和个性化记忆。
- **编导日程**：拍摄通告与个人事项同屏，冲突标记、搜索。
- **项目库**：存档、切换、复制、重命名、删除、新建空项目、导入前自动备份；项目记忆/智能体历史/待确认约束/撤销记录/`out` 输出随项目隔离。
- **硬约束**：周几不拍夜戏/全天不拍、禁拍日期、最晚收工、每日最多拍摄时长、最多连续拍摄天数；资源禁排时段和每日工作上限。
- **导出**：通告 Excel/HTML、分镜提示词 CSV/HTML、参考图、参考图画廊、ICS 日历、邮件草稿。

## 人工智能课程大作业

本仓库同时用于人工智能课程大作业，选题为“个人事务协同智能体（独立短片创作者场景）”。

- 设计与实现报告：提交目录中的 `数字经济2503_1025007535_张镓文.docx/pdf`；本仓库保留系统架构图、提示词与测试记录。
- 报告配套文件：`docs/人工智能-系统架构图.png`、`docs/人工智能-关键提示词与工作流.md`、`docs/人工智能-测试记录.txt`
- 可复现测试脚本：`build/ai_course_tests.py`
- 演示视频：https://github.com/Dongshuiz/shuzhi-zuoye/blob/main/media/ShotCall-demo-final.mp4

## 安装与运行

1. 双击 `ShotCall-Setup.exe`，默认安装到当前用户目录（无需管理员权限）。
2. 从开始菜单或桌面启动 `ShotCall`。
3. 首次使用在“设置”填写模型 API Key；不填可浏览示例项目，但智能体不可用。
4. 样例项目《归途》：3 场 11 镜、12 个资源。

## 开发

```powershell
python -m shotcall desktop       # 桌面应用
python -m shotcall demo          # 演示用例
python -m shotcall plan          # 命令行排程
python -m shotcall plan --export # 导出通告
```

安装程序源码见 `installer/ShotCall.iss`，使用 Inno Setup 6 编译。打包脚本会生成 `dist/ShotCall.exe`，默认不包含 `config.json` 和 API Key。

## 目录

```
shotcall/            Python 源码（桌面、智能体、排程、数据库、导入导出）
data/                样例项目数据与 SQLite
docs/                设计文档、迭代记录、AI 使用说明、演示视频脚本、截图
installer/           Inno Setup 脚本
build/               打包入口与报告生成脚本
```

## 文档

- `docs/设计文档.md`
- `docs/迭代记录.md`
- `docs/AI使用说明.md`
- `docs/演示视频脚本.md`

## 已知限制

- 连续拍摄上限是排程后硬校验：超限日期转未排，不做自动跨日优化。
- 连续休息、场次级/机位组级禁排尚未实现。
- 停止在模型请求或工具调用边界生效；已发出的 HTTP 请求需等待返回或超时。
- 视觉检查需要单独配置支持图像输入的视觉模型。
- 参考图画廊支持查看/打开原图；单张删除、重新生成和历史版本尚未加入。
