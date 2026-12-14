"""PyInstaller 入口：把 ShotCall 打成一个双击即用的 exe。

由 build/build-exe.ps1 调用。
"""

import sys

from shotcall.webapp import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
