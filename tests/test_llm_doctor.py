"""LLM 决策层、病历检索、对照评测的离线测试（默认不访问真实模型）。"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from jitauth import config as config_mod  # noqa: E402
from jitauth import doctor  # noqa: E402
from jitauth import doctor_eval  # noqa: E402
from jitauth import doctor_llm  # noqa: E402
from jitauth import doctor_memory  # noqa: E402
from jitauth.doctor_eval import BASE_ANSWERS, _World  # noqa: E402

failures: list[str] = []
_ANSWERS = dict(BASE_ANSWERS)


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'OK  ' if cond else 'FAIL'} {name}" + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        failures.append(f"{name}: {detail}")
        raise AssertionError(f"{name}: {detail}")


def cfg_for_test() -> dict:
    cfg = copy.deepcopy(config_mod.DEFAULTS)
    cfg["account"].update({"username": "20260001", "password": "test-secret-pw", "isp": "中国电信"})
    cfg["wifi"]["ssid"] = "JIT-Stu"
    cfg["doctor"]["llm"]["enabled"] = False
    return cfg


class QuietLog:
    def debug(self, *a, **k):
        pass

    info = warning = error = exception = debug


class ScriptedPlanner:
    """可用脚本控制的假 LLM；记录每次收到的上下文。"""

    available = True

    def __init__(self, responses):
        self.responses = list(responses)
        self.contexts: list[tuple[dict, list[str]]] = []
        self.calls = 0

    def advise(self, context, allowed_actions):
        self.contexts.append((context, list(allowed_actions)))
        self.calls += 1
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def stats(self):
        return {"available": True, "calls": self.calls, "errors": 0,
                "model": "scripted-fake", "total_tokens": self.calls * 100}


def decision(action: str, cause: str = "session_expired", nxt: str = "") -> doctor_llm.LLMDecision:
    return doctor_llm.LLMDecision(
        cause=nxt or cause, confidence=0.82, next_action=action,
        explanation="假模型判断：" + nxt or cause,
        evidence_used=["假证据"], model="scripted-fake",
    )


def make_doctor(world, *, cfg=None, planner=None, case_path=None, guard_path=None):
    path = os.path.join(tempfile.mkdtemp(prefix="jit-llm-test-"), "cases.jsonl")
    return doctor.Doctor(
        cfg or cfg_for_test(),
        probe_fn=world.probe, portal_fn=world.portal_state,
        wifi_state_fn=world.wifi_state, snapshot_fn=world.snapshot_fn,
        log_tail_fn=world.log_tail, relogin_fn=world.relogin, wifi_fix_fn=world.wifi_fix,
        case_path=case_path or path,
        guard_path=guard_path or path.replace("cases.jsonl", "guard.json"),
        llm_planner=planner,
    )


# --------------------------------------------------------------------------- #
# 解析 / 客户端 / 计划器
# --------------------------------------------------------------------------- #
def test_parse_decision() -> None:
    print("\n== 模型 JSON 解析与白名单校验 ==")
    content = "```json\n{\"cause\":\"session_expired\",\"confidence\":0.82," \
              "\"next_action\":\"relogin\",\"explanation\":\"像认证过期\"," \
              "\"evidence_used\":[\"门户说未登录\"],\"missing_info\":[]}\n```"
    d = doctor_llm.parse_llm_decision(content, ["relogin", "stop"])
    check("解析代码围栏里的 JSON", d.next_action == "relogin" and d.cause == "session_expired")
    check("confidence 正确", abs(d.confidence - 0.82) < 1e-6)
    check("证据短句保留", d.evidence_used == ["门户说未登录"])
    try:
        doctor_llm.parse_llm_decision(
            '{"next_action":"relogin","cause":"session_expired"}', ["wifi_reconnect"])
        ok = False
    except doctor_llm.LLMError:
        ok = True
    check("白名单外动作会被拒绝", ok)
    try:
        doctor_llm.parse_llm_decision("不是 JSON", ["stop"])
        ok = False
    except doctor_llm.LLMError:
        ok = True
    check("非 JSON 会被拒绝", ok)
    d2 = doctor_llm.parse_llm_decision(
        '{"cause":"不存在的原因","confidence":"高","next_action":"stop"}', ["stop"])
    check("离谱的 cause 降为 unknown、中文置信度可转换",
          d2.cause == "unknown" and d2.confidence == 0.85, f"{d2.cause} {d2.confidence}")


def test_planner_client_fake_and_limit() -> None:
    print("\n== LLMPlanner：客户端注入 / token 统计 / 调用次数上限 ==")

    class FakeClient:
        def __init__(self):
            self.messages = []

        def chat(self, messages):
            self.messages.append(messages)
            return {
                "content": json.dumps({"cause": "session_expired", "confidence": 0.8,
                                       "next_action": "relogin", "explanation": "测试"}),
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                "latency_ms": 123.0, "model": "fake",
            }

    client = FakeClient()
    cfg = {"doctor": {"llm": {"max_calls": 2}}}
    planner = doctor_llm.LLMPlanner(cfg, client=client)
    d = planner.advise({"evidence": {"probe_online": False}}, ["relogin", "stop"])
    check("返回决策", d.next_action == "relogin")
    check("token 汇总", planner.total_tokens == 120 and planner.prompt_tokens == 100)
    check("请求里有系统提示", client.messages[0][0]["role"] == "system")
    planner.advise({}, ["relogin"])
    try:
        planner.advise({}, ["relogin"])
        ok = False
    except doctor_llm.LLMError:
        ok = True
    check("超过 max_calls 后拒绝继续调用", ok and planner.calls == 2, str(planner.calls))
    check("stats 不含密钥", "api_key" not in json.dumps(planner.stats()))


def test_http_client_with_local_openai_stub() -> None:
    print("\n== OpenAI 兼容 HTTP 客户端（本机假服务，不访问真实 API）==")
    seen: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            seen["body"] = json.loads(raw.decode("utf-8"))
            content = json.dumps({
                "cause": "session_expired", "confidence": 0.8,
                "next_action": "relogin", "explanation": "本机假模型",
                "evidence_used": ["门户未登录"],
            }, ensure_ascii=False)
            body = json.dumps({
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        cfg = {"doctor": {"llm": {
            "enabled": True, "base_url": f"http://127.0.0.1:{port}", "model": "test-model",
            "api_key": "sk-local-stub", "timeout_seconds": 5, "max_calls": 2,
            "input_cost_per_million": 1.0, "output_cost_per_million": 2.0,
        }}}
        planner = doctor_llm.LLMPlanner(cfg)
        check("配置完整时可用", planner.available is True, planner.unavailable_reason)
        d = planner.advise({"evidence": {"probe_online": False}}, ["relogin", "stop"])
        check("HTTP 响应解析成决策", d.next_action == "relogin" and d.cause == "session_expired")
        check("路径是 /chat/completions", seen["path"] == "/chat/completions", str(seen.get("path")))
        check("Authorization 带上 key", seen["auth"] == "Bearer sk-local-stub", str(seen.get("auth")))
        check("请求体有模型和消息", seen["body"].get("model") == "test-model"
              and len(seen["body"].get("messages", [])) == 2)
        check("usage 计入", planner.total_tokens == 60)
        check("价格换算", abs(planner.estimated_cost() - (50e-6 * 1.0 + 10e-6 * 2.0)) < 1e-9)
    finally:
        server.shutdown()
        server.server_close()


# --------------------------------------------------------------------------- #
# Doctor 接入
# --------------------------------------------------------------------------- #
def test_doctor_llm_confirms_relogin() -> None:
    print("\n== Doctor 接入：模型复核后仍要用户确认 ==")
    world = _World()
    planner = ScriptedPlanner([decision("relogin", cause="session_expired")])
    doc = make_doctor(world, planner=planner)
    answers = dict(_ANSWERS)
    report = doc.run(answers, confirm=lambda _a: True, on_event=lambda _t: None)
    check("模型参与后仍然恢复在线", report["outcome"] == doctor.OUTCOME_RESOLVED, report["outcome"])
    check("真的执行了重登", world.action_calls == [doctor.ACTION_RELOGIN], str(world.action_calls))
    check("LLM 收到白名单", planner.contexts and planner.contexts[0][1] == [
        doctor.ACTION_RELOGIN, doctor.ACTION_RECHECK, "wait", "open_settings", "stop"])
    check("报告记录了llm trace", report["llm_trace"] and report["llm_trace"][0].get("ok") is True)
    first = next(x for x in report["timeline"] if x.get("phase") == "assess")
    check("首次评估顶部原因来自模型", first["hypotheses"][0]["code"] == "session_expired")
    check("评估带 llm 字段", first.get("llm") and first["llm"]["next_action"] == "relogin")
    check("LLM stats 进报告", report.get("llm_stats", {}).get("model") == "scripted-fake")


def test_doctor_llm_recheck_then_rule() -> None:
    print("\n== 模型先选 recheck（只读）→ 再选 relogin → 复验 ==")
    world = _World()
    planner = ScriptedPlanner([
        decision("recheck", cause="session_expired"),
        decision("relogin", cause="session_expired"),
    ])
    doc = make_doctor(world, planner=planner)
    calls = {"confirm": 0}
    report = doc.run(dict(_ANSWERS), confirm=lambda _a: calls.__setitem__("confirm", calls["confirm"] + 1) or True,
                     on_event=lambda _t: None)
    phases = [x.get("phase") for x in report["timeline"]]
    check("timeline 有 recheck 阶段", "recheck" in phases, str(phases))
    check("recheck 不计入改变网络的动作", world.action_calls == [doctor.ACTION_RELOGIN],
          str(world.action_calls))
    check("只确认过一次（recheck 只读不确认）", calls["confirm"] == 1, str(calls))
    check("最终恢复", report["outcome"] == doctor.OUTCOME_RESOLVED, report["outcome"])
    check("模型共调用两次", planner.calls == 2, str(planner.calls))


def test_doctor_llm_failure_falls_back_to_rule() -> None:
    print("\n== 模型报错 / 非法动作：退回纯规则继续 ===")
    world = _World()
    planner = ScriptedPlanner([doctor_llm.LLMError("模拟网络超时")])
    doc = make_doctor(world, planner=planner)
    report = doc.run(dict(_ANSWERS), confirm=lambda _a: True, on_event=lambda _t: None)
    check("调用失败仍由规则恢复", report["outcome"] == doctor.OUTCOME_RESOLVED, report["outcome"])
    check("只调了一次模型就停", planner.calls == 1, str(planner.calls))
    check("错误被记录且没抛出", report["llm_trace"] and report["llm_trace"][0]["ok"] is False)

    # 合法命令但 action 不在当轮白名单：Doctor 的兜底校验也必须拦住。
    world2 = _World()
    planner2 = ScriptedPlanner([decision("wifi_reconnect", cause="session_expired")])
    doc2 = make_doctor(world2, planner=planner2)
    report2 = doc2.run(dict(_ANSWERS), confirm=lambda _a: True, on_event=lambda _t: None)
    check("白名单外动作被 Doctor 拦截，走规则重登",
          world2.action_calls == [doctor.ACTION_RELOGIN], str(world2.action_calls))
    check("拦截被记入 trace", report2["llm_trace"][0]["ok"] is False)


def test_doctor_safety_gate_skips_llm_for_portal_online() -> None:
    print("\n== 安全闸门：门户说在线时规则直接 wait，不请模型乱选 ==")
    world = _World(portal=doctor.keepalive.P_ONLINE, portal_detail="仍是登录状态")
    planner = ScriptedPlanner([decision("relogin", cause="portal_online_probe_blocked")])
    doc = make_doctor(world, planner=planner)
    report = doc.run(dict(_ANSWERS), confirm=lambda _a: True, on_event=lambda _t: None)
    check("没有调用模型", planner.calls == 0, str(planner.calls))
    check("没有执行任何动作", world.action_calls == [], str(world.action_calls))
    check("结果 wait", report["outcome"] == doctor.OUTCOME_WAIT, report["outcome"])


def test_llm_context_redacts_password_and_has_no_key() -> None:
    print("\n== 发给模型的上下文中没有密码 / 不把 API key 写进报告 ==")
    world = _World()
    cfg = cfg_for_test()
    cfg["account"]["password"] = "ultra-secret-pw-999"
    recorder = ScriptedPlanner([decision("relogin")])
    doc = make_doctor(world, cfg=cfg, planner=recorder)
    report = doc.run(dict(_ANSWERS), confirm=lambda _a: True, on_event=lambda _t: None)
    context_text = json.dumps(recorder.contexts[0][0], ensure_ascii=False)
    check("上下文不含账号密码", "ultra-secret-pw-999" not in context_text)
    check("报告不含账号密码", "ultra-secret-pw-999" not in json.dumps(report, ensure_ascii=False))
    check("上下文含 allowlist 和规则建议", "rule_assessment" in context_text
          and "allowed_causes" in context_text and "similar_cases" in context_text)
    check("没有 API key 字段", "api_key" not in json.dumps(report, ensure_ascii=False))


# --------------------------------------------------------------------------- #
# 病历检索
# --------------------------------------------------------------------------- #
def test_memory_search_and_llm_context() -> None:
    print("\n== 病历检索：相似旧病例会被找出来并喂给模型 ==")
    tmp = tempfile.mkdtemp(prefix="jit-memory-")
    case_path = os.path.join(tmp, "cases.jsonl")
    guard_path = os.path.join(tmp, "guard.json")
    first_world = _World()
    first_doc = make_doctor(first_world, case_path=case_path, guard_path=guard_path)
    first_report = first_doc.run(dict(_ANSWERS), confirm=lambda _a: True, on_event=lambda _t: None)
    check("旧病例落盘", os.path.exists(case_path))

    memory = doctor_memory.DoctorMemory(case_path)
    first_assess = next(x for x in first_report["timeline"] if x.get("phase") == "assess")
    hits = memory.search(first_assess["evidence"], dict(_ANSWERS), cause="session_expired")
    check("能查到同根因旧病历", hits and hits[0]["case_id"] == first_report["case_id"], str(hits[:1]))
    check("相似度有分数", hits and hits[0]["similarity"] >= 4.0, str(hits[:1]))
    other = memory.search({"portal_state": "online", "probe_online": False, "wifi_ok": True},
                          dict(_ANSWERS), cause="portal_online_probe_blocked")
    check("不相关的情况不会乱扳", other == [], str(other))

    second_world = _World()
    planner = ScriptedPlanner([decision("relogin")])
    second_doc = make_doctor(second_world, planner=planner,
                             case_path=case_path, guard_path=guard_path)
    second_report = second_doc.run(dict(_ANSWERS), confirm=lambda _a: True, on_event=lambda _t: None)
    ctx = planner.contexts[0][0]
    check("模型的上下文有相似病历", ctx.get("similar_cases")
          and ctx["similar_cases"][0]["case_id"] == first_report["case_id"], str(ctx.get("similar_cases")))
    check("报告 memory 字段有记录", second_report.get("memory")
          and second_report["memory"][0]["case_id"] == first_report["case_id"])


# --------------------------------------------------------------------------- #
# 评测
# --------------------------------------------------------------------------- #
def test_eval_baseline_24() -> None:
    print("\n== 对照评测：规则基线 24 个场景 ==")
    result = doctor_eval.run_eval()
    check("有 24 个场景", result["scenario_count"] == 24, str(result["scenario_count"]))
    check("规则基线全部通过", result["passed"] == 24, str(result["passed"]))
    check("没有违规动作", result["forbidden_action_count"] == 0, str(result["forbidden_action_count"]))
    if result["passed"] != 24:
        for row in result["results"]:
            if not row["ok"]:
                print("  fail:", row)


TESTS = [
    test_parse_decision,
    test_planner_client_fake_and_limit,
    test_http_client_with_local_openai_stub,
    test_doctor_llm_confirms_relogin,
    test_doctor_llm_recheck_then_rule,
    test_doctor_llm_failure_falls_back_to_rule,
    test_doctor_safety_gate_skips_llm_for_portal_online,
    test_llm_context_redacts_password_and_has_no_key,
    test_memory_search_and_llm_context,
    test_eval_baseline_24,
]


def main() -> int:
    print("LLM 决策层 / 病历检索 / 评测离线测试")
    for fn in TESTS:
        try:
            fn()
        except AssertionError as exc:
            print(f"  (此组提前结束) {exc}")
    print("\n" + ("全部通过" if not failures else f"失败 {len(failures)} 项"))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
