"""开机自启开关的离线测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from jitauth import startup  # noqa: E402


def test_startup_current_launch_commands() -> None:
    src = startup.current_launch(app_dir=r"D:\code\proj", frozen=False,
                                 executable=r"D:\python\pythonw.exe")
    assert src == {
        "target": r"D:\python\pythonw.exe",
        "arguments": "-m jitauth --watch --silent",
        "workdir": r"D:\code\proj",
    }
    frozen = startup.current_launch(app_dir=r"C:\Apps\JIT", frozen=True,
                                    executable=r"C:\Apps\JIT\JITNetAutoLogin.exe")
    assert frozen == {
        "target": r"C:\Apps\JIT\JITNetAutoLogin.exe",
        "arguments": "--watch --silent",
        "workdir": r"C:\Apps\JIT",
    }


def test_startup_shortcut_roundtrip() -> None:
    if sys.platform != "win32":
        return
    with tempfile.TemporaryDirectory() as tmp:
        folder = os.path.join(tmp, "Startup")
        mgr = startup.StartupManager(
            app_dir=r"C:\Apps\JIT",
            startup_dir_path=folder,
            frozen=True,
            executable=r"C:\Apps\JIT\JITNetAutoLogin.exe",
            legacy_tasks=(),
        )
        assert mgr.state()["enabled"] is False
        ok, message = mgr.enable()
        assert ok, message
        assert mgr.state()["enabled"] is True
        assert os.path.isfile(mgr.shortcut_path)

        script = (
            "$w = New-Object -ComObject WScript.Shell\n"
            "$s = $w.CreateShortcut($env:JIT_LNK_PATH)\n"
            "Write-Output ('TARGET=' + $s.TargetPath)\n"
            "Write-Output ('ARGS=' + $s.Arguments)\n"
            "Write-Output ('WORKDIR=' + $s.WorkingDirectory)\n"
        )
        rc, out = startup.run_powershell(script, env={"JIT_LNK_PATH": mgr.shortcut_path})
        assert rc == 0, out
        assert "TARGET=C:\\Apps\\JIT\\JITNetAutoLogin.exe" in out, out
        assert "ARGS=--watch --silent" in out, out
        assert "WORKDIR=C:\\Apps\\JIT" in out, out

        ok, message = mgr.disable()
        assert ok, message
        assert mgr.state()["enabled"] is False
        assert not os.path.exists(mgr.shortcut_path)


def test_startup_legacy_task_state_and_disable() -> None:
    scripts: list[str] = []
    sch_calls: list[list[str]] = []

    def fake_ps(script: str, **kwargs):
        scripts.append(script)
        return 0, json.dumps([
            {"name": "JIT-Campus-AutoLogin", "state": "Disabled"},
            {"name": "JIT-Campus-KeepAlive", "state": "Ready"},
        ])

    def fake_schtasks(args, **kwargs):
        sch_calls.append(list(args))
        return 0, "SUCCESS"

    with tempfile.TemporaryDirectory() as tmp:
        mgr = startup.StartupManager(
            app_dir=ROOT, startup_dir_path=os.path.join(tmp, "Startup"),
            frozen=False, executable=r"D:\python\pythonw.exe",
            run_ps=fake_ps, legacy_tasks=("JIT-Campus-AutoLogin", "JIT-Campus-KeepAlive"),
            schtasks_runner=fake_schtasks,
        )
        st = mgr.state()
        assert st["enabled"] is True, st
        assert st["shortcut_exists"] is False
        assert [t["name"] for t in st["legacy_tasks"]] == [
            "JIT-Campus-AutoLogin", "JIT-Campus-KeepAlive"]
        ok, message = mgr.disable()
        assert ok, message
        # 没有快捷方式时，disable 也必须去停用旧计划任务；用 schtasks 而不是慢的 PowerShell
        assert len(scripts) == 1, scripts
        assert sch_calls == [
            ["/Change", "/TN", "JIT-Campus-AutoLogin", "/DISABLE"],
            ["/Change", "/TN", "JIT-Campus-KeepAlive", "/DISABLE"],
        ], sch_calls


def test_startup_running_but_disabled_task_is_off() -> None:
    """旧任务进程还在运行、但计划任务已禁用时，开关应显示为关。"""

    def fake_ps(script: str, **kwargs):
        return 0, json.dumps([
            {"name": "JIT-Campus-KeepAlive", "state": "Running", "enabled": False},
        ])

    with tempfile.TemporaryDirectory() as tmp:
        mgr = startup.StartupManager(
            app_dir=ROOT, startup_dir_path=os.path.join(tmp, "Startup"),
            frozen=False, executable=r"D:\python\pythonw.exe",
            run_ps=fake_ps, legacy_tasks=("JIT-Campus-KeepAlive",),
        )
        assert mgr.state()["enabled"] is False
