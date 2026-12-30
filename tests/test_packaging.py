"""打包 / 安装包 / 离线数据报告的测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from jitauth import __main__ as main_mod  # noqa: E402
from jitauth import __version__  # noqa: E402
from jitauth import collect as collect_mod  # noqa: E402
from jitauth import keepalive as keepalive_mod  # noqa: E402
from jitauth import paths as paths_mod  # noqa: E402
from jitauth import tray as tray_mod  # noqa: E402


def test_paths_source_and_frozen() -> None:
    source = paths_mod.resolve_app_dir(frozen=False, package_file=os.path.join(ROOT, "jitauth", "paths.py"),
                                       env_home="")
    assert source == ROOT, source
    frozen = paths_mod.resolve_app_dir(frozen=True, executable=r"C:\Apps\JITNetAutoLogin\JITNetAutoLogin.exe",
                                       env_home="")
    assert frozen == r"C:\Apps\JITNetAutoLogin", frozen
    override = paths_mod.resolve_app_dir(frozen=True, executable=r"C:\Apps\JIT\JIT.exe",
                                         env_home=r"D:\temp\jit-home")
    assert override == r"D:\temp\jit-home", override


def test_default_launch_args() -> None:
    assert main_mod.default_launch_args([]) == ["--watch", "--show"]
    assert main_mod.default_launch_args(["--setup"]) == ["--setup"]
    assert main_mod.default_launch_args(["--collect-data", "x.json"]) == ["--collect-data", "x.json"]


def test_tray_child_command_uses_exe_when_frozen() -> None:
    frozen = tray_mod.child_command("--doctor", frozen=True, executable=r"C:\Apps\JIT\JITNetAutoLogin.exe")
    assert frozen == [r"C:\Apps\JIT\JITNetAutoLogin.exe", "--doctor"], frozen
    source = tray_mod.child_command("--setup", frozen=False, executable=r"D:\python\pythonw.exe")
    assert source == [r"D:\python\pythonw.exe", "-m", "jitauth", "--setup"], source


def test_instance_mutex_name_can_be_isolated_for_tests() -> None:
    with patch.dict(os.environ, {"JIT_MUTEX_SUFFIX": ""}):
        assert keepalive_mod.instance_mutex_name() == "JITAUTH-Campus-KeepAlive"
    with patch.dict(os.environ, {"JIT_MUTEX_SUFFIX": "freeze-test"}):
        assert keepalive_mod.instance_mutex_name() == "JITAUTH-Campus-KeepAlive-freeze-test"


def test_collect_report_is_offline_and_anonymous() -> None:
    with patch.object(collect_mod, "_gui_check", return_value=(True, "")):
        report = collect_mod.build_share_report()
    assert report["app_version"] == __version__
    assert report["summary"]["eval_ok"] is True
    assert report["summary"]["eval_passed"] == 24
    assert report["summary"]["eval_total"] == 24
    assert report["summary"]["forbidden_action_count"] == 0
    assert report["billing"]["uses_llm"] is False
    assert report["eval"]["llm_calls"] == 0
    assert report["eval"]["total_tokens"] == 0
    assert report["environment"]["tkinter_gui_ok"] is True
    blob = json.dumps(report, ensure_ascii=False)
    # 报告不能带出评测用的假账号 / 假密码 / 本机用户名。
    assert "20260001" not in blob
    assert "eval-only-password" not in blob
    user = os.environ.get("USERNAME") or ""
    if len(user) >= 3:
        assert user not in blob
    # 不包含安装路径或用户目录。
    assert ROOT not in blob


def test_collect_cli_writes_report_and_returns_zero() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        target = os.path.join(tmp, "nested", "my-data.json")
        with patch.object(collect_mod, "_gui_check", return_value=(True, "")):
            rc = main_mod.main(["--collect-data", target])
        assert rc == 0
        assert os.path.isfile(target)
        with open(target, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        assert data["summary"]["eval_passed"] == 24
        assert data["source"] == "JITNetAutoLogin --collect-data"


def test_collect_accepts_directory() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with patch.object(collect_mod, "_gui_check", return_value=(True, "")):
            report = collect_mod.write_report(tmp)
        target = collect_mod.report_target(tmp)
        assert os.path.isfile(target)
        assert report["report_id"]
        assert os.path.dirname(target) == os.path.abspath(tmp)


def test_collect_error_report_scrubs_home_path() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        target = os.path.join(tmp, "err.json")
        collect_mod._write_error_report(target, RuntimeError(r"C:\Users\Alice\secret\config.json is bad"))
        with open(target, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        assert data["summary"]["overall_ok"] is False
        assert "Alice" not in data["error"]["message"]
        assert "<user>" in data["error"]["message"]


def test_packaging_assets_exist() -> None:
    for name in (
        "launcher.py", "JITNetAutoLogin.spec", "installer.iss",
        "version_info.txt", "app.ico", "ChineseSimplified.isl",
    ):
        path = os.path.join(ROOT, "packaging", name)
        assert os.path.isfile(path), path
    assert os.path.isfile(os.path.join(ROOT, "tools", "build_installer.ps1"))
    iss = open(os.path.join(ROOT, "packaging", "installer.iss"), encoding="utf-8").read()
    assert r"DefaultDirName={localappdata}\Programs\JITNetAutoLogin" in iss
    assert "PrivilegesRequired=lowest" in iss
    assert "JITNetAutoLogin-Setup" in iss
    assert "--watch --silent" in iss
    assert "[UninstallDelete]" in iss
    spec = open(os.path.join(ROOT, "packaging", "JITNetAutoLogin.spec"), encoding="utf-8").read()
    assert "console=False" in spec
    launcher = open(os.path.join(ROOT, "packaging", "launcher.py"), encoding="utf-8").read()
    assert "default_launch_args" in launcher
    assert "sys.stdout is None" in launcher
