"""托盘左键打开的主界面。

它和托盘共用同一个主线程：托盘在自定义消息循环里泵 Win32 消息，同时调用
``root.update()`` 处理 tkinter 事件。这样不用把 Tk 放进别的线程（Tcl/Tk 不是
线程安全的），托盘刷新和窗口交互也不会互相阻塞。

窗口只负责展示状态和把用户操作转给 ``KeepAliveEngine.request()``；真正的保活仍在
原来的后台线程里。关闭窗口只是藏到托盘，不会停止保活。
"""
from __future__ import annotations

import threading
from typing import Any, Callable

TITLE = "校园网保活 · 主界面"

_BADGES = {
    "ONLINE": ("在线", "#157347"),
    "SUSPECT": ("疑似断线（确认中）", "#b45309"),
    "RECOVERING": ("正在重连…", "#1d4ed8"),
    "DEGRADED": ("异常（等待重试）", "#b42318"),
    "PAUSED": ("已暂停", "#4b5563"),
}


def _short(value: Any, limit: int = 140) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def status_badge(snapshot: dict | None) -> tuple[str, str]:
    """返回（状态文字，颜色）。"""
    snap = snapshot or {}
    if not snap:
        return "● 暂时读不到状态", "#6b7280"
    state = str(snap.get("state") or "ONLINE")
    if snap.get("paused"):
        state = "PAUSED"
    fallback, color = _BADGES.get(state, (state, "#374151"))
    label = str(snap.get("status_text") or fallback)
    return "● " + label, color


def status_detail_lines(snapshot: dict | None) -> list[str]:
    """主界面状态卡片里的几行人话信息。"""
    snap = snapshot or {}
    if not snap:
        return ["还没有获取到保活状态。"]
    out: list[str] = []
    try:
        minutes = int(float(snap.get("uptime_seconds") or 0) / 60)
    except (TypeError, ValueError):
        minutes = 0
    out.append(
        f"已运行 {minutes} 分钟　·　巡检 {snap.get('checks_total', 0)} 次　·　"
        f"重登成功 {snap.get('relogin_success_total', 0)} 次"
    )
    recent: list[str] = []
    if snap.get("last_check"):
        recent.append(f"最近检测：{snap['last_check']}")
    if snap.get("last_relogin"):
        recent.append(f"最近重登：{snap['last_relogin']}")
    if recent:
        out.append("　·　".join(recent))
    if snap.get("paused"):
        line = "暂停原因：" + (str(snap.get("paused_reason") or "手动暂停"))
        if snap.get("paused_until"):
            line += f"（到 {snap['paused_until']}）"
        out.append(line)
    if snap.get("flap_hold_until"):
        out.append(f"防互踢退避到：{snap['flap_hold_until']}")
    if snap.get("next_attempt"):
        out.append(f"下次尝试：{snap['next_attempt']}")
    if snap.get("last_error"):
        out.append("最近错误：" + _short(snap["last_error"], 150))
    if snap.get("probe"):
        out.append("外网探针：" + _short(snap["probe"], 120))
    if snap.get("portal"):
        out.append("认证门户：" + _short(snap["portal"], 120))
    return out


class HomeWindow:
    """主界面。必须在创建托盘窗口的同一个主线程里实例化。"""

    def __init__(
        self,
        root,
        engine,
        logger,
        *,
        log_path: str,
        config_path: str,
        app_dir: str,
        open_doctor: Callable[[], None],
        open_setup: Callable[[], None],
        open_path: Callable[[str], None],
        on_quit: Callable[[], None],
        startup_manager: Any | None = None,
    ) -> None:
        import tkinter as tk
        from tkinter import messagebox

        self._tk = tk
        self._root = root
        self._messagebox = messagebox
        self.engine = engine
        self.logger = logger
        self.log_path = log_path
        self.config_path = config_path
        self.app_dir = app_dir
        self.open_doctor = open_doctor
        self.open_setup = open_setup
        self.open_path = open_path
        self.on_quit = on_quit
        self._startup_manager = startup_manager

        self._visible = False
        self._buttons: dict[str, Any] = {}
        self._auto_checks: dict[str, Any] = {}
        self._status_var = None
        self._status_label = None
        self._detail_var = None
        self._hint_var = None
        self._startup_var = None
        self._last_badge = ""
        self._last_detail = ""
        self._last_pause_text = ""
        self._after_id = None
        self._startup_busy = False
        self._startup_result: tuple[bool, str, bool, bool] | None = None

        root.title(TITLE)
        root.resizable(False, False)
        # pythonw 下 sys.stderr 是 None；Tk 回调里的异常默认想往 stderr 打印。
        # 改成只写日志，避免错误被吞掉或引发二次异常。
        def report_callback_exception(exc, val, tb):
            self.logger.error("主界面回调出错：%s: %s", getattr(exc, "__name__", exc), val)

        root.report_callback_exception = report_callback_exception
        try:
            root.tk.call("tk", "scaling", 1.15)
        except Exception:  # noqa: BLE001
            pass
        root.withdraw()
        self._build(root)
        root.protocol("WM_DELETE_WINDOW", self._hide)
        self._refresh_status()
        self._schedule_tick()

    @property
    def visible(self) -> bool:
        return self._visible

    # ---------------- 定时刷新（Tk 主线程） ---------------- #
    def _schedule_tick(self) -> None:
        if self._root is None:
            return
        try:
            self._after_id = self._root.after(500, self._tick)
        except Exception:  # noqa: BLE001
            pass

    def _tick(self) -> None:
        self._after_id = None
        if self._root is None:
            return
        self._consume_startup_result()
        if self._visible:
            self._refresh_status()
        self._schedule_tick()

    # ---------------- 构建界面 ---------------- #
    def _build(self, root) -> None:
        tk = self._tk
        bg = "#eef4f8"
        card_bg = "#ffffff"
        fg = "#243447"
        muted = "#687b90"
        accent = "#2563eb"
        font_body = ("Microsoft YaHei UI", 10)
        font_small = ("Microsoft YaHei UI", 9)
        font_status = ("Microsoft YaHei UI", 20, "bold")

        outer = tk.Frame(root, bg=bg, padx=22, pady=18)
        outer.pack(fill="both", expand=True)

        tk.Label(outer, text="校园网保活", bg=bg, fg=muted,
                 font=font_small).pack(anchor="w")
        status_row = tk.Frame(outer, bg=bg)
        status_row.pack(fill="x", pady=(2, 0))
        self._status_var = tk.StringVar(value="● 正在读取状态…")
        self._status_label = tk.Label(
            status_row, textvariable=self._status_var, bg=bg, fg="#157347",
            font=font_status, anchor="w",
        )
        self._status_label.pack(side="left")

        card = tk.Frame(outer, bg=card_bg, highlightbackground="#d7e3ec",
                        highlightthickness=1, padx=14, pady=12)
        card.pack(fill="x", pady=(12, 12))
        self._detail_var = tk.StringVar(value="正在读取保活状态…")
        tk.Label(card, textvariable=self._detail_var, bg=card_bg, fg=fg,
                 font=font_body, justify="left", anchor="w", wraplength=590
                 ).pack(fill="x", anchor="w")

        # ---- 主要操作 ----
        main_actions = tk.Frame(outer, bg=bg)
        main_actions.pack(fill="x")

        def add_button(parent, key: str, text: str, command, *, primary=False):
            if primary:
                button = tk.Button(
                    parent, text=text, command=command, cursor="hand2",
                    bg=accent, fg="white", activebackground="#1d4ed8",
                    activeforeground="white", relief="flat", bd=0,
                    padx=16, pady=9, font=("Microsoft YaHei UI", 11, "bold"),
                )
            else:
                button = tk.Button(
                    parent, text=text, command=command, cursor="hand2",
                    bg="#ffffff", fg=fg, activebackground="#dbeafe",
                    activeforeground=fg, relief="flat", bd=0,
                    highlightbackground="#cfdae5", highlightthickness=1,
                    padx=12, pady=7, font=font_body,
                )
            self._buttons[key] = button
            return button

        add_button(main_actions, "doctor", "我上不了网…（诊断）", self.open_doctor, primary=True
                   ).pack(side="left")
        add_button(main_actions, "check", "立即检测 / 重连", self._on_check
                   ).pack(side="left", padx=(8, 0))
        add_button(main_actions, "pause", "暂停保活 30 分钟", self._on_pause
                   ).pack(side="left", padx=(8, 0))

        # ---- 次要操作 ----
        more = tk.Frame(outer, bg=bg)
        more.pack(fill="x", pady=(8, 0))
        add_button(more, "setup", "账号设置…", self.open_setup).pack(side="left")
        add_button(more, "log", "打开日志", lambda: self.open_path(self.log_path)
                   ).pack(side="left", padx=(6, 0))
        add_button(more, "config", "打开配置文件", lambda: self.open_path(self.config_path)
                   ).pack(side="left", padx=(6, 0))
        add_button(more, "folder", "打开程序目录", lambda: self.open_path(self.app_dir)
                   ).pack(side="left", padx=(6, 0))

        # ---- 自动设置：开机自启 ----
        auto_card = tk.Frame(outer, bg=card_bg, highlightbackground="#d7e3ec",
                             highlightthickness=1, padx=14, pady=10)
        auto_card.pack(fill="x", pady=(12, 0))
        tk.Label(auto_card, text="自动设置", bg=card_bg, fg=muted,
                 font=font_small).pack(anchor="w")
        self._startup_var = tk.BooleanVar(value=self._read_startup_enabled())
        check_style = dict(
            bg=card_bg, fg=fg, activebackground=card_bg, activeforeground=fg,
            selectcolor="#ffffff", highlightthickness=0, bd=0,
            font=font_body, anchor="w", cursor="hand2",
        )
        startup_row = tk.Frame(auto_card, bg=card_bg)
        startup_row.pack(fill="x", pady=(2, 0))
        startup_check = tk.Checkbutton(
            startup_row, text="开机自动启动（登录 Windows 后在托盘保活）",
            variable=self._startup_var, command=self._on_startup_toggle, **check_style,
        )
        startup_check.pack(side="left")
        self._auto_checks["startup"] = startup_check

        self._hint_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self._hint_var, bg=bg, fg=accent,
                 font=font_small, anchor="w", wraplength=590
                 ).pack(fill="x", anchor="w", pady=(10, 0))

        bottom = tk.Frame(outer, bg=bg)
        bottom.pack(fill="x", pady=(8, 0))
        tk.Label(bottom, text="关闭窗口只是藏到托盘，保活继续在后台运行。",
                 bg=bg, fg=muted, font=font_small).pack(side="left")
        add_button(bottom, "hide", "隐藏到托盘", self._hide).pack(side="right")
        tk.Button(
            bottom, text="退出保活", command=self._on_quit, cursor="hand2",
            bg=bg, fg="#b42318", activebackground="#fee2e2", activeforeground="#b42318",
            relief="flat", bd=0, padx=10, pady=5, font=font_small,
        ).pack(side="right", padx=(0, 6))

    # ---------------- 显示 / 隐藏 ---------------- #
    def _fit_window(self) -> None:
        """显示时再按布局算一次尺寸；tkinter 在窗口 withdrawn 时请求高度会偏小。"""
        root = self._root
        if root is None:
            return
        try:
            root.update_idletasks()
            width = max(680, root.winfo_reqwidth())
            height = max(root.winfo_reqheight(), 360)
            x = (root.winfo_screenwidth() - width) // 2
            y = (root.winfo_screenheight() - height) // 3
            root.geometry(f"{width}x{height}+{x}+{y}")
        except Exception:  # noqa: BLE001
            pass

    def show(self) -> None:
        if self._root is None:
            return
        self._visible = True
        try:
            self._root.deiconify()
            self._fit_window()
            self._root.lift()
            self._root.focus_force()
            self._root.attributes("-topmost", True)
            self._root.after(200, self._drop_topmost)
        except Exception:  # noqa: BLE001
            pass
        self._refresh_status()

    def _drop_topmost(self) -> None:
        if self._root is not None:
            try:
                self._root.attributes("-topmost", False)
            except Exception:  # noqa: BLE001
                pass

    def _hide(self, *_args) -> None:
        self._visible = False
        if self._root is not None:
            try:
                self._root.withdraw()
            except Exception:  # noqa: BLE001
                pass

    # ---------------- 状态刷新 ---------------- #
    def _refresh_status(self) -> None:
        if self._root is None or self._status_var is None:
            return
        try:
            snap = self.engine.snapshot()
        except Exception as exc:  # noqa: BLE001
            self.logger.debug("主界面读取状态失败：%s", exc)
            return
        if not isinstance(snap, dict):
            return
        text, color = status_badge(snap)
        self._status_var.set(text)
        self._status_label.configure(fg=color)
        detail = "\n".join(status_detail_lines(snap))
        self._detail_var.set(detail)
        state = str(snap.get("state") or "")
        paused = bool(snap.get("paused")) or state == "PAUSED"
        pause_text = "恢复保活" if paused else "暂停保活 30 分钟"
        try:
            self._buttons["pause"].configure(text=pause_text)
        except Exception:  # noqa: BLE001
            pass
        self._last_badge = text
        self._last_detail = detail
        self._last_pause_text = pause_text

    # ---------------- 按钮动作（UI 主线程） ---------------- #
    def _hint(self, text: str) -> None:
        if self._hint_var is not None:
            self._hint_var.set(text)

    def _on_check(self) -> None:
        self.engine.request("check")
        self._hint("已发出「立即检测 / 重连」请求，稍等几秒看状态。")

    def _on_pause(self) -> None:
        snap = self.engine.snapshot() or {}
        if snap.get("paused"):
            self.engine.request("resume")
            self._hint("已请求恢复保活。")
        else:
            self.engine.request("pause", minutes=30)
            self._hint("已暂停保活 30 分钟；到时间会自动恢复，也可以再点一次。")

    # ---------------- 自动设置（开机自启） ---------------- #
    def _get_startup_manager(self):
        if self._startup_manager is None:
            from .startup import StartupManager
            self._startup_manager = StartupManager(self.app_dir)
        return self._startup_manager

    def _read_startup_enabled(self) -> bool:
        try:
            manager = self._get_startup_manager()
            return bool(manager.state().get("enabled"))
        except Exception as exc:  # noqa: BLE001
            self.logger.debug("读取开机自启状态失败：%s", exc)
            return False

    def _on_startup_toggle(self) -> None:
        if self._startup_busy:
            return
        want = bool(self._startup_var.get()) if self._startup_var is not None else False
        # 勾选框已经立刻切换；慢操作（PowerShell 创建快捷方式）放后台，
        # 完成后由 _tick 在主线程还原结果，界面不再卡 2~3 秒。
        self._startup_busy = True
        check = self._auto_checks.get("startup")
        if check is not None:
            try:
                check.configure(state="disabled")
            except Exception:  # noqa: BLE001
                pass
        self._hint("正在设置开机自启…")
        threading.Thread(target=self._apply_startup_toggle, args=(want,), daemon=True).start()

    def _apply_startup_toggle(self, want: bool) -> None:
        """后台线程：只做系统调用，绝不碰 Tk 控件。"""
        try:
            manager = self._get_startup_manager()
            ok, message = manager.enable() if want else manager.disable()
            actual = want if ok else not want
        except Exception as exc:  # noqa: BLE001
            ok, message, actual = False, f"{type(exc).__name__}: {exc}", not want
        self._startup_result = (ok, message, actual, want)

    def _consume_startup_result(self) -> None:
        result = self._startup_result
        if result is None or self._root is None:
            return
        self._startup_result = None
        self._startup_busy = False
        ok, message, actual, want = result
        check = self._auto_checks.get("startup")
        if check is not None:
            try:
                check.configure(state="normal")
            except Exception:  # noqa: BLE001
                pass
        if self._startup_var is not None:
            self._startup_var.set(actual)
        self.logger.info("开机自启开关：目标=%s 结果=%s 当前=%s（%s）",
                         "开" if want else "关", "成功" if ok else "失败",
                         "开" if actual else "关", message)
        if ok:
            self._hint(message)
        else:
            self._hint("设置开机自启失败：" + _short(message, 160))

    def _on_quit(self) -> None:
        answer = self._messagebox.askyesno(
            "退出保活",
            "退出后如果网络掉线，就不会再自动重连了。\n\n确定要退出校园网保活吗？",
            parent=self._root,
        )
        if not answer:
            return
        self._hint("正在退出…")
        try:
            self.on_quit()
        except Exception:  # noqa: BLE001
            self.logger.exception("主界面请求退出失败")
        self.destroy()

    def destroy(self) -> None:
        self._visible = False
        # Tk 的 StringVar 在 __del__ 里会调用 Tcl；如果这个对象最后是在后台线程
        # （比如保活线程）里被循环垃圾回收，就会触发 Tcl_AsyncDelete 原生崩溃。
        # 所以趁现在还在 UI 主线程，先放掉变量和控件引用，再销毁 root 并回收一次。
        self._status_var = None
        self._detail_var = None
        self._hint_var = None
        self._startup_var = None
        self._startup_result = None
        self._startup_busy = False
        self._status_label = None
        self._buttons.clear()
        self._auto_checks.clear()
        self._startup_manager = None
        root = self._root
        self._root = None
        if root is not None:
            try:
                root.destroy()
            except Exception:  # noqa: BLE001
                pass
            del root
        self._tk = None
        self._messagebox = None
        try:
            import gc
            gc.collect()
        except Exception:  # noqa: BLE001
            pass
