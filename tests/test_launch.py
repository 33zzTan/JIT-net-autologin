"""首次双击入口测试：run.bat → 设置 → 直接托盘保活。

用法: python tests/test_launch.py
全部离线；设置向导和保活引擎都用替身，不弹真实窗口、不碰网络。
"""
from __future__ import annotations

import copy
import os
import sys
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from jitauth import __main__ as main_mod  # noqa: E402
from jitauth import config as config_mod  # noqa: E402
from jitauth import keepalive as keepalive_mod  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'OK  ' if cond else 'FAIL'} {name}" + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        failures.append(f"{name}: {detail}")
        raise AssertionError(f"{name}: {detail}")


class QuietLogger:
    def debug(self, *a, **k):
        pass

    info = warning = error = exception = debug


def _cfg():
    cfg = copy.deepcopy(config_mod.DEFAULTS)
    cfg["_path"] = None
    return cfg


def test_first_run_sets_up_then_starts_watch() -> None:
    print("\n== 首次双击：先弹设置窗口，保存后直接进入保活 ==")
    events: list[str] = []
    cfg = _cfg()

    def fake_setup(cfg_path=None, *, force_console=False):
        events.append("setup")
        return 0

    def fake_watch(cfg_arg, logger, *, config_path=None, use_tray=True, show_home=False):
        events.append("watch")
        check("保活拿到了托盘开关", use_tray is True, str(use_tray))
        check("run.bat 默认要求启动后打开主界面", show_home is True, str(show_home))
        return 0

    with patch.object(main_mod.config_mod, "load", side_effect=[cfg, cfg]), \
         patch.object(main_mod.config_mod, "setup_reason", side_effect=["还没有填写学号/账号", ""]), \
         patch.object(main_mod.setup_ui, "run_setup", side_effect=fake_setup), \
         patch.object(main_mod, "get_logger", return_value=QuietLogger()), \
         patch.object(main_mod.keepalive, "run_watch", side_effect=fake_watch):
        rc = main_mod.main(["--watch", "--show"])
    check("返回 0", rc == 0, str(rc))
    check("顺序是 设置窗口 → 保活", events == ["setup", "watch"], str(events))


def test_setup_cancel_does_not_start_watch() -> None:
    print("\n== 设置窗口被取消：不启动保活 ==")
    events: list[str] = []
    cfg = _cfg()

    with patch.object(main_mod.config_mod, "load", return_value=cfg), \
         patch.object(main_mod.config_mod, "setup_reason", side_effect=["还没有填写学号/账号"]), \
         patch.object(main_mod.setup_ui, "run_setup", side_effect=lambda *a, **k: events.append("setup") or 1), \
         patch.object(main_mod, "get_logger", return_value=QuietLogger()), \
         patch.object(main_mod.keepalive, "run_watch", side_effect=lambda *a, **k: events.append("watch") or 0):
        rc = main_mod.main(["--watch"])
    check("返回 1", rc == 1, str(rc))
    check("只弹了设置，没有启动保活", events == ["setup"], str(events))


def test_already_configured_goes_straight_to_watch() -> None:
    print("\n== 已经配置过：双击直接进托盘保活，不再弹设置 ==")
    events: list[str] = []
    seen: dict = {}
    cfg = _cfg()

    def fake_watch(*a, **k):
        events.append("watch")
        seen["show_home"] = k.get("show_home")
        return 0

    with patch.object(main_mod.config_mod, "load", return_value=cfg), \
         patch.object(main_mod.config_mod, "setup_reason", return_value=""), \
         patch.object(main_mod.setup_ui, "run_setup", side_effect=lambda *a, **k: events.append("setup") or 0), \
         patch.object(main_mod, "get_logger", return_value=QuietLogger()), \
         patch.object(main_mod.keepalive, "run_watch", side_effect=fake_watch):
        rc = main_mod.main(["--watch"])
    check("返回 0", rc == 0, str(rc))
    check("没弹设置，直接启动保活", events == ["watch"], str(events))
    check("计划任务式 '--watch' 不会擅自打开窗口", seen.get("show_home") is False,
          str(seen))


def test_run_bat_default_branch_is_tray_watch() -> None:
    print("\n== run.bat 无参数分支：pythonw --watch --show ==")
    path = os.path.join(ROOT, "run.bat")
    text = open(path, "rb").read().decode("gbk", errors="replace")
    check("无参数走 :launch 分支", 'if "%~1"=="" goto :launch' in text, text[:120])
    check("用 pythonw 启动 --watch --show", "pythonw" in text and "jitauth --watch --show" in text)


def test_existing_instance_gets_show_signal() -> None:
    print("\n== 已有保活在跑：新进程通知它把主界面拿到前面 ==")
    called: list[int] = []

    class BusyLock:
        def acquire(self):
            return False

        def release(self):
            pass

    with patch.object(keepalive_mod, "SingleInstance", return_value=BusyLock()), \
         patch("jitauth.tray.show_existing_home",
               side_effect=lambda *a, **k: called.append(1) or True):
        rc = keepalive_mod.run_watch(_cfg(), QuietLogger(), use_tray=True, show_home=True)
    check("新进程正常退出", rc == 0, str(rc))
    check("确实通知了已有实例显示主界面", called == [1], str(called))


def main() -> int:
    print("首次双击入口测试")
    for fn in (
        test_first_run_sets_up_then_starts_watch,
        test_setup_cancel_does_not_start_watch,
        test_already_configured_goes_straight_to_watch,
        test_run_bat_default_branch_is_tray_watch,
        test_existing_instance_gets_show_signal,
    ):
        try:
            fn()
        except AssertionError as exc:
            print(f"  (此组提前结束) {exc}")
    print("\n" + ("全部通过" if not failures else f"失败 {len(failures)} 项"))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
