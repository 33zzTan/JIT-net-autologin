"""校园网医生（诊断 Agent）离线测试。

用法: python tests/test_doctor.py
全部用假工具，不切真实 WiFi、不登录、不访问门户。
"""
from __future__ import annotations

import itertools
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from jitauth import config as config_mod  # noqa: E402
from jitauth import doctor  # noqa: E402
from jitauth import doctor_ui  # noqa: E402
from jitauth import keepalive  # noqa: E402
from jitauth import __main__ as main_mod  # noqa: E402

FAILURES: list[str] = []
_TMP = tempfile.mkdtemp(prefix="jit-doctor-test-")
_SEQ = itertools.count()


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'OK  ' if cond else 'FAIL'} {name}" + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILURES.append(f"{name}: {detail}")
        raise AssertionError(f"{name}: {detail}")


def cfg_for_test() -> dict:
    cfg = config_mod.load()
    cfg["wifi"]["ssid"] = "JIT-Stu"
    cfg["account"].update(username="20260001", password="testpass123", isp="中国电信")
    return cfg


class FakeWorld:
    """可控的探针 / 门户 / WiFi / 登录动作，全部离线。"""

    def __init__(
        self,
        *,
        online: bool = False,
        portal: str = keepalive.P_OFFLINE,
        portal_detail: str = "门户页上有登录表单（未登录）",
        ssid: str | None = "JIT-Stu",
        snapshot: dict | None = None,
        logs: list[str] | None = None,
        relogin_ok: bool = True,
        relogin_message: str = "认证成功",
        wifi_fix_ok: bool = True,
        wifi_fix_message: str = "已连接",
    ) -> None:
        self.online = online
        self.portal = online and portal == keepalive.P_OFFLINE and keepalive.P_ONLINE or portal
        self.portal_detail = portal_detail
        self.ssid = ssid
        self.snapshot = dict(snapshot or {"state": "DEGRADED"})
        self.logs = list(logs or [])
        self.relogin_ok = relogin_ok
        self.relogin_message = relogin_message
        self.wifi_fix_ok = wifi_fix_ok
        self.wifi_fix_message = wifi_fix_message
        self.action_calls: list[str] = []
        self.tool_calls: list[str] = []

    def probe(self) -> keepalive.ProbeResult:
        self.tool_calls.append("probe")
        if self.online:
            return keepalive.ProbeResult(online=True, hits=["fake"])
        return keepalive.ProbeResult(online=False, fails={"fake": "timeout"})

    def portal_state(self) -> tuple[str, str]:
        self.tool_calls.append("portal")
        return self.portal, self.portal_detail

    def wifi_state(self) -> tuple[str | None, str]:
        self.tool_calls.append("wifi_state")
        return self.ssid, "fake wifi state"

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


def make_doctor(world: FakeWorld, cfg: dict | None = None, *,
                guard_path: str | None = None, now_fn=None) -> doctor.Doctor:
    path = os.path.join(_TMP, f"cases-{next(_SEQ)}.jsonl")
    if guard_path is None:
        guard_path = os.path.join(_TMP, f"guard-{next(_SEQ)}.json")
    kwargs = {"now_fn": now_fn} if now_fn is not None else {}
    return doctor.Doctor(
        cfg or cfg_for_test(),
        probe_fn=world.probe,
        portal_fn=world.portal_state,
        wifi_state_fn=world.wifi_state,
        snapshot_fn=world.snapshot_fn,
        log_tail_fn=world.log_tail,
        relogin_fn=world.relogin,
        wifi_fix_fn=world.wifi_fix,
        case_path=path,
        guard_path=guard_path,
        **kwargs,
    )


def run_case(world: FakeWorld, answers: dict | None = None, *, cfg: dict | None = None,
             allow: bool = True):
    doc = make_doctor(world, cfg)
    asked: list[str] = []

    def confirm(assessment: doctor.Assessment) -> bool:
        asked.append(str(assessment.action))
        return allow

    report = doc.run(answers or {}, confirm=confirm, on_event=lambda _t: None)
    return doc, report, asked


def top_code(report: dict) -> str:
    return report["assessment"]["hypotheses"][0]["code"]


# --------------------------------------------------------------------------- #
# 题面 / 输入规整
# --------------------------------------------------------------------------- #
def test_questions_and_normalize() -> None:
    print("\n== 题目与回答规整 ==")
    qs = doctor.questions(cfg_for_test())
    check("3 个按钮题", len(qs) == 3 and [q["key"] for q in qs] == ["phone", "wifi", "page"])
    check("题面带上目标 WiFi 名", "JIT-Stu" in qs[1]["text"], qs[1]["text"])
    ans = doctor.normalize_answers({"phone": "yes", "wifi": "garbage"})
    check("非法 WiFi 值归为 unknown", ans == {"phone": "yes", "wifi": "unknown", "page": "unknown"}, str(ans))
    check("空回答全 unknown", doctor.normalize_answers(None) == {
        "phone": "unknown", "wifi": "unknown", "page": "unknown"})


# --------------------------------------------------------------------------- #
# 正常路径 / 两个修复动作串起来
# --------------------------------------------------------------------------- #
def test_already_online_does_nothing() -> None:
    print("\n== 已在线：不重登、不确认 ==")
    world = FakeWorld(online=True, portal=keepalive.P_ONLINE, portal_detail="仍是登录状态",
                      snapshot={"state": "ONLINE"})
    doc = make_doctor(world)
    asked: list[str] = []
    report = doc.run({"phone": "yes", "wifi": "yes", "page": "works"},
                     confirm=lambda a: asked.append(a.action) or True)
    check("结果 resolved", report["outcome"] == doctor.OUTCOME_RESOLVED, report["outcome"])
    check("不出手动确认", asked == [], str(asked))
    check("不调用任何修复动作", world.action_calls == [], str(world.action_calls))
    check("最可能原因是 already_online", top_code(report) == "already_online", top_code(report))
    check("没有要求修复", report["repairs"] == 0)


def test_wifi_then_relogin_recovers() -> None:
    print("\n== 完整闭环：重连 WiFi → 重新登录 → 探针复查成功 ==")
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, ssid="Other-WiFi")
    asks: list[str] = []

    def confirm(a: doctor.Assessment) -> bool:
        asks.append(str(a.action))
        return True

    doc = make_doctor(world)
    report = doc.run({"phone": "yes", "wifi": "no", "page": "login"},
                     confirm=confirm, on_event=lambda _t: None)
    check("先连 WiFi，再重登（顺序）", world.action_calls == [doctor.ACTION_WIFI, doctor.ACTION_RELOGIN],
          str(world.action_calls))
    check("两次改变网络的动作都问了用户", asks == [doctor.ACTION_WIFI, doctor.ACTION_RELOGIN], str(asks))
    check("最终恢复在线", report["outcome"] == doctor.OUTCOME_RESOLVED, report["outcome"])
    check("记录了 2 个修复动作", report["repairs"] == 2, str(report["repairs"]))
    first_assess = next(x for x in report["timeline"] if x["phase"] == "assess")
    check("第一步先怀疑 WiFi", first_assess["hypotheses"][0]["code"] == "wifi_disconnected",
          first_assess["hypotheses"][0]["code"])
    # “动作之后用探针复查才算成功”：末次 assessment 的 evidence 必须来自动作之后。
    check("末次证据显示探针已通", report["assessment"]["evidence"]["probe_online"] is True)


def test_session_expired_relogin_live() -> None:
    print("\n== 认证过期：重登并复验 ==")
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, ssid="JIT-Stu")
    doc, report, asked = run_case(world, {"phone": "yes", "wifi": "yes", "page": "login"})
    check("建议并执行一次重新登录", world.action_calls == [doctor.ACTION_RELOGIN], str(world.action_calls))
    check("执行前经过确认", asked == [doctor.ACTION_RELOGIN], str(asked))
    check("最终 resolved", report["outcome"] == doctor.OUTCOME_RESOLVED, report["outcome"])
    check("首个假设是认证过期", top_code(report) == "already_online" and
          report["timeline"][1]["hypotheses"][0]["code"] == "session_expired",
          str([x.get("hypotheses", [{}])[0].get("code") for x in report["timeline"] if x["phase"] == "assess"]))
    check("report text 含重新登录/结果", "诊断报告" in report["text"] and report["summary"])


# --------------------------------------------------------------------------- #
# 不能动手 / 只能等待的情况
# --------------------------------------------------------------------------- #
def test_kicked_by_phone_waits() -> None:
    print("\n== 被手机挤下线：不抢登 ==")
    snap = {"state": "DEGRADED", "flap_hold_until": "2026-12-25 16:00:00",
            "relogins_last_hour": 3, "last_error": "刚登录就被踢"}
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, snapshot=snap)
    _doc, report, asked = run_case(world, {"phone": "yes", "wifi": "yes", "page": "login"})
    check("最像被其他设备挤下线", top_code(report) == "kicked_by_other_device", top_code(report))
    check("不重登", world.action_calls == [] and asked == [], str(world.action_calls))
    check("outcome wait", report["outcome"] == doctor.OUTCOME_WAIT, report["outcome"])
    check("建议里提到手机", "手机" in report["summary"])


def test_account_fatal_stops() -> None:
    print("\n== 密码错误：停手并引导账号设置 ==")
    snap = {"state": "PAUSED", "paused": True,
            "paused_reason": "账号问题：门户提示密码错误", "last_error": "密码错误"}
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, snapshot=snap)
    _doc, report, asked = run_case(world, {"phone": "yes", "wifi": "yes", "page": "login"})
    check("识别为账号问题", top_code(report) == "account_fatal", top_code(report))
    check("绝不调用重登", world.action_calls == [] and asked == [], str(world.action_calls))
    check("outcome open_settings", report["outcome"] == doctor.OUTCOME_OPEN_SETTINGS, report["outcome"])
    check("建议打开账号设置", "账号设置" in report["summary"])


def test_portal_online_probe_blocked_never_relogin() -> None:
    print("\n== 门户在线但探针不通：不能乱重登 ==")
    world = FakeWorld(online=False, portal=keepalive.P_ONLINE, portal_detail="仍是登录状态")
    _doc, report, asked = run_case(world, {"phone": "yes", "wifi": "yes", "page": "works"})
    check("识别为探针被拦/出口异常", top_code(report) == "portal_online_probe_blocked", top_code(report))
    check("不重登", world.action_calls == [], str(world.action_calls))
    check("outcome wait", report["outcome"] == doctor.OUTCOME_WAIT, report["outcome"])


def test_portal_unreachable_with_wifi_ok_waits() -> None:
    print("\n== 门户打不开 + WiFi 正常：不乱重登 ==")
    world = FakeWorld(online=False, portal=keepalive.P_UNREACHABLE, ssid="JIT-Stu")
    _doc, report, asked = run_case(world, {"phone": "no", "wifi": "yes", "page": "loading"})
    check("识别为门户打不开", top_code(report) == "portal_unreachable", top_code(report))
    check("不乱重登", world.action_calls == [], str(world.action_calls))
    check("outcome wait", report["outcome"] == doctor.OUTCOME_WAIT, report["outcome"])


def test_portal_unreachable_unknown_wifi_tries_wifi() -> None:
    print("\n== 门户打不开 + WiFi 不明：先试重连 WiFi ==")
    world = FakeWorld(online=False, portal=keepalive.P_UNREACHABLE, ssid=None)
    _doc, report, asked = run_case(world, {"phone": "no", "wifi": "unknown", "page": "loading"})
    check("只重连 WiFi", world.action_calls == [doctor.ACTION_WIFI], str(world.action_calls))
    check("重连后门户仍打不开则停下", report["outcome"] == doctor.OUTCOME_ESCALATE, report["outcome"])
    check("没重登", doctor.ACTION_RELOGIN not in world.action_calls)


def test_portal_unknown_escalates() -> None:
    print("\n== 门户状态说不清：不猜，转人工 ==")
    world = FakeWorld(online=False, portal=keepalive.P_UNKNOWN, portal_detail="HTTP 200 但认不出")
    _doc, report, asked = run_case(world)
    check("识别为 portal_unknown", top_code(report) == "portal_unknown", top_code(report))
    check("不执行动作", world.action_calls == [], str(world.action_calls))
    check("outcome escalate", report["outcome"] == doctor.OUTCOME_ESCALATE, report["outcome"])


# --------------------------------------------------------------------------- #
# 限流 / 配置 / 用户取消 / 失败后的停止条件
# --------------------------------------------------------------------------- #
def test_relogin_disabled_waits() -> None:
    print("\n== 配置关闭重登：不乱试 ==")
    cfg = cfg_for_test()
    cfg["keepalive"]["relogin"]["enabled"] = False
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE)
    _doc, report, _asked = run_case(world, {"phone": "yes", "wifi": "yes", "page": "login"}, cfg=cfg)
    check("不调用重登", world.action_calls == [], str(world.action_calls))
    check("outcome wait", report["outcome"] == doctor.OUTCOME_WAIT, report["outcome"])
    check("解释提到 relogin.enabled", "relogin.enabled" in report["summary"])


def test_relogin_rate_limited_waits() -> None:
    print("\n== 达每小时重登上限：等待 ==")
    snap = {"state": "DEGRADED", "relogins_last_hour": 12, "last_error": "认证失败"}
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, snapshot=snap)
    _doc, report, _asked = run_case(world, {"phone": "yes", "wifi": "yes", "page": "login"})
    check("不调用重登", world.action_calls == [], str(world.action_calls))
    check("outcome wait", report["outcome"] == doctor.OUTCOME_WAIT, report["outcome"])
    check("提示上限", "上限" in report["summary"], report["summary"])


def test_relogin_failure_escalates_once() -> None:
    print("\n== 重登失败一次后停手，不死循环 ==")
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, relogin_ok=False,
                      relogin_message="浏览器窗口没有登录成功")
    _doc, report, asked = run_case(world, {"phone": "yes", "wifi": "yes", "page": "login"})
    check("只试一次重登", world.action_calls == [doctor.ACTION_RELOGIN], str(world.action_calls))
    check("只确认一次", asked == [doctor.ACTION_RELOGIN], str(asked))
    check("outcome escalate", report["outcome"] == doctor.OUTCOME_ESCALATE, report["outcome"])
    check("不会无限循环", report["repairs"] == 1, str(report["repairs"]))


def test_user_declines_does_nothing() -> None:
    print("\n== 用户拒绝确认：不改网络 ==")
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE)
    _doc, report, asked = run_case(world, {"phone": "yes", "wifi": "yes", "page": "login"},
                                   allow=False)
    check("问了但没做", asked == [doctor.ACTION_RELOGIN] and world.action_calls == [],
          f"{asked} / {world.action_calls}")
    check("outcome cancelled", report["outcome"] == doctor.OUTCOME_CANCELLED, report["outcome"])
    check("摘要说未改动", "没有" in report["summary"] or "取消" in report["summary"], report["summary"])


def test_manual_pause_waits() -> None:
    print("\n== 手动暂停保活：先恢复保活 ==")
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE,
                      snapshot={"state": "PAUSED", "paused": True, "paused_reason": "手动暂停 30 分钟"})
    _doc, report, asked = run_case(world)
    check("识别为保活暂停", top_code(report) == "keepalive_paused", top_code(report))
    check("不乱动", world.action_calls == [], str(world.action_calls))
    check("outcome wait", report["outcome"] == doctor.OUTCOME_WAIT, report["outcome"])


def test_live_wifi_beats_user_answer() -> None:
    print("\n== 现场证据优先：用户说没连但现场连着 ==")
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, ssid="JIT-Stu")
    _doc, report, asked = run_case(world, {"phone": "yes", "wifi": "no", "page": "login"})
    check("不因误报先重连 WiFi", doctor.ACTION_WIFI not in world.action_calls, str(world.action_calls))
    check("直接重登", world.action_calls == [doctor.ACTION_RELOGIN], str(world.action_calls))
    check("最终 resolved", report["outcome"] == doctor.OUTCOME_RESOLVED, report["outcome"])


def test_wifi_fix_failure_escalates() -> None:
    print("\n== 重连 WiFi 失败：停手 ==")
    world = FakeWorld(online=False, portal=keepalive.P_UNREACHABLE, ssid=None,
                      wifi_fix_ok=False, wifi_fix_message="找不到 JIT-Stu")
    _doc, report, asked = run_case(world, {"phone": "no", "wifi": "no", "page": "loading"})
    check("只试一次 WiFi 重连", world.action_calls == [doctor.ACTION_WIFI], str(world.action_calls))
    check("outcome escalate", report["outcome"] == doctor.OUTCOME_ESCALATE, report["outcome"])
    check("不重登", doctor.ACTION_RELOGIN not in world.action_calls)


# --------------------------------------------------------------------------- #
# 隐私 / 病历 / 导出
# --------------------------------------------------------------------------- #
def test_report_redacts_credentials_and_saves_case() -> None:
    print("\n== 病历落盘；导出报告不含账号/密码 ==")
    cfg = cfg_for_test()
    secret = 'hunter2-"\\密码'
    cfg["account"].update(username="20269999", password=secret)
    snap = {"state": "PAUSED", "paused": True,
            "paused_reason": f"账号问题：账号 20269999 密码 {secret} 错误",
            "last_error": f"密码 {secret} 错误"}
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, snapshot=snap)
    _doc, report, _asked = run_case(world, {"phone": "yes", "wifi": "yes", "page": "login"}, cfg=cfg)
    check("最像账号问题", top_code(report) == "account_fatal", top_code(report))
    exported = _doc.export_report(report, folder=_TMP)
    text = open(exported, "r", encoding="utf-8").read()
    incident = open(_doc.case_path, "r", encoding="utf-8").read()
    check("导出报告存在且含标题", "校园网医生" in text)
    escaped = json.dumps(secret, ensure_ascii=False)[1:-1]
    check("导出报告不含密码(含引号/反斜杠)或学号",
          secret not in text and escaped not in text and "20269999" not in text)
    check("病历也不含转义后的密码或学号",
          secret not in incident and escaped not in incident and "20269999" not in incident)
    check("病历 JSON 可解析", isinstance(json.loads(incident.strip().splitlines()[-1]), dict))
    check("报告给出结果分类", report["outcome"] == doctor.OUTCOME_OPEN_SETTINGS)


def test_log_flags_are_detected() -> None:
    print("\n== 最近日志的“刚登录就被踢”能补进证据 ==")
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE,
                      logs=["连续 3 次刚登录就被踢下线，疑似被其他设备抢占同一账号；退避 30 分钟"])
    doc = make_doctor(world)
    assessment = doc.assess({"phone": "yes", "wifi": "yes", "page": "login"})
    check("日志线索识别为 flap", "flap" in assessment.evidence.log_flags,
          str(assessment.evidence.log_flags))
    check("仍建议重登（没有 flap_hold 字段时不乱判被挤）",
          assessment.action == doctor.ACTION_RELOGIN, str(assessment.action))


def test_cli_flags_and_console_answers() -> None:
    print("\n== CLI 入口 / 控制台选项 ==")
    args = main_mod.parse_args(["--doctor", "--console"])
    check("--doctor 与 --console 可解析", args.doctor and args.console)
    with patch("builtins.input", side_effect=["1", "2", "2"]):
        answers = doctor_ui._ask_console(cfg_for_test())
    check("控制台按编号回填选项", answers == {"phone": "yes", "wifi": "no", "page": "loading"},
          str(answers))

    called: dict[str, object] = {}
    original = main_mod.doctor_ui.run_doctor

    def fake_run(cfg_path=None, *, force_console=False):
        called["v"] = (cfg_path, force_console)
        return 0

    main_mod.doctor_ui.run_doctor = fake_run
    try:
        rc = main_mod.main(["--doctor", "--console", "--config", "x.json"])
    finally:
        main_mod.doctor_ui.run_doctor = original
    check("main 把 --doctor 交给医生入口", rc == 0 and called.get("v") == ("x.json", True),
          str(called))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_e2e_mock_portal_http_login() -> None:
    print("\n== 端到端（本地 mock 门户）：诊断 → 确认 → 真实 HTTP 登录 → 复验 ==")
    port = _free_port()
    mock = os.path.join(HERE, "mock_portal.py")
    proc = subprocess.Popen(
        [sys.executable, mock, "drcom", str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            check("mock 门户启动", False, "10 秒内没起来")
            return

        cfg = cfg_for_test()
        cfg["portal"]["url"] = f"http://127.0.0.1:{port}/"
        cfg["portal"]["timeout"] = 3
        cfg["portal"]["probe_timeout"] = 2
        cfg["keepalive"]["probes"] = [
            {"url": f"http://127.0.0.1:{port}/generate_204", "expect": "204"},
        ]
        cfg["keepalive"]["relogin"].update({"engine": "http", "verify_timeout": 8})
        doc = doctor.Doctor(
            cfg,
            wifi_state_fn=lambda: ("JIT-Stu", "fake"),
            snapshot_fn=lambda: {"state": "DEGRADED", "relogins_last_hour": 0},
            log_tail_fn=lambda: [],
            case_path=os.path.join(_TMP, f"cases-{next(_SEQ)}.jsonl"),
            guard_path=os.path.join(_TMP, f"guard-{next(_SEQ)}.json"),
        )
        report = doc.run({"phone": "yes", "wifi": "yes", "page": "login"},
                         confirm=lambda _a: True, on_event=lambda _t: None)
        check("通过默认 HTTP 登录路径真的登上了", report["outcome"] == doctor.OUTCOME_RESOLVED,
              report["outcome"])
        check("只做了一次重登并经过确认", report["attempted_actions"] == [doctor.ACTION_RELOGIN],
              str(report["attempted_actions"]))
        check("末次复验的探针已通", report["assessment"]["evidence"]["probe_online"] is True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_network_recovers_during_confirmation() -> None:
    print("\n== 确认期间网络恢复：不再执行旧动作 ==")
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, ssid="JIT-Stu")
    asked: list[str] = []

    def confirm(a: doctor.Assessment) -> bool:
        asked.append(str(a.action))
        world.online = True
        world.portal = keepalive.P_ONLINE
        world.portal_detail = "刚刚恢复在线"
        return True

    doc = make_doctor(world)
    report = doc.run({"phone": "yes", "wifi": "yes", "page": "login"},
                     confirm=confirm, on_event=lambda _t: None)
    check("只问过一次确认", asked == [doctor.ACTION_RELOGIN], str(asked))
    check("确认后复查发现已恢复，没执行重登", world.action_calls == [], str(world.action_calls))
    check("结果按已恢复处理", report["outcome"] == doctor.OUTCOME_RESOLVED, report["outcome"])
    check("没算修复次数", report["repairs"] == 0, str(report["repairs"]))


def test_attempt_guard_persists_across_runs() -> None:
    print("\n== 医生自己的重登次数会跨窗口累计，不绕过每小时上限 ==")
    guard = os.path.join(_TMP, f"guard-{next(_SEQ)}.json")
    cfg = cfg_for_test()
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE,
                      snapshot={"state": "DEGRADED", "relogins_last_hour": 11})
    doc1 = make_doctor(world, cfg, guard_path=guard)
    report1 = doc1.run({"phone": "yes", "wifi": "yes", "page": "login"},
                       confirm=lambda _a: True, on_event=lambda _t: None)
    check("第一次医生重登成功", report1["outcome"] == doctor.OUTCOME_RESOLVED
          and world.action_calls == [doctor.ACTION_RELOGIN], report1["outcome"])
    data = {}
    if os.path.exists(guard):
        data = json.loads(open(guard, "r", encoding="utf-8").read())
    check("医生把重登写进自己的账本", len(data.get("relogin_times") or []) == 1, str(data))

    world.action_calls.clear()
    world.online = False
    world.portal = keepalive.P_OFFLINE
    world.portal_detail = "登录页"
    doc2 = make_doctor(world, cfg, guard_path=guard)
    report2 = doc2.run({"phone": "yes", "wifi": "yes", "page": "login"},
                       confirm=lambda _a: True, on_event=lambda _t: None)
    check("第二次被上限拦住", world.action_calls == [], str(world.action_calls))
    check("第二次返回 wait 并提到上限", report2["outcome"] == doctor.OUTCOME_WAIT
          and "上限" in report2["summary"], report2["outcome"])


def test_fatal_login_result_persists_stop() -> None:
    print("\n== 医生重登撞到致命错误：下一轮直接停手 ==")
    guard = os.path.join(_TMP, f"guard-{next(_SEQ)}.json")
    cfg = cfg_for_test()
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, relogin_ok=False,
                      relogin_message="门户提示密码错误（账号/密码问题）")
    doc1 = make_doctor(world, cfg, guard_path=guard)
    report1 = doc1.run({"phone": "yes", "wifi": "yes", "page": "login"},
                       confirm=lambda _a: True, on_event=lambda _t: None)
    check("只执行一次重登", world.action_calls == [doctor.ACTION_RELOGIN], str(world.action_calls))
    check("第一次后转账号设置", report1["outcome"] == doctor.OUTCOME_OPEN_SETTINGS, report1["outcome"])
    world.action_calls.clear()
    doc2 = make_doctor(world, cfg, guard_path=guard)
    report2 = doc2.run({"phone": "yes", "wifi": "yes", "page": "login"},
                       confirm=lambda _a: True, on_event=lambda _t: None)
    check("下一轮不再重登", world.action_calls == [], str(world.action_calls))
    check("下一轮仍提示账号设置", report2["outcome"] == doctor.OUTCOME_OPEN_SETTINGS,
          report2["outcome"])
    # 用户改了账号/密码后，医生自己的停手应该解除，允许按新密码重试一次。
    cfg["account"]["password"] = "a-new-password"
    doc3 = make_doctor(world, cfg, guard_path=guard)
    report3 = doc3.run({"phone": "yes", "wifi": "yes", "page": "login"},
                       confirm=lambda _a: True, on_event=lambda _t: None)
    check("改账号后解除医生停手", world.action_calls == [doctor.ACTION_RELOGIN],
          str(world.action_calls))
    check("按新配置重试后仍提示账号设置", report3["outcome"] == doctor.OUTCOME_OPEN_SETTINGS,
          report3["outcome"])


def test_stale_snapshot_is_ignored_but_fresh_is_respected() -> None:
    print("\n== 旧状态文件不当作现状；活跃保活的新鲜暂停状态仍尊重 ==")
    old_snap = {"state": "PAUSED", "paused": True, "paused_reason": "手动暂停 30 分钟",
                "pid": os.getpid(), "updated_at": "2000-01-01 00:00:00"}
    world_old = FakeWorld(online=False, portal=keepalive.P_OFFLINE, snapshot=old_snap)
    a1 = make_doctor(world_old).assess({"phone": "yes", "wifi": "yes", "page": "login"})
    check("旧快照被忽略", a1.evidence.snapshot_stale is True, str(a1.evidence.snapshot_stale))
    check("忽略旧暂停后仍能给出重登建议", a1.action == doctor.ACTION_RELOGIN, str(a1.action))

    fresh_snap = dict(old_snap, updated_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    world_fresh = FakeWorld(online=False, portal=keepalive.P_OFFLINE, snapshot=fresh_snap)
    a2 = make_doctor(world_fresh).assess({"phone": "yes", "wifi": "yes", "page": "login"})
    check("新鲜快照不被标旧", a2.evidence.snapshot_stale is False)
    check("活跃保活的手动暂停被尊重",
          a2.outcome == doctor.OUTCOME_WAIT and a2.hypotheses[0].code == "keepalive_paused",
          a2.hypotheses[0].code if a2.hypotheses else "")


def test_max_repair_actions_cap() -> None:
    print("\n== 达到允许的修复动作上限就停 ==")
    cfg = cfg_for_test()
    cfg["doctor"]["max_repair_actions"] = 1
    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, ssid="Other-WiFi")
    doc = make_doctor(world, cfg)
    report = doc.run({"phone": "yes", "wifi": "no", "page": "login"},
                     confirm=lambda _a: True, on_event=lambda _t: None)
    check("只执行一次改变网络的动作", world.action_calls == [doctor.ACTION_WIFI],
          str(world.action_calls))
    check("没有接着重登，停手上报", report["outcome"] == doctor.OUTCOME_ESCALATE
          and report["repairs"] == 1, report["outcome"])


def test_time_budget_stops_before_confirmation() -> None:
    print("\n== 时间预算用完：不弹确认、不执行 ==")
    cfg = cfg_for_test()
    cfg["doctor"]["time_budget_seconds"] = 10
    base = 1_700_000_000.0
    tick = {"n": 0}

    def fast_clock() -> float:
        tick["n"] += 100
        return base + tick["n"]

    world = FakeWorld(online=False, portal=keepalive.P_OFFLINE, ssid="JIT-Stu")
    doc = make_doctor(world, cfg, now_fn=fast_clock)
    asked: list[str] = []

    def confirm(a: doctor.Assessment) -> bool:
        asked.append(str(a.action))
        return True

    report = doc.run({"phone": "yes", "wifi": "yes", "page": "login"},
                     confirm=confirm, on_event=lambda _t: None)
    check("超时前没弹确认", asked == [], str(asked))
    check("返回 timeout 且没执行动作", report["outcome"] == doctor.OUTCOME_TIMEOUT
          and world.action_calls == [], report["outcome"])


def test_tray_passes_custom_config_to_doctor() -> None:
    print("\n== 托盘打开医生时带上自定义配置路径 ==")
    from jitauth import tray as tray_mod

    class QuietLog:
        def debug(self, *a, **k):
            pass

        info = warning = error = exception = debug

    fake = object.__new__(tray_mod.TrayApp)
    fake.app_dir = r"D:\code\campus-net-autologin"
    fake.config_path = r"C:\custom\my-config.json"
    fake.logger = QuietLog()
    captured: dict = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return object()

    with patch("subprocess.Popen", side_effect=fake_popen):
        fake._open_doctor()
    cmd = captured.get("cmd") or []
    check("托盘命令里有 --doctor 和 --config",
          "--doctor" in cmd and "--config" in cmd
          and cmd[cmd.index("--config") + 1] == fake.config_path, str(cmd))


TESTS = [
    test_questions_and_normalize,
    test_already_online_does_nothing,
    test_wifi_then_relogin_recovers,
    test_session_expired_relogin_live,
    test_kicked_by_phone_waits,
    test_account_fatal_stops,
    test_portal_online_probe_blocked_never_relogin,
    test_portal_unreachable_with_wifi_ok_waits,
    test_portal_unreachable_unknown_wifi_tries_wifi,
    test_portal_unknown_escalates,
    test_relogin_disabled_waits,
    test_relogin_rate_limited_waits,
    test_relogin_failure_escalates_once,
    test_user_declines_does_nothing,
    test_manual_pause_waits,
    test_live_wifi_beats_user_answer,
    test_wifi_fix_failure_escalates,
    test_report_redacts_credentials_and_saves_case,
    test_log_flags_are_detected,
    test_cli_flags_and_console_answers,
    test_e2e_mock_portal_http_login,
    test_network_recovers_during_confirmation,
    test_attempt_guard_persists_across_runs,
    test_fatal_login_result_persists_stop,
    test_stale_snapshot_is_ignored_but_fresh_is_respected,
    test_max_repair_actions_cap,
    test_time_budget_stops_before_confirmation,
    test_tray_passes_custom_config_to_doctor,
]


def main() -> int:
    print("校园网医生（规则型诊断 Agent）离线测试")
    for fn in TESTS:
        try:
            fn()
        except AssertionError as exc:
            print(f"  (此组提前结束) {exc}")
    print("\n" + ("全部通过" if not FAILURES else f"失败 {len(FAILURES)} 项"))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())
