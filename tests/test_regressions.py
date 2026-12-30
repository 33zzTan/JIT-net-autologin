"""收口阶段的回归测试：日志清理、浏览器成功判定、环境变量优先级、命令唤醒。"""
from __future__ import annotations

import copy
import os
import sys
import tempfile
import threading
import time
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from jitauth import browser as browser_mod  # noqa: E402
from jitauth import config as config_mod  # noqa: E402
from jitauth import doctor_llm  # noqa: E402
from jitauth import keepalive  # noqa: E402
from jitauth import logging_setup  # noqa: E402


def test_purge_old_logs_only_removes_logs() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        old = time.time() - 30 * 86400
        files = {
            "keepalive.log": True,
            "keepalive.log.2026-01-01": True,
            "doctor-cases.jsonl": False,
            "doctor-guard.json": False,
            "keepalive.state.json": False,
            ".last_clear": False,
        }
        for name in files:
            path = os.path.join(tmp, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("x")
            os.utime(path, (old, old))
        with patch.object(logging_setup, "LOG_DIR", tmp):
            logging_setup._purge_old_logs(7)
        for name, should_be_removed in files.items():
            exists = os.path.exists(os.path.join(tmp, name))
            assert exists is (not should_be_removed), name


def test_browser_success_rejects_error_pages() -> None:
    cfg = copy.deepcopy(config_mod.DEFAULTS)
    cases = [
        ({"url": "chrome-error://chromewebdata/", "title": "无法访问此网站",
          "hasPassword": False, "snippet": "ERR_CONNECTION_REFUSED"}, False, "Chrome 错误页"),
        ({"url": "http://10.50.0.10/", "title": "404 Not Found",
          "hasPassword": False, "snippet": "Not Found"}, False, "404 维护页"),
        ({"url": "about:blank", "title": "", "hasPassword": False, "snippet": ""},
         False, "空白页"),
        ({"url": "http://10.50.0.10/", "title": "上网登录页", "hasPassword": True,
          "snippet": "", "net_ok": False}, False, "登录页"),
        ({"url": "http://10.50.0.10/", "title": "上网登录页", "hasPassword": False,
          "online_hint": True, "net_ok": False, "snippet": ""},
         True, "探针被拦但 uid 表明已登录"),
        ({"url": "http://10.50.0.10/", "title": "认证成功", "hasPassword": False,
          "snippet": "认证成功，可以上网了"}, True, "成功提示页"),
    ]
    for verify, expected, label in cases:
        ok, _why = browser_mod._is_success(verify, cfg)
        assert ok is expected, f"{label}: got {ok}"


def test_readback_js_uses_real_password_position() -> None:
    js = browser_mod.READBACK_JS
    assert "inputs.indexOf(pwd)" in js
    assert "texts.indexOf(pwd)" not in js


def test_llm_env_overrides_config() -> None:
    cfg = copy.deepcopy(config_mod.DEFAULTS)
    cfg["doctor"]["llm"]["base_url"] = "https://config.example/v1"
    cfg["doctor"]["llm"]["model"] = "config-model"
    env = {"JIT_LLM_BASE_URL": "https://proxy.example/v1", "JIT_LLM_MODEL": "env-model"}
    with patch.dict(os.environ, env, clear=False):
        settings = doctor_llm.load_llm_settings(cfg)
    assert settings["base_url"] == "https://proxy.example/v1"
    assert settings["model"] == "env-model"


def test_idle_does_not_clear_arrived_wake_signal() -> None:
    class Settings:
        sleep_jump_threshold = 90.0

    class Log:
        def debug(self, *a, **k):
            pass

        info = warning = error = exception = debug

    eng = object.__new__(keepalive.KeepAliveEngine)
    eng._stop = threading.Event()
    eng._wake = threading.Event()
    eng.settings = Settings()
    eng.logger = Log()
    eng._wake.set()
    started = time.monotonic()
    eng._idle(2.0)
    elapsed = time.monotonic() - started
    assert elapsed < 0.5, f"wake signal was lost; waited {elapsed:.2f}s"
