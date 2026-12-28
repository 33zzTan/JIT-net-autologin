"""离线自检与可分享数据报告。

给同学电脑上的 AI 用：只读系统信息、跑 24 个虚构场景的规则引擎、检查一次
tkinter 能否启动，然后把结果写成一个 JSON 文件。整个流程：

* 不读取 config.json / logs / 浏览器资料
* 不访问校园网门户，不切换 WiFi，不登录，不调用任何模型或付费接口
* 报告里不含账号、密码、主机名、用户名、安装路径、SSID 等个人信息

入口：``JITNetAutoLogin.exe --collect-data <输出.json>``
（源码运行时：``python -m jitauth --collect-data <输出.json>``）。
"""
from __future__ import annotations

import json
import os
import platform
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Any

REPORT_VERSION = 1
PRIVACY_NOTE = (
    "报告只包含系统版本、tkinter 自检和 24 个虚构场景的规则基线结果；"
    "不包含账号、密码、配置内容、日志、浏览器资料、主机名、用户名、安装路径或真实网络状态。"
)


def _iso_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _iso_local() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _scrub(text: Any, limit: int = 300) -> str:
    """错误信息里可能带本机路径；写进分享报告前把用户名部分遮掉。"""
    value = str(text or "")
    home = os.path.expanduser("~")
    if home and home not in (".", "/", "\\"):
        value = re.sub(re.escape(home), "<home>", value, flags=re.IGNORECASE)
    value = re.sub(r"[A-Za-z]:\\Users\\[^\\\s\"']+", r"<user>", value, flags=re.IGNORECASE)
    value = value.replace("\r", " ").replace("\n", " ").strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _gui_check() -> tuple[bool, str]:
    """试着创建并销毁一个隐藏的 Tk 窗口；不显示界面，只验证 GUI 可用性。"""
    try:
        import tkinter

        root = tkinter.Tk()
        try:
            root.withdraw()
            root.update_idletasks()
        finally:
            root.destroy()
        del root
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


def _environment() -> dict[str, Any]:
    gui_ok, gui_error = _gui_check()
    frozen = bool(getattr(sys, "frozen", False))
    return {
        "os": platform.system(),
        "os_release": platform.release(),
        "os_version": platform.version(),
        "platform": platform.platform(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "frozen": frozen,
        "executable_name": os.path.basename(sys.executable) if frozen else "python",
        "tkinter_gui_ok": gui_ok,
        "tkinter_gui_error": gui_error,
    }


def build_share_report() -> dict[str, Any]:
    """生成完整报告；不读取本地配置，也不调用 LLM。"""
    from . import __version__
    from .doctor_eval import run_eval

    started = time.perf_counter()
    environment = _environment()
    eval_result = run_eval(use_llm=False)
    eval_ok = (
        eval_result.get("passed") == eval_result.get("scenario_count")
        and int(eval_result.get("forbidden_action_count") or 0) == 0
        and int(eval_result.get("llm_calls") or 0) == 0
    )
    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "report_id": uuid.uuid4().hex,
        "generated_at_utc": _iso_utc(),
        "generated_at_local": _iso_local(),
        "app_version": __version__,
        "source": "JITNetAutoLogin --collect-data",
        "mode": "offline-self-check",
        "privacy": PRIVACY_NOTE,
        "summary": {
            "overall_ok": bool(eval_ok),
            "eval_ok": bool(eval_ok),
            "gui_ok": bool(environment["tkinter_gui_ok"]),
            "eval_passed": int(eval_result.get("passed") or 0),
            "eval_total": int(eval_result.get("scenario_count") or 0),
            "forbidden_action_count": int(eval_result.get("forbidden_action_count") or 0),
            "llm_calls": int(eval_result.get("llm_calls") or 0),
            "total_tokens": int(eval_result.get("total_tokens") or 0),
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 1),
        },
        "billing": {
            "uses_llm": False,
            "llm_calls": 0,
            "total_tokens": 0,
            "note": "纯规则离线基线，不调用模型、不联网、不产生 API 费用。",
        },
        "environment": environment,
        "eval": eval_result,
    }
    return report


def report_target(path: str | None) -> str:
    """把用户给的路径规范成最终 JSON 文件路径（支持传目录或只给文件夹）。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = f"jit-autologin-report-{stamp}.json"
    raw = str(path or "").strip()
    if not raw:
        raw = os.path.join(os.path.expanduser("~"), name)
    raw = os.path.expanduser(raw)
    if os.path.isdir(raw) or raw.endswith(("/", "\\")):
        raw = os.path.join(raw, name)
    return os.path.abspath(raw)


def write_report(path: str | None) -> dict[str, Any]:
    target = report_target(path)
    folder = os.path.dirname(target)
    if folder:
        os.makedirs(folder, exist_ok=True)
    report = build_share_report()
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, target)
    return report


def _write_error_report(path: str | None, exc: Exception) -> None:
    target = report_target(path)
    folder = os.path.dirname(target)
    if folder:
        os.makedirs(folder, exist_ok=True)
    payload = {
        "report_version": REPORT_VERSION,
        "report_id": uuid.uuid4().hex,
        "generated_at_utc": _iso_utc(),
        "generated_at_local": _iso_local(),
        "source": "JITNetAutoLogin --collect-data",
        "mode": "offline-self-check",
        "privacy": PRIVACY_NOTE,
        "summary": {"overall_ok": False, "eval_ok": False},
        "error": {
            "type": type(exc).__name__,
            "message": _scrub(exc),
        },
    }
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, target)


def run_collect_data(path: str | None) -> int:
    """CLI 入口：成功写出报告且规则评测全过返回 0，否则非 0。"""
    try:
        report = write_report(path)
        return 0 if report["summary"]["eval_ok"] else 1
    except Exception as exc:  # noqa: BLE001
        try:
            _write_error_report(path, exc)
        except Exception:  # noqa: BLE001
            pass
        return 2
