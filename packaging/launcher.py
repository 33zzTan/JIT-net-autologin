"""PyInstaller 入口脚本。

没带参数（双击 exe）默认等同于双击 run.bat：进入托盘保活并打开主界面；
带参数则原样交给 jitauth.__main__。打包成窗口程序后 stdout/stderr 是 None，
先接到空设备，避免 argparse / logging 因写 None 崩溃。
"""
from __future__ import annotations

import os
import sys


def _ensure_standard_streams() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


_ensure_standard_streams()

from jitauth.__main__ import default_launch_args, main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main(default_launch_args(sys.argv[1:])))
