"""开机自启开关。

只管理**当前用户**的启动项，不需要管理员权限：

* 在「启动」文件夹创建 / 删除快捷方式（和安装包用的是同一个名字）；
* 停用旧版 1.0.0 装的两个计划任务（``JIT-Campus-AutoLogin`` /
  ``JIT-Campus-KeepAlive``），避免切到新版后旧版又被计划任务拉起来。

安装包版快捷方式指向 ``JITNetAutoLogin.exe --watch --silent``；
源码版指向 ``pythonw.exe -m jitauth --watch --silent``，工作目录都是程序根目录。
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from typing import Callable

from .paths import APP_DIR

SHORTCUT_NAME = "金科校园网自动登录（后台保活）.lnk"
LEGACY_TASKS = ("JIT-Campus-AutoLogin", "JIT-Campus-KeepAlive")
CREATE_NO_WINDOW = 0x08000000
_PS_TIMEOUT = 25


def startup_dir() -> str:
    appdata = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup")


def shortcut_path(startup_dir_path: str | None = None) -> str:
    return os.path.join(startup_dir_path or startup_dir(), SHORTCUT_NAME)


def current_launch(*, app_dir: str | None = None, frozen: bool | None = None,
                   executable: str | None = None) -> dict[str, str]:
    """当前进程对应的开机启动命令（target / arguments / workdir）。"""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        exe = executable or sys.executable
        return {"target": exe, "arguments": "--watch --silent",
                "workdir": app_dir or os.path.dirname(exe)}
    exe = executable or sys.executable or "pythonw.exe"
    # 源码模式用 pythonw，避免每次登录弹一个黑框
    if exe.lower().endswith("python.exe"):
        candidate = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(candidate):
            exe = candidate
    return {"target": exe, "arguments": "-m jitauth --watch --silent",
            "workdir": app_dir or APP_DIR}


def _decode(blob: bytes | None) -> str:
    if not blob:
        return ""
    for enc in ("utf-8", "gbk", "cp936", "latin-1"):
        try:
            return blob.decode(enc)
        except UnicodeDecodeError:
            continue
    return blob.decode("utf-8", errors="replace")


def run_powershell(script: str, *, env: dict[str, str] | None = None,
                   timeout: float = _PS_TIMEOUT) -> tuple[int, str]:
    """用 -EncodedCommand 跑一段 PowerShell，返回 (退出码, 输出)。"""
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    args = ["powershell.exe", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    try:
        proc = subprocess.run(
            args, capture_output=True, timeout=timeout, env=run_env,
            creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except FileNotFoundError:
        return 127, "PowerShell 不可用"
    except subprocess.TimeoutExpired:
        return 124, "PowerShell 超时"
    except OSError as exc:
        return 1, str(exc)
    return proc.returncode, _decode(proc.stdout) + _decode(proc.stderr)


def run_schtasks(args: list[str], timeout: float = 15) -> tuple[int, str]:
    """直接调用 schtasks.exe（比启动 PowerShell 模块快一个数量级）。"""
    try:
        proc = subprocess.run(
            ["schtasks.exe", *args], capture_output=True, timeout=timeout,
            creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except FileNotFoundError:
        return 127, "schtasks 不可用"
    except subprocess.TimeoutExpired:
        return 124, "schtasks 超时"
    except OSError as exc:
        return 1, str(exc)
    return proc.returncode, _decode(proc.stdout) + _decode(proc.stderr)


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


class StartupManager:
    """读写当前用户的开机自启状态。"""

    def __init__(self, app_dir: str | None = None, *,
                 startup_dir_path: str | None = None,
                 frozen: bool | None = None,
                 executable: str | None = None,
                 run_ps: Callable[..., tuple[int, str]] | None = None,
                 schtasks_runner: Callable[..., tuple[int, str]] | None = None,
                 legacy_tasks: tuple[str, ...] | list[str] | None = None) -> None:
        self.app_dir = app_dir or APP_DIR
        self.startup_dir = startup_dir_path or startup_dir()
        self.shortcut_path = os.path.join(self.startup_dir, SHORTCUT_NAME)
        self._run_ps = run_ps or run_powershell
        self._run_schtasks = schtasks_runner or run_schtasks
        self._legacy_tasks = tuple(LEGACY_TASKS if legacy_tasks is None else legacy_tasks)
        self._launch = current_launch(app_dir=self.app_dir, frozen=frozen, executable=executable)

    # ---------------- 旧计划任务 ---------------- #
    def legacy_task_states(self) -> list[dict]:
        if not self._legacy_tasks:
            return []
        names = ",".join(_ps_quote(n) for n in self._legacy_tasks)
        script = (
            "$ProgressPreference = 'SilentlyContinue'\n"
            "$names = @(" + names + ")\n"
            "$out = @()\n"
            "foreach ($n in $names) {\n"
            "  $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue\n"
            "  if ($t) { $out += [pscustomobject]@{ name = $n; state = $t.State.ToString(); enabled = [bool]$t.Settings.Enabled } }\n"
            "}\n"
            "$out | ConvertTo-Json -Compress\n"
        )
        try:
            rc, output = self._run_ps(script)
        except Exception:  # noqa: BLE001
            return []
        if rc != 0:
            return []
        data = None
        for line in reversed((output or "").splitlines()):
            line = line.strip()
            if not line or line[0] not in "[{":
                continue
            try:
                data = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
        if isinstance(data, dict):
            data = [data]
        rows: list[dict] = []
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                state = str(item.get("state") or "Unknown")
                raw_enabled = item.get("enabled")
                rows.append({
                    "name": str(item.get("name") or ""),
                    "state": state,
                    "enabled": (bool(raw_enabled) if raw_enabled is not None
                                else state.strip().lower() != "disabled"),
                })
        return rows

    def _disable_legacy_tasks(self) -> tuple[bool, str]:
        if not self._legacy_tasks:
            return True, ""
        failed: list[str] = []
        for name in self._legacy_tasks:
            try:
                rc, output = self._run_schtasks(["/Change", "/TN", name, "/DISABLE"])
                if rc != 0:
                    # 任务不存在时不用管；存在但改不动才算失败
                    qrc, _ = self._run_schtasks(["/Query", "/TN", name])
                    if qrc == 0:
                        failed.append(f"{name}: {(output or '').strip()[:120]}")
            except Exception as exc:  # noqa: BLE001
                failed.append(f"{name}: {type(exc).__name__}: {exc}")
        if failed:
            return False, "; ".join(failed)[:240]
        return True, "ok"

    # ---------------- 启动文件夹快捷方式 ---------------- #
    def _shortcut_exists(self) -> bool:
        return os.path.isfile(self.shortcut_path)

    def state(self) -> dict:
        shortcut = self._shortcut_exists()
        # 有启动快捷方式时不必额外跑 PowerShell 查旧任务；点关闭时会一并停用旧任务。
        legacy = [] if shortcut else self.legacy_task_states()
        return {
            "enabled": bool(shortcut or any(t.get("enabled") for t in legacy)),
            "shortcut_exists": shortcut,
            "shortcut_path": self.shortcut_path,
            "legacy_tasks": legacy,
            "target": self._launch["target"],
            "arguments": self._launch["arguments"],
            "workdir": self._launch["workdir"],
        }

    def _create_shortcut(self) -> tuple[bool, str]:
        try:
            os.makedirs(self.startup_dir, exist_ok=True)
        except OSError as exc:
            return False, f"创建启动文件夹失败：{exc}"
        env = {
            "JIT_LNK_PATH": self.shortcut_path,
            "JIT_LNK_TARGET": self._launch["target"],
            "JIT_LNK_ARGS": self._launch["arguments"],
            "JIT_LNK_WORKDIR": self._launch["workdir"],
            "JIT_LNK_DESC": "金科校园网自动登录（后台保活）",
        }
        script = (
            "$ErrorActionPreference = 'Stop'\n"
            "$w = New-Object -ComObject WScript.Shell\n"
            "$s = $w.CreateShortcut($env:JIT_LNK_PATH)\n"
            "$s.TargetPath = $env:JIT_LNK_TARGET\n"
            "$s.Arguments = $env:JIT_LNK_ARGS\n"
            "$s.WorkingDirectory = $env:JIT_LNK_WORKDIR\n"
            "$s.Description = $env:JIT_LNK_DESC\n"
            "$s.WindowStyle = 7\n"
            "$s.Save()\n"
            "Write-Output 'OK'\n"
        )
        try:
            rc, output = self._run_ps(script, env=env)
        except Exception as exc:  # noqa: BLE001
            return False, f"{type(exc).__name__}: {exc}"
        if rc != 0 or not self._shortcut_exists():
            return False, (output or "").strip()[:240] or "创建快捷方式失败"
        return True, "OK"

    def _remove_shortcut(self) -> tuple[bool, str]:
        if not self._shortcut_exists():
            return True, ""
        try:
            os.remove(self.shortcut_path)
        except OSError as exc:
            return False, f"删除启动快捷方式失败：{exc}"
        return True, ""

    # ---------------- 对外开关 ---------------- #
    def enable(self) -> tuple[bool, str]:
        ok, message = self._create_shortcut()
        if not ok:
            return False, message
        tasks_ok, tasks_message = self._disable_legacy_tasks()
        if not tasks_ok:
            return True, f"已开启开机自启；但停用旧计划任务失败：{tasks_message}"
        return True, "已开启：登录 Windows 后自动在托盘保活"

    def disable(self) -> tuple[bool, str]:
        ok, message = self._remove_shortcut()
        if not ok:
            return False, message
        tasks_ok, tasks_message = self._disable_legacy_tasks()
        if not tasks_ok:
            return False, f"启动快捷方式已删除，但停用旧计划任务失败：{tasks_message}"
        return True, "已关闭开机自启"
