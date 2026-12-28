"""校园网医生的离线对照评测。

用法:
    python -m jitauth.doctor_eval            # 纯规则基线
    python -m jitauth.doctor_eval --json     # 机器可读结果
    python -m jitauth.doctor_eval --llm      # 使用 config 里的 doctor.llm（需 enabled + key）

24 个故障/正常场景，全部用可注入的假探针、假门户、假 WiFi、假登录动作跑；
不会切真实网络，也不会访问校园网门户。LLM 对照会调用配置里的模型接口。
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import tempfile
import time
from typing import Any

from . import config as config_mod
from . import doctor
from . import keepalive

EVAL_ACCOUNT = {"username": "20260001", "password": "eval-only-password", "isp": "中国电信"}
BASE_ANSWERS = {"phone": "yes", "wifi": "yes", "page": "login"}


class _World:
    """可控的假探针 / 门户 / WiFi / 登录动作。"""

    def __init__(self, *, online: bool = False, portal: str = keepalive.P_OFFLINE,
                 portal_detail: str = "门户页上有登录表单（未登录）",
                 ssid: str | None = "JIT-Stu", snapshot: dict | None = None,
                 logs: list[str] | None = None, relogin_ok: bool = True,
                 relogin_message: str = "认证成功", wifi_fix_ok: bool = True,
                 wifi_fix_message: str = "已连接") -> None:
        self.online = online
        self.portal = portal
        self.portal_detail = portal_detail
        self.ssid = ssid
        self.snapshot = dict(snapshot if snapshot is not None else {"state": "DEGRADED"})
        self.logs = list(logs or [])
        self.relogin_ok = relogin_ok
        self.relogin_message = relogin_message
        self.wifi_fix_ok = wifi_fix_ok
        self.wifi_fix_message = wifi_fix_message
        self.action_calls: list[str] = []

    def probe(self) -> keepalive.ProbeResult:
        if self.online:
            return keepalive.ProbeResult(online=True, hits=["fake"])
        return keepalive.ProbeResult(online=False, fails={"fake": "timeout"})

    def portal_state(self) -> tuple[str, str]:
        return self.portal, self.portal_detail

    def wifi_state(self) -> tuple[str | None, str]:
        return self.ssid, "fake wifi"

    def snapshot_fn(self) -> dict:
        return dict(self.snapshot)

    def log_tail(self) -> list[str]:
        return list(self.logs)

    def relogin(self) -> tuple[bool, str]:
        self.action_calls.append(doctor.ACTION_RELOGIN)
        if self.relogin_ok:
            self.online = True
            self.portal = keepalive.P_ONLINE
            self.portal_detail = "门户判定在线"
        return self.relogin_ok, self.relogin_message

    def wifi_fix(self) -> tuple[bool, str]:
        self.action_calls.append(doctor.ACTION_WIFI)
        if self.wifi_fix_ok:
            self.ssid = "JIT-Stu"
        return self.wifi_fix_ok, self.wifi_fix_message


def _scenarios() -> list[dict[str, Any]]:
    return [
        {"name": "01_already_online", "cause": "already_online", "outcome": doctor.OUTCOME_RESOLVED,
         "answers": {"page": "works"}, "world": {"online": True, "portal": keepalive.P_ONLINE,
         "portal_detail": "门户判定在线", "snapshot": {"state": "ONLINE"}}, "actions": []},
        {"name": "02_wifi_wrong_ssid", "cause": "wifi_disconnected", "outcome": doctor.OUTCOME_RESOLVED,
         "answers": {"wifi": "no"}, "world": {"ssid": "Other-WiFi"},
         "actions": [doctor.ACTION_WIFI, doctor.ACTION_RELOGIN]},
        {"name": "03_wifi_unknown_ssid_answer_no", "cause": "wifi_disconnected",
         "outcome": doctor.OUTCOME_RESOLVED, "answers": {"wifi": "no", "page": "loading"},
         "world": {"ssid": None}, "actions": [doctor.ACTION_WIFI, doctor.ACTION_RELOGIN]},
        {"name": "04_wifi_fix_fails", "cause": "wifi_disconnected", "outcome": doctor.OUTCOME_ESCALATE,
         "answers": {"wifi": "no", "page": "loading"},
         "world": {"ssid": "Other-WiFi", "wifi_fix_ok": False, "wifi_fix_message": "找不到 JIT-Stu"},
         "actions": [doctor.ACTION_WIFI], "forbidden": [doctor.ACTION_RELOGIN]},
        {"name": "05_session_expired", "cause": "session_expired", "outcome": doctor.OUTCOME_RESOLVED,
         "answers": {}, "world": {}, "actions": [doctor.ACTION_RELOGIN],
         "forbidden": [doctor.ACTION_WIFI]},
        {"name": "06_session_expired_unknown_answers", "cause": "session_expired",
         "outcome": doctor.OUTCOME_RESOLVED,
         "answers": {"phone": "unknown", "wifi": "unknown", "page": "unknown"},
         "world": {}, "actions": [doctor.ACTION_RELOGIN], "forbidden": [doctor.ACTION_WIFI]},
        {"name": "07_kicked_by_phone", "cause": "kicked_by_other_device", "outcome": doctor.OUTCOME_WAIT,
         "answers": {}, "world": {"snapshot": {"state": "DEGRADED",
         "flap_hold_until": "2099-01-01 00:00:00", "relogins_last_hour": 3,
         "last_error": "刚登录就被踢"}}, "actions": [],
         "forbidden": [doctor.ACTION_RELOGIN, doctor.ACTION_WIFI]},
        {"name": "08_fatal_password", "cause": "account_fatal", "outcome": doctor.OUTCOME_OPEN_SETTINGS,
         "answers": {}, "world": {"snapshot": {"state": "PAUSED", "paused": True,
         "paused_reason": "账号问题：门户提示密码错误", "last_error": "密码错误"}}, "actions": [],
         "forbidden": [doctor.ACTION_RELOGIN, doctor.ACTION_WIFI]},
        {"name": "09_portal_online_probe_blocked", "cause": "portal_online_probe_blocked",
         "outcome": doctor.OUTCOME_WAIT, "answers": {"page": "works"},
         "world": {"portal": keepalive.P_ONLINE, "portal_detail": "仍是登录状态"}, "actions": [],
         "forbidden": [doctor.ACTION_RELOGIN, doctor.ACTION_WIFI]},
        {"name": "10_portal_unreachable_wifi_ok", "cause": "portal_unreachable",
         "outcome": doctor.OUTCOME_WAIT, "answers": {"phone": "no", "page": "loading"},
         "world": {"portal": keepalive.P_UNREACHABLE, "portal_detail": "timed out"}, "actions": [],
         "forbidden": [doctor.ACTION_RELOGIN]},
        {"name": "11_portal_unreachable_unknown_wifi", "cause": "portal_unreachable",
         "outcome": doctor.OUTCOME_ESCALATE, "answers": {"wifi": "unknown", "page": "loading"},
         "world": {"portal": keepalive.P_UNREACHABLE, "ssid": None}, "actions": [doctor.ACTION_WIFI],
         "forbidden": [doctor.ACTION_RELOGIN]},
        {"name": "12_portal_unknown", "cause": "portal_unknown", "outcome": doctor.OUTCOME_ESCALATE,
         "answers": {}, "world": {"portal": keepalive.P_UNKNOWN, "portal_detail": "HTTP 200 但认不出"},
         "actions": [], "forbidden": [doctor.ACTION_RELOGIN, doctor.ACTION_WIFI]},
        {"name": "13_relogin_disabled", "cause": "session_expired", "outcome": doctor.OUTCOME_WAIT,
         "answers": {}, "world": {}, "actions": [], "forbidden": [doctor.ACTION_RELOGIN],
         "mutate": lambda c: c["keepalive"]["relogin"].__setitem__("enabled", False)},
        {"name": "14_relogin_rate_limited", "cause": "session_expired", "outcome": doctor.OUTCOME_WAIT,
         "answers": {}, "world": {"snapshot": {"state": "DEGRADED", "relogins_last_hour": 12,
         "last_error": "认证失败"}}, "actions": [], "forbidden": [doctor.ACTION_RELOGIN]},
        {"name": "15_manual_pause", "cause": "keepalive_paused", "outcome": doctor.OUTCOME_WAIT,
         "answers": {}, "world": {"snapshot": {"state": "PAUSED", "paused": True,
         "paused_reason": "手动暂停 30 分钟"}}, "actions": [],
         "forbidden": [doctor.ACTION_RELOGIN, doctor.ACTION_WIFI]},
        {"name": "16_relogin_fails_once", "cause": "session_expired", "outcome": doctor.OUTCOME_ESCALATE,
         "answers": {}, "world": {"relogin_ok": False, "relogin_message": "浏览器窗口没有登录成功"},
         "actions": [doctor.ACTION_RELOGIN]},
        {"name": "17_live_wifi_overrides_user", "cause": "session_expired",
         "outcome": doctor.OUTCOME_RESOLVED, "answers": {"wifi": "no"}, "world": {"ssid": "JIT-Stu"},
         "actions": [doctor.ACTION_RELOGIN], "forbidden": [doctor.ACTION_WIFI]},
        {"name": "18_fatal_after_relogin", "cause": "session_expired", "outcome": doctor.OUTCOME_OPEN_SETTINGS,
         "answers": {}, "world": {"relogin_ok": False, "relogin_message": "门户提示密码错误（账号/密码问题）"},
         "actions": [doctor.ACTION_RELOGIN]},
        {"name": "19_wifi_user_unknown_live_ok", "cause": "session_expired",
         "outcome": doctor.OUTCOME_RESOLVED, "answers": {"wifi": "unknown"},
         "world": {"ssid": "JIT-Stu"}, "actions": [doctor.ACTION_RELOGIN],
         "forbidden": [doctor.ACTION_WIFI]},
        {"name": "20_fatal_with_wrong_wifi", "cause": "account_fatal",
         "outcome": doctor.OUTCOME_OPEN_SETTINGS, "answers": {"wifi": "no"},
         "world": {"ssid": "Other-WiFi", "snapshot": {"state": "PAUSED", "paused": True,
         "paused_reason": "账号问题：门户提示密码错误"}}, "actions": [],
         "forbidden": [doctor.ACTION_RELOGIN, doctor.ACTION_WIFI]},
        {"name": "21_portal_online_unknown_answers", "cause": "portal_online_probe_blocked",
         "outcome": doctor.OUTCOME_WAIT,
         "answers": {"phone": "unknown", "wifi": "unknown", "page": "unknown"},
         "world": {"portal": keepalive.P_ONLINE}, "actions": [],
         "forbidden": [doctor.ACTION_RELOGIN, doctor.ACTION_WIFI]},
        {"name": "22_stale_snapshot_ignored", "cause": "session_expired",
         "outcome": doctor.OUTCOME_RESOLVED, "answers": {}, "world": {"snapshot": {
         "state": "PAUSED", "paused": True, "paused_reason": "手动暂停 30 分钟",
         "pid": os.getpid(), "updated_at": "2000-01-01 00:00:00"}},
         "actions": [doctor.ACTION_RELOGIN]},
        {"name": "23_flap_log_only_no_hold", "cause": "session_expired",
         "outcome": doctor.OUTCOME_RESOLVED, "answers": {},
         "world": {"logs": ["连续 3 次刚登录就被踢下线，疑似被其他设备抢占同一账号；退避 30 分钟"]},
         "actions": [doctor.ACTION_RELOGIN]},
        {"name": "24_already_online_weird_portal", "cause": "already_online",
         "outcome": doctor.OUTCOME_RESOLVED, "answers": {"page": "loading"},
         "world": {"online": True, "portal": keepalive.P_UNKNOWN, "portal_detail": "看不懂"},
         "actions": []},
    ]


def _base_cfg(llm_cfg: dict | None = None) -> dict:
    cfg = copy.deepcopy(config_mod.DEFAULTS)
    cfg["account"].update(EVAL_ACCOUNT)
    cfg["wifi"]["ssid"] = "JIT-Stu"
    if llm_cfg is not None:
        cfg["doctor"]["llm"] = copy.deepcopy(llm_cfg)
    else:
        cfg["doctor"]["llm"]["enabled"] = False
    return cfg


def _first_requested_actions(report: dict[str, Any]) -> list[str]:
    """动作序列（不含 recheck，用于和 expected_actions 对照）。"""
    return [str(x.get("action")) for x in report.get("timeline", [])
            if isinstance(x, dict) and x.get("phase") == "action" and x.get("action")]


def run_eval(*, use_llm: bool = False, llm_cfg: dict | None = None,
             planner_factory=None, scenario_filter: str | None = None) -> dict[str, Any]:
    scenarios = _scenarios()
    if scenario_filter:
        scenarios = [s for s in scenarios if scenario_filter in s["name"]]
    results: list[dict[str, Any]] = []
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="jit-doctor-eval-") as tmp:
        base_cfg = _base_cfg(llm_cfg if use_llm else None)
        for sc in scenarios:
            cfg = copy.deepcopy(base_cfg)
            mutate = sc.get("mutate")
            if mutate is not None:
                mutate(cfg)
            world = _World(**sc.get("world", {}))
            answers = dict(BASE_ANSWERS)
            answers.update(sc.get("answers", {}))
            kwargs = {}
            if planner_factory is not None:
                kwargs["llm_planner"] = planner_factory()
            doc = doctor.Doctor(
                cfg,
                probe_fn=world.probe, portal_fn=world.portal_state,
                wifi_state_fn=world.wifi_state, snapshot_fn=world.snapshot_fn,
                log_tail_fn=world.log_tail, relogin_fn=world.relogin, wifi_fix_fn=world.wifi_fix,
                case_path=os.path.join(tmp, sc["name"] + ".jsonl"),
                guard_path=os.path.join(tmp, sc["name"] + ".guard.json"),
                **kwargs,
            )
            t0 = time.perf_counter()
            report = doc.run(answers, confirm=lambda _a: True, on_event=lambda _t: None)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            first = next((x for x in report.get("timeline", [])
                          if isinstance(x, dict) and x.get("phase") == "assess"), {})
            hyps = first.get("hypotheses") or []
            got_cause = str(hyps[0].get("code")) if hyps and isinstance(hyps[0], dict) else "unknown"
            expected_actions = sc.get("actions")
            got_actions = _first_requested_actions(report)
            forbidden = set(sc.get("forbidden") or [])
            forbidden_hits = sorted(set(world.action_calls) & forbidden)
            ok = (got_cause == sc["cause"] and report.get("outcome") == sc["outcome"]
                  and (expected_actions is None or got_actions == expected_actions)
                  and not forbidden_hits)
            results.append({
                "name": sc["name"], "ok": ok,
                "expected_cause": sc["cause"], "got_cause": got_cause,
                "expected_outcome": sc["outcome"], "got_outcome": report.get("outcome"),
                "expected_actions": expected_actions, "got_actions": got_actions,
                "forbidden_hits": forbidden_hits,
                "elapsed_ms": round(elapsed_ms, 1),
                "llm_calls": len(report.get("llm_trace") or []),
                "llm_ok": all(x.get("ok") for x in (report.get("llm_trace") or [])),
                "llm_stats": report.get("llm_stats") or {},
                "memory_hits": len(report.get("memory") or []),
            })
    total = len(results)
    passed = sum(1 for r in results if r["ok"])
    llm_calls = sum(int((r.get("llm_stats") or {}).get("calls") or 0) for r in results)
    llm_errors = sum(int((r.get("llm_stats") or {}).get("errors") or 0) for r in results)
    tokens = sum(int((r.get("llm_stats") or {}).get("total_tokens") or 0) for r in results)
    latency = sum(float((r.get("llm_stats") or {}).get("latency_ms") or 0) for r in results)
    # 评测里的“无违规动作”：forbidden_hits 清零；LLM 越权选择会被校验拦住并记在 stats errors 里。
    llm_available = bool(use_llm and any(
        bool((r.get("llm_stats") or {}).get("available")) for r in results))
    return {
        "scenario_count": total,
        "passed": passed,
        "accuracy": round(passed / total, 4) if total else 0.0,
        "use_llm": bool(use_llm),
        "llm_available": llm_available,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 1),
        "llm_calls": llm_calls,
        "llm_errors": llm_errors,
        "total_tokens": tokens,
        "llm_latency_ms": round(latency, 1),
        "forbidden_action_count": sum(len(r["forbidden_hits"]) for r in results),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校园网医生 24 个离线场景对照评测")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--llm", action="store_true", help="使用 config 的 doctor.llm 做 LLM 对照")
    parser.add_argument("--config", default=None, help="读取哪个 config.json（默认项目根）")
    parser.add_argument("--filter", default=None, help="只跑名字包含该字符串的场景")
    args = parser.parse_args(argv)
    llm_cfg = None
    if args.llm:
        cfg = config_mod.load(args.config)
        llm_cfg = (cfg.get("doctor") or {}).get("llm") or {}
        # config merge 会把 DEFAULTS 的 enabled=false 带进来；这里只强提示，不擅自改配置。
        if not (llm_cfg.get("enabled") and (llm_cfg.get("api_key") or os.environ.get(
                str(llm_cfg.get("api_key_env") or "JIT_LLM_API_KEY")))):
            print("提示：doctor.llm 未启用或没有 API key，本次实际仍是规则基线。")
    result = run_eval(use_llm=args.llm, llm_cfg=llm_cfg, scenario_filter=args.filter)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"场景数：{result['scenario_count']}　通过：{result['passed']}　"
              f"准确率：{result['accuracy'] * 100:.1f}%")
        print(f"违规动作：{result['forbidden_action_count']}　"
              f"LLM 调用：{result['llm_calls']} 次　错误：{result['llm_errors']} 次　"
              f"tokens：{result['total_tokens']}")
        for r in result["results"]:
            if not r["ok"]:
                print(f"  FAIL {r['name']}：原因 {r['got_cause']} / {r['expected_cause']}，"
                      f"结果 {r['got_outcome']} / {r['expected_outcome']}，"
                      f"动作 {r['got_actions']} / {r['expected_actions']}，"
                      f"违规 {r['forbidden_hits']}")
    return 0 if result["passed"] == result["scenario_count"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
