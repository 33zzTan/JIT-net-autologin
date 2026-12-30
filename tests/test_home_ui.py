"""托盘主界面 / 左键右键分流测试。

用法: python tests/test_home_ui.py
窗口测试会真的开一个 tkinter 窗口线程，但不碰网络；结束时关掉它。
"""
from __future__ import annotations

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from jitauth import home_ui  # noqa: E402
from jitauth import tray  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'OK  ' if cond else 'FAIL'} {name}" + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        failures.append(f"{name}: {detail}")
        raise AssertionError(f"{name}: {detail}")


def wait_until(predicate, timeout: float = 4.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


SNAP_ONLINE = {
    "state": "ONLINE", "status_text": "在线", "paused": False,
    "uptime_seconds": 3600, "checks_total": 12, "relogin_success_total": 2,
    "last_check": "2026-12-25 18:30:00", "last_relogin": "2026-12-25 18:29:00",
    "last_error": "", "probe": "在线（mock）", "portal": "online: 已登录",
}
SNAP_PAUSED = {
    "state": "PAUSED", "status_text": "已暂停（剩 29 分钟）", "paused": True,
    "paused_reason": "手动暂停 30 分钟", "paused_until": "2026-12-25 19:00:00",
    "uptime_seconds": 120, "checks_total": 3, "relogin_success_total": 0,
}


class QuietLog:
    def debug(self, *a, **k):
        pass

    info = warning = error = exception = debug


class FakeEngine:
    def __init__(self) -> None:
        self.data = dict(SNAP_ONLINE)
        self.requests: list[tuple[str, dict]] = []

    def snapshot(self) -> dict:
        return dict(self.data)

    def request(self, command: str, **kwargs) -> None:
        self.requests.append((command, kwargs))


class FakeStartupManager:
    def __init__(self, enabled: bool = True, delay: float = 0.0) -> None:
        self.enabled = enabled
        self.calls: list[str] = []
        self.delay = delay

    def state(self) -> dict:
        return {"enabled": self.enabled, "shortcut_exists": self.enabled}

    def enable(self) -> tuple[bool, str]:
        if self.delay:
            time.sleep(self.delay)
        self.calls.append("enable")
        self.enabled = True
        return True, "fake enabled"

    def disable(self) -> tuple[bool, str]:
        if self.delay:
            time.sleep(self.delay)
        self.calls.append("disable")
        self.enabled = False
        return True, "fake disabled"


def test_status_helpers() -> None:
    print("\n== 状态文字（主界面卡片） ==")
    badge, color = home_ui.status_badge(SNAP_ONLINE)
    check("在线徽章", badge == "● 在线" and color == "#157347", badge)
    lines = home_ui.status_detail_lines(SNAP_ONLINE)
    joined = "\n".join(lines)
    check("详情有运行时长/巡检/重登", "已运行 60 分钟" in joined and "巡检 12 次" in joined
          and "重登成功 2 次" in joined, joined)
    badge2, _ = home_ui.status_badge(SNAP_PAUSED)
    check("暂停用服务器给出的状态文案", badge2 == "● 已暂停（剩 29 分钟）", badge2)
    check("暂停详情含原因", "暂停原因：手动暂停 30 分钟" in "\n".join(home_ui.status_detail_lines(SNAP_PAUSED)))
    check("空快照不会吹成在线", "暂时读不到状态" in home_ui.status_badge({})[0])
    err_snap = dict(SNAP_ONLINE, state="DEGRADED", status_text="异常（等待重试）",
                    last_error="重登接口返回成功，但外网探针仍不通")
    joined2 = "\n".join(home_ui.status_detail_lines(err_snap))
    check("异常详情展示最近错误", "最近错误：重登接口返回成功" in joined2, joined2)


def test_context_menu_is_short_and_main_window_has_rest() -> None:
    print("\n== 右键菜单只留少量常用项 ==")
    entries = tray.menu_entries(SNAP_ONLINE)
    labels = [label for cmd, label in entries if cmd is not None]
    check("右键共 5 个操作项", len(labels) == 5, str(labels))
    check("包含打开主界面/医生/检测/暂停/退出", labels == [
        "打开主界面", "我上不了网…（诊断）", "立即检测 / 重连",
        "暂停保活 30 分钟", "退出保活"], str(labels))
    check("不再把日志/配置/目录塞进右键",
          not any("日志" in x or "配置" in x or "目录" in x for x in labels), str(labels))
    by_cmd = {cmd: label for cmd, label in entries if cmd is not None}
    check("ID_HOME 存在", tray.ID_HOME in by_cmd)
    paused_labels = [label for cmd, label in tray.menu_entries(SNAP_PAUSED) if cmd is not None]
    check("暂停时右键项变成恢复保活", "恢复保活" in paused_labels, str(paused_labels))


def test_tray_left_opens_home_and_right_opens_menu() -> None:
    print("\n== 托盘事件分流：左键→主界面，右键→菜单 ==")
    app = object.__new__(tray.TrayApp)
    app._last_menu_closed = 0.0
    calls: list[str] = []
    app._open_home = lambda: calls.append("home")
    app._show_menu = lambda: calls.append("menu")

    for event in (tray.WM_LBUTTONUP, tray.WM_LBUTTONDBLCLK,
                  tray.NIN_SELECT, tray.NIN_KEYSELECT):
        calls.clear()
        app._handle_tray_event(event)
        check(f"左键事件 {event:#x} 打开主界面", calls == ["home"], str(calls))

    calls.clear()
    app._handle_tray_event(tray.WM_RBUTTONUP)
    check("右键事件打开菜单", calls == ["menu"], str(calls))
    calls.clear()
    app._handle_tray_event(tray.WM_CONTEXTMENU)
    check("右键不打开主界面", calls == ["menu"], str(calls))


def test_home_window_show_and_actions() -> None:
    print("\n== 主界面：显示、状态刷新、按钮转发、隐藏、退出 ==")
    import tkinter as tk

    engine = FakeEngine()
    startup = FakeStartupManager(enabled=True, delay=0.15)
    calls: list[object] = []
    root = tk.Tk()
    hw = home_ui.HomeWindow(
        root, engine, QuietLog(),
        log_path=r"C:\data\keepalive.log",
        config_path=r"C:\data\config.json",
        app_dir=r"C:\data",
        open_doctor=lambda: calls.append("doctor"),
        open_setup=lambda: calls.append("setup"),
        open_path=lambda path: calls.append(("open", path)),
        on_quit=lambda: calls.append("quit"),
        startup_manager=startup,
    )
    try:
        hw.show()
        root.update()
        check("窗口能显示", hw.visible and hw._root is root)
        check("窗口宽度足够容纳主按钮行", root.winfo_width() >= 680, str(root.winfo_width()))
        outside = [
            key for key, widget in hw._buttons.items()
            if not widget.winfo_ismapped()
            or widget.winfo_rootx() + widget.winfo_width() > root.winfo_rootx() + root.winfo_width() + 1
            or widget.winfo_rooty() + widget.winfo_height() > root.winfo_rooty() + root.winfo_height() + 1
        ]
        check("所有按钮都完整落在窗口里", not outside, str(outside))
        check("首次刷新显示在线", hw._last_badge == "● 在线", hw._last_badge)
        check("详情已填入巡检次数", "巡检 12 次" in hw._last_detail, hw._last_detail)
        check("开机自启勾选反映系统状态", bool(hw._startup_var.get()) is True)

        def wait_startup_done(timeout: float = 4.0) -> None:
            deadline = time.time() + timeout
            while time.time() < deadline and (hw._startup_busy or hw._startup_result is not None):
                root.update()
                time.sleep(0.02)
            root.update()

        t0 = time.perf_counter()
        hw._auto_checks["startup"].invoke()
        click_seconds = time.perf_counter() - t0
        check("点击开关立刻返回，不等待后台系统调用", click_seconds < 0.1,
              f"{click_seconds:.3f}s")
        check("点击后勾选框立即切换", bool(hw._startup_var.get()) is False)
        wait_startup_done()
        check("取消开机自启会调用 disable",
              startup.calls == ["disable"] and not startup.enabled, str(startup.calls))
        check("取消后勾选框为关", bool(hw._startup_var.get()) is False)
        hw._auto_checks["startup"].invoke()
        wait_startup_done()
        check("再勾选会调用 enable 并重新置为开",
              startup.calls == ["disable", "enable"] and bool(hw._startup_var.get()) is True,
              str(startup.calls))

        hw._buttons["check"].invoke()
        check("立即检测 → engine.request('check')", ("check", {}) in engine.requests,
              str(engine.requests))

        hw._buttons["pause"].invoke()
        check("暂停 → engine.request('pause', minutes=30)",
              ("pause", {"minutes": 30}) in engine.requests, str(engine.requests))

        engine.data = dict(SNAP_PAUSED)
        deadline = time.time() + 2
        while time.time() < deadline and not hw._last_badge.startswith("● 已暂停"):
            root.update()
            time.sleep(0.03)
        check("自动刷新成暂停", hw._last_badge.startswith("● 已暂停"), hw._last_badge)
        check("按钮文字变成恢复保活", hw._last_pause_text == "恢复保活", hw._last_pause_text)

        hw._buttons["pause"].invoke()
        check("恢复 → engine.request('resume')", ("resume", {}) in engine.requests,
              str(engine.requests))

        hw._buttons["doctor"].invoke()
        hw._buttons["setup"].invoke()
        hw._buttons["log"].invoke()
        hw._buttons["config"].invoke()
        hw._buttons["folder"].invoke()
        check("医生入口可点", "doctor" in calls, str(calls))
        check("设置入口可点", "setup" in calls, str(calls))
        check("日志/配置/程序目录入口可点",
              ("open", r"C:\data\keepalive.log") in calls
              and ("open", r"C:\data\config.json") in calls
              and ("open", r"C:\data") in calls, str(calls))

        hw._buttons["hide"].invoke()
        check("隐藏到托盘", not hw.visible, str(hw.visible))
        hw.show()
        check("再左键能重新显示", hw.visible, str(hw.visible))

        class NoBox:
            @staticmethod
            def askyesno(*_a, **_k):
                return False

        hw._messagebox = NoBox
        hw._on_quit()
        check("退出确认点「否」不会退出", "quit" not in calls and hw._root is root, str(calls))

        class YesBox:
            @staticmethod
            def askyesno(*_a, **_k):
                return True

        hw._messagebox = YesBox
        hw._on_quit()
        check("退出保活确认后调用 on_quit", "quit" in calls, str(calls))
        check("退出后窗口销毁", hw._root is None)
    finally:
        if hw._root is not None:
            hw.destroy()


TESTS = [
    test_status_helpers,
    test_context_menu_is_short_and_main_window_has_rest,
    test_tray_left_opens_home_and_right_opens_menu,
    test_home_window_show_and_actions,
]


def main() -> int:
    print("托盘主界面 / 左键右键分流测试")
    for fn in TESTS:
        try:
            fn()
        except AssertionError as exc:
            print(f"  (此组提前结束) {exc}")
    print("\n" + ("全部通过" if not failures else f"失败 {len(failures)} 项"))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
