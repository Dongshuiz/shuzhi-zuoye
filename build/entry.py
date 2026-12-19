"""PyInstaller 入口：启动 ShotCall 桌面窗口（原生 Tk 界面，不经过浏览器）。"""

import sys
import traceback
from pathlib import Path


def _report(exc: BaseException) -> None:
    try:
        base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path.cwd()
        with (base / "ShotCall-error.log").open("a", encoding="utf-8") as fh:
            fh.write(traceback.format_exc() + "\n")
    except Exception:
        pass
    try:
        import tkinter.messagebox as mb

        mb.showerror("ShotCall 启动失败", f"{exc}\n\n详情已写入 ShotCall-error.log")
    except Exception:
        pass


if __name__ == "__main__":
    try:
        from shotcall.desktop import main

        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except BaseException as exc:  # 窗口模式下没有控制台，必须自己报
        _report(exc)
        raise SystemExit(1)
