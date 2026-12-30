"""校园网医生入口：一个 3 问的图形窗口，没桌面时退回控制台问答。"""
from __future__ import annotations

import sys
import threading
from typing import Any

from . import config as config_mod
from . import doctor as doctor_mod
from .logging_setup import get_logger

TITLE = "校园网医生 · 我上不了网"


def _gui_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import tkinter  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _get_logger(cfg: dict):
    try:
        return get_logger(
            quiet=True,
            keep_days=int(cfg.get("log", {}).get("keep_days", 14)),
            filename="doctor.log",
            clear_every_days=float(cfg.get("log", {}).get("clear_every_days", 0)),
        )
    except Exception:  # noqa: BLE001
        return None


def run_doctor(cfg_path: str | None = None, *, force_console: bool = False) -> int:
    """``--doctor`` 的入口。返回 0 表示已经在线，1 表示没有解决 / 取消。"""
    cfg = config_mod.load(cfg_path)
    if not force_console and _gui_available():
        try:
            return _run_gui(cfg)
        except Exception as exc:  # noqa: BLE001 - 图形起不来就退回控制台
            print(f"图形界面启动失败（{exc}），改用命令行模式")
    return _run_console(cfg)


# --------------------------------------------------------------------------- #
# 图形窗口
# --------------------------------------------------------------------------- #
def _run_gui(cfg: dict) -> int:
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title(TITLE)
    root.resizable(False, False)
    try:
        root.tk.call("tk", "scaling", 1.1)
    except Exception:  # noqa: BLE001
        pass

    title = ttk.Label(
        root,
        text="我上不了网？先回答 3 个小问题，我去现场查。",
        font=("Microsoft YaHei UI", 12, "bold"),
    )
    title.pack(anchor="w", padx=18, pady=(16, 2))
    ttk.Label(
        root,
        text="只做只读检查；改网络（重连 WiFi / 重新登录）前会先弹窗问你。不改 DNS、代理。",
        foreground="#666",
    ).pack(anchor="w", padx=18, pady=(0, 10))

    form = ttk.Frame(root, padding=(18, 0))
    form.pack(fill="x")
    question_list = doctor_mod.questions(cfg)
    labels_by_key: dict[str, dict[str, str]] = {}
    vars_by_key: dict[str, tk.StringVar] = {}
    for row, q in enumerate(question_list):
        ttk.Label(form, text=q["text"]).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=6)
        labels = [label for _value, label in q["options"]]
        mapping = {label: value for value, label in q["options"]}
        labels_by_key[q["key"]] = mapping
        default_label = labels[-1]
        var = tk.StringVar(value=default_label)
        vars_by_key[q["key"]] = var
        combo = ttk.Combobox(form, textvariable=var, values=labels, state="readonly", width=26)
        combo.grid(row=row, column=1, sticky="w", pady=6)
    form.columnconfigure(1, weight=1)

    buttons = ttk.Frame(root, padding=(18, 8, 18, 4))
    buttons.pack(fill="x")
    var_status = tk.StringVar(value="还没开始。点「开始诊断」即可。")
    status = ttk.Label(buttons, textvariable=var_status, foreground="#555")
    status.pack(side="left")
    btn_export = ttk.Button(buttons, text="导出诊断包", state="disabled")
    btn_export.pack(side="right", padx=(6, 0))
    btn_start = ttk.Button(buttons, text="开始诊断")
    btn_start.pack(side="right", padx=(6, 0))
    btn_close = ttk.Button(buttons, text="关闭", command=root.destroy)
    btn_close.pack(side="right", padx=(6, 0))

    log_frame = ttk.LabelFrame(root, text="诊断过程", padding=8)
    log_frame.pack(fill="both", expand=True, padx=18, pady=(4, 16))
    text_box = tk.Text(log_frame, height=20, width=74, wrap="word", state="disabled",
                       font=("Microsoft YaHei UI", 9))
    scroll = ttk.Scrollbar(log_frame, orient="vertical", command=text_box.yview)
    text_box.configure(yscrollcommand=scroll.set)
    text_box.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    state: dict[str, Any] = {"running": False, "report": None, "doctor": None}
    logger = _get_logger(cfg)

    def append(text: str) -> None:
        text_box.configure(state="normal")
        text_box.insert("end", text.rstrip() + "\n\n")
        text_box.see("end")
        text_box.configure(state="disabled")

    def push_event(text: str) -> None:
        try:
            root.after(0, lambda t=text: append(t))
        except Exception:  # noqa: BLE001
            pass

    def ask_confirm(assessment: Any) -> bool:
        done = threading.Event()
        result = {"ok": False}

        def show() -> None:
            try:
                result["ok"] = bool(messagebox.askyesno(
                    "校园网医生 · 确认",
                    f"{assessment.action_label}\n\n{assessment.action_detail}\n\n要现在做吗？",
                    parent=root,
                ))
            finally:
                done.set()

        try:
            root.after(0, show)
            done.wait(timeout=300)
        except Exception:  # noqa: BLE001
            return False
        return bool(done.is_set() and result["ok"])

    def finish_worker(report: dict, doctor: Any) -> None:
        state["running"] = False
        state["report"] = report
        state["doctor"] = doctor
        try:
            append("【结果】" + str(report.get("summary") or ""))
            var_status.set(f"诊断结束：{report.get('outcome_label') or report.get('outcome')}")
            btn_start.configure(state="normal")
            btn_export.configure(state="normal")
        except Exception:  # noqa: BLE001
            pass

    def fail_worker(exc: Exception) -> None:
        state["running"] = False
        append(f"诊断出错：{exc}")
        var_status.set("诊断出错，已停下；网络没有被改动。")
        try:
            btn_start.configure(state="normal")
        except Exception:  # noqa: BLE001
            pass

    def on_start() -> None:
        if state["running"]:
            return
        answers: dict[str, str] = {}
        for key, mapping in labels_by_key.items():
            label = vars_by_key[key].get()
            answers[key] = mapping.get(label, "unknown")
        state["running"] = True
        state["report"] = None
        text_box.configure(state="normal")
        text_box.delete("1.0", "end")
        text_box.configure(state="disabled")
        btn_start.configure(state="disabled")
        btn_export.configure(state="disabled")
        var_status.set("正在检查 WiFi、认证门户和外网探针…")

        def worker() -> None:
            try:
                doc = doctor_mod.Doctor(cfg, logger)
                report = doc.run(answers, confirm=ask_confirm, on_event=push_event)
                try:
                    root.after(0, lambda: finish_worker(report, doc))
                except Exception:  # noqa: BLE001
                    pass
            except Exception as exc:  # noqa: BLE001
                try:
                    root.after(0, lambda e=exc: fail_worker(e))
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=worker, name="doctor-worker", daemon=True).start()

    def on_export() -> None:
        report = state.get("report")
        doc = state.get("doctor")
        if not report or doc is None:
            return
        try:
            path = doc.export_report(report)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(TITLE, f"导出失败：{exc}", parent=root)
            return
        messagebox.showinfo(TITLE, f"诊断包已保存：\n{path}", parent=root)

    btn_start.configure(command=on_start)
    btn_export.configure(command=on_export)
    root.bind("<Escape>", lambda _e: root.destroy())
    _center(root)
    root.mainloop()
    report = state.get("report") or {}
    return 0 if report.get("outcome") == doctor_mod.OUTCOME_RESOLVED else 1


def _center(window) -> None:
    try:
        window.update_idletasks()
        width = window.winfo_width() or window.winfo_reqwidth()
        height = window.winfo_height() or window.winfo_reqheight()
        x = (window.winfo_screenwidth() - width) // 2
        y = (window.winfo_screenheight() - height) // 3
        window.geometry(f"+{x}+{y}")
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# 控制台（没有桌面时用）
# --------------------------------------------------------------------------- #
def _ask_console(cfg: dict) -> dict[str, str]:
    answers: dict[str, str] = {}
    print("先回答 3 个小问题（直接回车 = 不知道）：")
    for q in doctor_mod.questions(cfg):
        print("\n" + q["text"])
        for index, (_value, label) in enumerate(q["options"], 1):
            print(f"  {index}. {label}")
        try:
            raw = input("选一个编号：").strip()
        except EOFError:
            raw = ""
        if raw.isdigit() and 1 <= int(raw) <= len(q["options"]):
            answers[q["key"]] = q["options"][int(raw) - 1][0]
        else:
            answers[q["key"]] = "unknown"
    return answers


def _run_console(cfg: dict) -> int:
    print("校园网医生：先查 WiFi / 认证门户 / 外网探针，改网络前会先问你要不要做。")
    answers = _ask_console(cfg)
    doc = doctor_mod.Doctor(cfg, _get_logger(cfg))

    def confirm(assessment: Any) -> bool:
        print("\n" + ("─" * 52))
        print(f"下一步：{assessment.action_label}")
        print(assessment.action_detail)
        try:
            raw = input("要现在做吗？[y/N] ").strip().lower()
        except EOFError:
            return False
        return raw in ("y", "yes", "是")

    def on_event(text: str) -> None:
        print(text, flush=True)
        print("")

    report = doc.run(answers, confirm=confirm, on_event=on_event)
    print("=" * 52)
    print(f"{report.get('outcome_label')}：{report.get('summary')}")
    try:
        path = doc.export_report(report)
        print(f"诊断报告已保存：{path}")
    except Exception as exc:  # noqa: BLE001
        print(f"保存报告失败：{exc}")
    return 0 if report.get("outcome") == doctor_mod.OUTCOME_RESOLVED else 1


if __name__ == "__main__":  # 方便直接 python -m jitauth.doctor_ui 调试
    sys.exit(run_doctor(force_console="--console" in sys.argv))
