# 工作区约定（给 DSH 智能体）

这个工作区是 **ShotCall 拍摄排程工作台**。用户是摄影/短片方向，管剧本、分镜、场地、
演员、道具、器材的档期。

## 你要做的

1. 用户丢来剧本、分镜表、档期表时，先把它们整理成 `data/` 下的三个 JSON：
   `project.json`（场/镜）、`resources.json`（资源档期）、`preferences.json`（作息与上限）。
   字段可以参考现有样例，缺字段就用默认值。
2. **不要自己心算排期**。排程一律交给引擎：

   ```powershell
   python -m shotcall plan                 # 排程，输出文字版
   python -m shotcall plan --export        # 排程 + 导出 Excel/HTML 到 out/
   python -m shotcall rain 2026-11-28      # 雨天改期
   python -m shotcall delay 2026-11-26 120 # 推迟 120 分钟
   ```

   没有 `python` 时用 run.cmd，或读 `load_workspace_dependencies` 给出的 python 路径。
3. 引擎返回的 `[未排]` 镜头要原样告诉用户，并说明卡在哪个资源上；需要改档期时
   给出"改哪个资源、改成什么"的具体建议，不要自己放宽约束。
4. 任何重排（rain / delay / 改 JSON 后重排）都要**先给 diff**（哪镜从哪天移到哪天），
   等用户确认再导出。

## 约束

- 已拍完的镜头不要动。
- 不要为了"排得下"而偷偷改 `preferences.json` 的上限；要改先问。
- 导出文件放 `out/`，命名用 `拍摄通告.xlsx` / `拍摄通告.html`。
