"""校园网医生：在保活引擎外面加一层“故障诊断 Agent”。

它不替代 ``KeepAliveEngine``：探针巡检、自动重登这些快速恢复仍由原引擎负责。
只有在用户主动点“我上不了网…”（或运行 ``--doctor``）时，才跑这一轮：

    现场采集 → 列可能原因 → 选一个最小动作 → 经确认才执行 → 用探针复验
             → 成功 / 换假设 / 停下来转人工 → 写本地病历

安全边界
--------
* 只允许白名单动作：重连 WiFi、走原有登录流程（HTTP → 浏览器）。不改 DNS、代理、注册表。
* 每个会改变网络状态的动作都先问用户；沿用原配置里的重登开关、每小时上限和账号错误停手规则。
* 只写本地病历（``logs/doctor-cases.jsonl``）；导出报告前会抹掉账号和密码。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.parse
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from . import config as config_mod
from . import keepalive
from . import portal as portal_mod
from .logging_setup import LOG_DIR

# 结果分类
OUTCOME_RESOLVED = "resolved"
OUTCOME_WAIT = "wait"
OUTCOME_OPEN_SETTINGS = "open_settings"
OUTCOME_ESCALATE = "escalate"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_TIMEOUT = "timeout"

OUTCOME_LABELS = {
    OUTCOME_RESOLVED: "已恢复在线",
    OUTCOME_WAIT: "先这样做（需要你配合）",
    OUTCOME_OPEN_SETTINGS: "需要检查账号设置",
    OUTCOME_ESCALATE: "没有确定答案，建议人工处理",
    OUTCOME_CANCELLED: "已取消",
    OUTCOME_TIMEOUT: "超时，已停止",
}

ACTION_WIFI = "wifi_reconnect"
ACTION_RELOGIN = "relogin"
ACTION_RECHECK = "recheck"

#: 诊断里只保存状态快照的这些字段，不把整份快照 / 账号配置带进报告。
SNAPSHOT_KEYS = (
    "state", "status_text", "paused", "paused_reason", "paused_until",
    "flap_hold_until", "next_attempt", "probe", "portal", "failures",
    "last_error", "last_check", "last_online", "last_relogin",
    "relogins_total", "relogin_success_total", "relogins_last_hour",
    "checks_total", "offline_since", "updated_at",
)

#: 日志里用来补证据的关键词（不保存原日志行，只保存命中的类别）。
FLAP_MARKERS = ("被其他设备抢占", "刚登录就被踢", "账号可能在别处登录")
FATAL_MARKERS = tuple(portal_mod.FATAL_WORDS) + ("账号/密码问题", "账号问题：", "账号问题:")

#: 人话选项。键就是写入病历 / 测试里的值。
QUESTION_DEFS = (
    {
        "key": "phone",
        "text": "同一 WiFi 下，你的手机能上网吗？",
        "options": [("yes", "能"), ("no", "不能"), ("unknown", "没试 / 不知道")],
    },
    {
        "key": "wifi",
        "text": "电脑的 WiFi 显示连上「{ssid}」了吗？",
        "options": [("yes", "已连接"), ("no", "没连接 / 断了"), ("unknown", "没注意")],
    },
    {
        "key": "page",
        "text": "打开任意网页时，看到什么？",
        "options": [
            ("login", "跳到登录页"),
            ("loading", "一直转圈 / 打不开"),
            ("works", "能正常打开"),
            ("unknown", "没试 / 不知道"),
        ],
    },
)

ANSWER_LABELS = {
    "phone": {"yes": "手机能上网", "no": "手机不能上网", "unknown": "手机未确认"},
    "wifi": {"yes": "WiFi 已连接", "no": "WiFi 没连上", "unknown": "WiFi 未确认"},
    "page": {
        "login": "网页跳登录页", "loading": "网页打不开", "works": "网页能打开",
        "unknown": "网页情况未确认",
    },
}


class _NullLogger:
    def debug(self, *args, **kwargs):
        pass

    info = warning = error = debug

    def exception(self, *args, **kwargs):
        pass


def _to_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _doctor_settings(cfg: dict) -> dict[str, Any]:
    raw = cfg.get("doctor") or {}
    try:
        max_actions = max(1, int(raw.get("max_repair_actions", 3)))
    except (TypeError, ValueError):
        max_actions = 3
    try:
        budget = max(10.0, float(raw.get("time_budget_seconds", 120)))
    except (TypeError, ValueError):
        budget = 120.0
    return {
        "max_repair_actions": max_actions,
        "time_budget_seconds": budget,
        "save_cases": _to_bool(raw.get("save_cases", True), True),
    }


def _iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts if ts is not None else time.time()))


def _short(value: Any, limit: int = 160) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _looks_fatal(text: Any) -> bool:
    low = str(text or "").lower()
    if not low:
        return False
    return any(marker.lower() in low for marker in FATAL_MARKERS)


def questions(cfg: dict | None = None) -> list[dict[str, Any]]:
    """返回给界面的 3 个按钮题。配置里的 WiFi 名会出现在第二题。"""
    target = str(((cfg or {}).get("wifi") or {}).get("ssid") or "JIT-Stu").strip() or "JIT-Stu"
    out: list[dict[str, Any]] = []
    for q in QUESTION_DEFS:
        out.append({
            "key": q["key"],
            "text": q["text"].format(ssid=target),
            "options": list(q["options"]),
        })
    return out


def normalize_answers(answers: dict[str, Any] | None) -> dict[str, str]:
    """把缺项 / 非法值都规整成 unknown，避免后面到处写 get。"""
    out: dict[str, str] = {}
    incoming = answers or {}
    for q in QUESTION_DEFS:
        allowed = {value for value, _label in q["options"]}
        value = str(incoming.get(q["key"]) or "unknown")
        out[q["key"]] = value if value in allowed else "unknown"
    return out


@dataclass
class Hypothesis:
    code: str
    title: str
    confidence: str
    reason: str
    evidence: list[str] = field(default_factory=list)


@dataclass
class Evidence:
    captured_at: str
    target_ssid: str
    current_ssid: str | None
    wifi_ok: bool | None
    wifi_detail: str
    probe_online: bool
    probe_summary: str
    portal_state: str
    portal_detail: str
    snapshot: dict[str, Any]
    symptoms: dict[str, str]
    log_flags: list[str] = field(default_factory=list)
    fatal_message: str = ""
    snapshot_stale: bool = False
    doctor_attempts: int = 0


@dataclass
class Assessment:
    evidence: Evidence
    hypotheses: list[Hypothesis]
    headline: str = ""
    action: str | None = None
    action_label: str = ""
    action_detail: str = ""
    needs_confirm: bool = False
    terminal: bool = False
    outcome: str = ""
    summary: str = ""
    llm: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "headline": self.headline,
            "outcome": self.outcome,
            "terminal": self.terminal,
            "action": self.action,
            "action_label": self.action_label,
            "action_detail": self.action_detail,
            "needs_confirm": self.needs_confirm,
            "summary": self.summary,
            "llm": self.llm,
            "hypotheses": [asdict(h) for h in self.hypotheses],
            "evidence": asdict(self.evidence),
        }


def portal_label(state: str) -> str:
    return {
        keepalive.P_ONLINE: "说仍在线",
        keepalive.P_OFFLINE: "说未登录（登录页）",
        keepalive.P_UNREACHABLE: "打不开",
        keepalive.P_UNKNOWN: "说不清",
    }.get(state, "未知")


def evidence_lines(ev: Evidence) -> list[str]:
    """把证据压成几条用户能看懂的事实（也给界面 / 报告复用）。"""
    current = ev.current_ssid or "读不到或没连"
    if ev.wifi_ok is True:
        wifi_line = f"当前 WiFi：{current}（正确）"
    elif ev.wifi_ok is False:
        wifi_line = f"当前 WiFi：{current}（不是 {ev.target_ssid}）"
    else:
        wifi_line = f"当前 WiFi：{current}（目标 {ev.target_ssid}）"
    lines = [wifi_line]
    probe = ev.probe_summary.strip()
    lines.append("外网探针：" + ("通" if ev.probe_online else "不通") + (f"（{_short(probe, 110)}）" if probe else ""))
    lines.append("认证门户：" + portal_label(ev.portal_state)
                 + (f"（{_short(ev.portal_detail, 120)}）" if ev.portal_detail else ""))
    snap = ev.snapshot or {}
    if snap.get("state") or snap.get("paused"):
        state_text = str(snap.get("state") or "")
        if snap.get("paused"):
            state_text += "（暂停）"
        if snap.get("paused_reason"):
            state_text += f"：{_short(snap.get('paused_reason'), 100)}"
        lines.append("保活状态：" + state_text.strip("："))
    if snap.get("last_error"):
        lines.append("最近错误：" + _short(snap["last_error"], 120))
    try:
        hourly = int(snap.get("relogins_last_hour") or 0)
    except (TypeError, ValueError):
        hourly = 0
    if hourly:
        lines.append(f"最近一小时重登：{hourly} 次")
    if snap.get("flap_hold_until"):
        lines.append(f"被挤下线退避到：{snap.get('flap_hold_until')}")
    if ev.snapshot_stale:
        lines.append("保活状态：状态文件已过期（保活可能没在运行），这次按现场检查判断。")
    if ev.doctor_attempts:
        lines.append(f"医生最近一小时已尝试重登：{ev.doctor_attempts} 次")
    if ev.log_flags:
        names = {"flap": "刚登录就被踢", "fatal": "账号错误"}
        lines.append("日志线索：" + "、".join(names.get(x, x) for x in ev.log_flags))
    answers = ev.symptoms or {}
    bits = []
    for key in ("phone", "wifi", "page"):
        label = ANSWER_LABELS.get(key, {}).get(answers.get(key, "unknown"), "")
        if label:
            bits.append(label)
    if bits:
        lines.append("你的回答：" + "；".join(bits))
    return lines


def describe_assessment(a: Assessment) -> str:
    """给控制台 / 界面用的整段文字。"""
    lines = ["【我看到的】"]
    lines.extend("· " + line for line in evidence_lines(a.evidence))
    lines.append("【我的判断】")
    for index, h in enumerate(a.hypotheses[:3], 1):
        lines.append(f"{index}. {h.title}（把握：{h.confidence}）—— {h.reason}")
        for item in h.evidence[:2]:
            lines.append(f"   · {item}")
    if a.action:
        lines.append(f"【下一步】{a.action_label}：{a.action_detail}")
    elif a.summary:
        lines.append("【结论】" + a.summary)
    return "\n".join(lines)


def read_log_tail(path: str | None = None, max_lines: int = 120) -> list[str]:
    """读保活日志尾部。默认只读，不写；用于补充“刚登录就被踢”之类线索。"""
    path = path or os.path.join(LOG_DIR, "keepalive.log")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return [line.rstrip() for line in fh.readlines()[-max_lines:] if line.strip()]
    except OSError:
        return []


def _redaction_values(cfg: dict) -> list[str]:
    account = cfg.get("account") or {}
    values: set[str] = set()
    for key in ("password", "username"):
        val = str(account.get(key) or "")
        if len(val) < 3:
            continue
        values.add(val)
        # 日志里可能出现 URL 编码 / 表单编码的同一个值，也一并抹掉。
        values.add(urllib.parse.quote(val, safe=""))
        values.add(urllib.parse.quote_plus(val))
    return sorted(values, key=len, reverse=True)


def redact_sensitive(text: str, cfg: dict) -> str:
    """导出报告 / 写病历之前抹掉账号和密码。"""
    for value in _redaction_values(cfg):
        text = text.replace(value, "***")
    return text


def redact_data(value: Any, cfg: dict) -> Any:
    """递归脱敏结构化数据（先脱敏、再 json.dumps，避免引号转义后漏网）。"""
    replacements = _redaction_values(cfg)

    def walk(item: Any) -> Any:
        if isinstance(item, str):
            for secret in replacements:
                item = item.replace(secret, "***")
            return item
        if isinstance(item, list):
            return [walk(x) for x in item]
        if isinstance(item, tuple):
            return tuple(walk(x) for x in item)
        if isinstance(item, dict):
            return {walk(str(k)): walk(v) for k, v in item.items()}
        return item

    return walk(value)


class Doctor:
    """规则型诊断 Agent 的核心。

    所有会碰网络的东西都可以注入（''probe_fn'' / ''relogin_fn'' 等），所以测试能用假工具
    跑完整流程，不会真的切 WiFi 或登录。
    """

    def __init__(
        self,
        cfg: dict,
        logger=None,
        *,
        probe_fn: Callable[[], keepalive.ProbeResult] | None = None,
        portal_fn: Callable[[], tuple[str, str]] | None = None,
        wifi_state_fn: Callable[[], tuple[str | None, str]] | None = None,
        snapshot_fn: Callable[[], dict] | None = None,
        log_tail_fn: Callable[[], list[str]] | None = None,
        relogin_fn: Callable[[], tuple[bool, str]] | None = None,
        wifi_fix_fn: Callable[[], tuple[bool, str]] | None = None,
        now_fn: Callable[[], float] = time.time,
        case_path: str | None = None,
        guard_path: str | None = None,
        llm_planner: Any | None = None,
        memory: Any | None = None,
    ) -> None:
        self.cfg = cfg
        self.logger = logger or _NullLogger()
        self._probe_fn = probe_fn
        self._portal_fn = portal_fn
        self._wifi_state_fn = wifi_state_fn
        self._snapshot_fn = snapshot_fn
        self._log_tail_fn = log_tail_fn
        self._relogin_fn = relogin_fn
        self._wifi_fix_fn = wifi_fix_fn
        self._now = now_fn
        self.settings = _doctor_settings(cfg)
        self.case_path = case_path if case_path is not None else os.path.join(LOG_DIR, "doctor-cases.jsonl")
        self.guard_path = guard_path if guard_path is not None else os.path.join(LOG_DIR, "doctor-guard.json")
        if llm_planner is not None:
            self.llm_planner = llm_planner
        else:
            try:
                from .doctor_llm import LLMPlanner
                self.llm_planner = LLMPlanner(cfg, self.logger)
            except Exception as exc:  # noqa: BLE001
                self.logger.debug("LLM 决策层初始化失败，按纯规则运行：%s", exc)
                self.llm_planner = None
        if memory is not None:
            self.memory = memory
        else:
            try:
                from .doctor_memory import DoctorMemory
                self.memory = DoctorMemory(self.case_path) if self.case_path else None
            except Exception as exc:  # noqa: BLE001
                self.logger.debug("病历检索初始化失败：%s", exc)
                self.memory = None

    # ---------------- 工具（默认真实实现，测试可替换） ---------------- #
    def _probe(self) -> keepalive.ProbeResult:
        if self._probe_fn is not None:
            return self._probe_fn()
        timeout = float(self.cfg.get("portal", {}).get("probe_timeout", 5) or 5)
        return keepalive.probe(keepalive.build_endpoints(self.cfg), timeout)

    def _portal(self) -> tuple[str, str]:
        if self._portal_fn is not None:
            return self._portal_fn()
        return keepalive.classify_portal(self.cfg, self.logger)

    def _wifi_state(self) -> tuple[str | None, str]:
        if self._wifi_state_fn is not None:
            return self._wifi_state_fn()
        from . import wifi as wifi_mod
        return wifi_mod.get_current_ssid()

    def _snapshot(self) -> dict:
        if self._snapshot_fn is not None:
            data = self._snapshot_fn()
        else:
            data = keepalive.read_state()
        return data if isinstance(data, dict) else {}

    def _log_tail(self) -> list[str]:
        if self._log_tail_fn is not None:
            return list(self._log_tail_fn() or [])
        return read_log_tail()

    def _target_ssid(self) -> str:
        return str(self.cfg.get("wifi", {}).get("ssid") or "JIT-Stu").strip() or "JIT-Stu"

    # ---------------- 跨运行的小账本：重登次数 / 账号错误停手 ----------------
    # 保活引擎在另一个进程里，它不知道医生发起的重登。医生自己把重登时间记在
    # logs/doctor-guard.json，和快照里的最近一小时次数相加，避免连点几次绕过上限。
    def _read_guard(self) -> dict[str, Any]:
        if not self.guard_path:
            return {}
        try:
            with open(self.guard_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_guard(self, data: dict[str, Any]) -> None:
        if not self.guard_path:
            return
        try:
            folder = os.path.dirname(os.path.abspath(self.guard_path))
            os.makedirs(folder, exist_ok=True)
            tmp = self.guard_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            os.replace(tmp, self.guard_path)
        except OSError as exc:
            self.logger.debug("写医生重登账本失败：%s", exc)

    def _guard_recent_attempts(self, now: float) -> list[float]:
        raw = self._read_guard().get("relogin_times") or []
        recent: list[float] = []
        if not isinstance(raw, list):
            return recent
        for item in raw:
            try:
                ts = float(item)
            except (TypeError, ValueError):
                continue
            if 0 <= now - ts < 3600:
                recent.append(ts)
        return recent

    def _guard_record_attempt(self, now: float) -> None:
        data = self._read_guard()
        times = self._guard_recent_attempts(now)
        times.append(now)
        data["relogin_times"] = times
        self._write_guard(data)

    def _guard_block(self, now: float) -> str:
        data = self._read_guard()
        try:
            until = float(data.get("fatal_until") or 0)
        except (TypeError, ValueError):
            until = 0.0
        if until > now:
            saved_sig = str(data.get("fatal_account_sig") or "")
            if saved_sig and saved_sig != self._account_sig():
                # 用户已经改过账号/密码/运营商，解除医生自己的停手；重新评估现场。
                data["fatal_until"] = 0.0
                data["fatal_reason"] = ""
                self._write_guard(data)
                return ""
            return str(data.get("fatal_reason") or "上次登录出现账号问题，已暂停自动重试")
        return ""

    def _account_sig(self) -> str:
        account = self.cfg.get("account") or {}
        raw = "\x00".join(str(account.get(k) or "") for k in ("username", "password", "isp"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _guard_set_fatal(self, message: str, now: float) -> None:
        data = self._read_guard()
        hold = max(60.0, float(keepalive.Settings.from_cfg(self.cfg).fatal_hold))
        data["fatal_until"] = now + hold
        data["fatal_reason"] = _short(redact_sensitive(message, self.cfg), 300)
        data["fatal_account_sig"] = self._account_sig()
        self._write_guard(data)

    def _checked_snapshot(self) -> tuple[dict, bool]:
        """读状态快照并确认它来自仍在运行的保活进程；过期就只按现场检查。"""
        data = self._snapshot()
        if not data:
            return {}, False
        # 测试注入 / 旧版本状态没有 pid+时间字段：保持兼容，当作调用方给的可信快照。
        if "pid" not in data or "updated_at" not in data:
            return data, False
        try:
            alive = keepalive._pid_alive(data.get("pid"))  # noqa: SLF001
        except Exception:  # noqa: BLE001
            alive = False
        if not alive:
            return {}, True
        try:
            updated = time.mktime(time.strptime(str(data.get("updated_at")), "%Y-%m-%d %H:%M:%S"))
        except (ValueError, OverflowError):
            return {}, True
        age = time.time() - updated
        settings = keepalive.Settings.from_cfg(self.cfg)
        limit = max(90.0, float(settings.check_interval) * 4.0 + 30.0)
        if age > limit or age < -300:
            return {}, True
        return data, False

    # ---------------- 可选 LLM 决策层（模型只提议，规则负责校验/兜底） ----------------
    def _allowed_llm_actions(self, assessment: Assessment) -> list[str]:
        """只有规则允许改网络或规则说“没辙/要转人工”时，才请模型一起拿主意。"""
        if not assessment.terminal and assessment.action == ACTION_WIFI:
            return [ACTION_WIFI, ACTION_RECHECK, "wait", "stop"]
        if not assessment.terminal and assessment.action == ACTION_RELOGIN:
            return [ACTION_RELOGIN, ACTION_RECHECK, "wait", "open_settings", "stop"]
        if assessment.terminal and assessment.outcome == OUTCOME_ESCALATE:
            return [ACTION_RECHECK, "wait", "open_settings", "stop"]
        return []

    def _llm_context(self, assessment: Assessment, answers: dict[str, str],
                     attempted: list[str], similar_cases: list[dict]) -> dict[str, Any]:
        from .doctor_llm import CAUSE_TITLES

        ev = assessment.evidence
        snap = ev.snapshot or {}
        context: dict[str, Any] = {
            "goal": "判断上不了网的根因，并从 allowed_actions 中选一个下一步；不要直接执行动作",
            "evidence": {
                "target_ssid": ev.target_ssid,
                "current_ssid": ev.current_ssid,
                "wifi_ok": ev.wifi_ok,
                "probe_online": ev.probe_online,
                "probe_summary": _short(ev.probe_summary, 200),
                "portal_state": ev.portal_state,
                "portal_detail": _short(ev.portal_detail, 200),
                "snapshot_state": str(snap.get("state") or ""),
                "paused": bool(snap.get("paused")),
                "paused_reason": _short(snap.get("paused_reason"), 140),
                "flap_hold_until": str(snap.get("flap_hold_until") or ""),
                "relogins_last_hour": snap.get("relogins_last_hour") or 0,
                "last_error": _short(snap.get("last_error"), 200),
                "log_flags": list(ev.log_flags),
                "symptoms": dict(answers),
            },
            "rule_assessment": {
                "hypotheses": [
                    {"code": h.code, "title": h.title, "confidence": h.confidence,
                     "reason": _short(h.reason, 200)}
                    for h in assessment.hypotheses[:3]
                ],
                "recommended_action": assessment.action,
                "outcome": assessment.outcome,
                "terminal": assessment.terminal,
                "summary": _short(assessment.summary, 300),
            },
            "attempted_actions": list(attempted),
            "allowed_causes": list(CAUSE_TITLES.keys()),
            "similar_cases": [
                {"case_id": str(c.get("case_id") or ""),
                 "when": str(c.get("when") or ""),
                 "cause": str(c.get("cause") or ""),
                 "cause_title": str(c.get("cause_title") or ""),
                 "outcome": str(c.get("outcome") or ""),
                 "actions": list(c.get("actions") or []),
                 "summary": _short(c.get("summary"), 200),
                 "similarity": c.get("similarity", 0)}
                for c in similar_cases[:3]
            ],
            "note": "会改网络的动作最终仍须用户确认；模型只负责从 allowed_actions 里选下一步。",
        }
        return redact_data(context, self.cfg)

    def _apply_llm_decision(self, base: Assessment, decision: Any,
                            info: dict[str, Any]) -> Assessment:
        from .doctor_llm import CAUSE_TITLES

        title = CAUSE_TITLES.get(decision.cause, decision.cause)
        conf = "高" if float(decision.confidence) >= 0.75 else (
            "中" if float(decision.confidence) >= 0.45 else "低")
        llm_hyp = Hypothesis(
            code=decision.cause, title=title, confidence=conf,
            reason=decision.explanation,
            evidence=list(decision.evidence_used)[:3],
        )
        hypotheses = [llm_hyp] + [h for h in base.hypotheses if h.code != decision.cause]
        action = str(decision.next_action)

        if action == ACTION_RECHECK:
            return Assessment(
                evidence=base.evidence, hypotheses=hypotheses, headline=title,
                action=ACTION_RECHECK, action_label="再检查一次现场（只读）",
                action_detail="按模型建议重新读取 WiFi、门户和外网探针，不改任何设置。",
                needs_confirm=False, terminal=False, outcome="", summary="", llm=info,
            )
        if action in (ACTION_WIFI, ACTION_RELOGIN):
            if action == ACTION_WIFI:
                label = "重连 WiFi"
                detail = "模型建议先重连校园网 WiFi；确认后才会执行。"
            else:
                label = "重新登录校园网"
                detail = "模型建议重新登录（可能把手机上的认证挤下线）；确认后才会执行。"
            return Assessment(
                evidence=base.evidence, hypotheses=hypotheses, headline=title,
                action=action, action_label=label, action_detail=detail,
                needs_confirm=True, terminal=False, outcome="", summary="", llm=info,
            )

        outcome = {"wait": OUTCOME_WAIT, "open_settings": OUTCOME_OPEN_SETTINGS,
                   "stop": OUTCOME_ESCALATE}.get(action, OUTCOME_ESCALATE)
        summary = "模型判断：" + (decision.explanation or "没有给出解释。")
        if decision.missing_info:
            summary += " 想补充的信息：" + "；".join(decision.missing_info[:3])
        return Assessment(
            evidence=base.evidence, hypotheses=hypotheses, headline=title,
            terminal=True, outcome=outcome, summary=summary, llm=info,
        )

    def _maybe_llm_decide(self, assessment: Assessment, answers: dict[str, str],
                          attempted: list[str]) -> tuple[Assessment, dict[str, Any] | None,
                                                          list[dict[str, Any]]]:
        planner = self.llm_planner
        if planner is None or not bool(getattr(planner, "available", False)):
            return assessment, None, []
        allowed = self._allowed_llm_actions(assessment)
        if not allowed:
            return assessment, None, []

        similar: list[dict[str, Any]] = []
        if self.memory is not None:
            try:
                cause = assessment.hypotheses[0].code if assessment.hypotheses else ""
                similar = self.memory.search(asdict(assessment.evidence), answers,
                                             cause=cause, limit=3)
            except Exception as exc:  # noqa: BLE001
                self.logger.debug("病历检索失败：%s", exc)
        context = self._llm_context(assessment, answers, attempted, similar)
        try:
            decision = planner.advise(context, allowed)
            if decision is None:
                raise RuntimeError("LLM 没有返回决策")
            if str(getattr(decision, "next_action", "")) not in allowed:
                raise RuntimeError(f"模型返回了白名单之外的动作：{getattr(decision, 'next_action', '')}")
            info = decision.to_dict() if hasattr(decision, "to_dict") else dict(decision)
            info["ok"] = True
            info["allowed_actions"] = allowed
            info["similar_cases"] = [str(c.get("case_id") or "") for c in similar]
            info["model"] = str(getattr(decision, "model", "") or info.get("model", ""))
            return self._apply_llm_decision(assessment, decision, info), info, similar
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("LLM 决策失败，回退到规则判断：%s", exc)
            trace = {"ok": False, "error": _short(str(exc), 300),
                     "allowed_actions": allowed,
                     "similar_cases": [str(c.get("case_id") or "") for c in similar]}
            return assessment, trace, similar

    # ---------------- 评估（只读，不改动任何状态） ---------------- #
    def assess(self, answers: dict[str, str] | None = None,
               attempted: list[str] | None = None) -> Assessment:
        answers = normalize_answers(answers)
        tried = set(attempted or [])

        try:
            snapshot, snapshot_stale = self._checked_snapshot()
        except Exception as exc:  # noqa: BLE001
            self.logger.debug("读取保活状态失败：%s", exc)
            snapshot, snapshot_stale = {}, False
        try:
            probe = self._probe()
        except Exception as exc:  # noqa: BLE001
            probe = keepalive.ProbeResult(fails={"探针": f"{type(exc).__name__}: {exc}"})
        try:
            portal_state, portal_detail = self._portal()
        except Exception as exc:  # noqa: BLE001
            portal_state, portal_detail = keepalive.P_UNREACHABLE, f"{type(exc).__name__}: {exc}"
        try:
            current_ssid, wifi_detail = self._wifi_state()
        except Exception as exc:  # noqa: BLE001
            current_ssid, wifi_detail = None, f"{type(exc).__name__}: {exc}"

        if portal_state not in (keepalive.P_ONLINE, keepalive.P_OFFLINE,
                                keepalive.P_UNREACHABLE, keepalive.P_UNKNOWN):
            portal_state = keepalive.P_UNKNOWN

        target = self._target_ssid()
        if current_ssid:
            wifi_ok: bool | None = str(current_ssid).strip().lower() == target.lower()
        else:
            wifi_ok = None
        # 现场读不到时，才用用户回答兜底。用户说连上了、现场读到了别的：以现场为准。
        effective_wifi = wifi_ok
        if effective_wifi is None and answers["wifi"] == "yes":
            effective_wifi = True
        elif effective_wifi is None and answers["wifi"] == "no":
            effective_wifi = False

        probe_online = bool(probe.online)
        probe_summary = probe.summary() if hasattr(probe, "summary") else str(probe)
        log_tail = self._log_tail()
        log_text = "\n".join(log_tail)
        log_flags: list[str] = []
        if any(marker in log_text for marker in FLAP_MARKERS):
            log_flags.append("flap")
        if _looks_fatal(log_text):
            log_flags.append("fatal")

        fatal_message = ""
        for key in ("paused_reason", "last_error"):
            text = str(snapshot.get(key) or "")
            if _looks_fatal(text):
                fatal_message = text
                break
        now = self._now()
        guard_block = self._guard_block(now)
        if guard_block and not fatal_message:
            fatal_message = guard_block
        doctor_attempts = len(self._guard_recent_attempts(now))

        snap_view = {k: snapshot.get(k) for k in SNAPSHOT_KEYS if k in snapshot}
        evidence = Evidence(
            captured_at=_iso(),
            target_ssid=target,
            current_ssid=current_ssid,
            wifi_ok=wifi_ok,
            wifi_detail=_short(wifi_detail, 160),
            probe_online=probe_online,
            probe_summary=_short(probe_summary, 300),
            portal_state=portal_state,
            portal_detail=_short(portal_detail, 250),
            snapshot=snap_view,
            symptoms=answers,
            log_flags=log_flags,
            fatal_message=_short(fatal_message, 200),
            snapshot_stale=snapshot_stale,
            doctor_attempts=doctor_attempts,
        )

        hypotheses: list[Hypothesis] = []

        def add(code: str, title: str, confidence: str, reason: str,
                extra: list[str] | None = None) -> Hypothesis:
            h = Hypothesis(code=code, title=title, confidence=confidence,
                           reason=reason, evidence=list(extra or []))
            hypotheses.append(h)
            return h

        def finish_terminal(outcome: str, summary: str, *, action: str | None = None,
                            action_label: str = "", action_detail: str = "",
                            needs_confirm: bool = False, terminal: bool = True) -> Assessment:
            return Assessment(
                evidence=evidence, hypotheses=list(hypotheses),
                headline=hypotheses[0].title if hypotheses else summary,
                action=action, action_label=action_label, action_detail=action_detail,
                needs_confirm=needs_confirm, terminal=terminal, outcome=outcome, summary=summary,
            )

        def finish_action(action: str, label: str, detail: str, summary: str = "") -> Assessment:
            return Assessment(
                evidence=evidence, hypotheses=list(hypotheses),
                headline=hypotheses[0].title if hypotheses else summary,
                action=action, action_label=label, action_detail=detail,
                needs_confirm=True, terminal=False, outcome="", summary=summary,
            )

        # 0) 已经通了：不需要做任何动作
        if probe_online:
            add("already_online", "现在能上网，不需要修", "高",
                "外网探针已经通了，所以我不动登录状态。",
                [f"探针：{_short(probe_summary, 120)}"])
            return finish_terminal(
                OUTCOME_RESOLVED,
                "外网探针已经通了：现在网络是在线的，不需要重登。如果浏览器仍然打不开网页，"
                "那更像是浏览器代理或缓存的问题，不在校园网认证的诊断范围内。",
            )

        # 1) 账号类致命错误：不重试，直接引导去设置
        if fatal_message:
            add("account_fatal", "账号或密码有问题，先别再试", "高",
                "记录里出现了不能自动恢复的账号错误："
                + _short(fatal_message, 100),
                ["保活不会对这类错误反复重试，以免账号被锁。"])
            return finish_terminal(
                OUTCOME_OPEN_SETTINGS,
                "这八成不是重连能修好的。请点「账号设置…」检查学号、密码和运营商（尤其别选错运营商）。"
                "改完后保活会自动解除暂停，再点「我上不了网…」复查。",
            )

        # 2) 保活被暂停：先尊重用户的手动暂停
        paused_state = bool(snapshot.get("paused")) or snapshot.get("state") == "PAUSED"
        if paused_state:
            pause_reason = str(snapshot.get("paused_reason") or "").strip() or "保活处于暂停状态"
            add("keepalive_paused", "保活现在是暂停的", "中",
                f"保活状态是暂停（{_short(pause_reason, 100)}），所以它不会自动帮你恢复。")
            return finish_terminal(
                OUTCOME_WAIT,
                "保活现在是暂停状态。先到托盘右键点「恢复保活」，再点「我上不了网…」让我重新看一眼。",
            )

        # 3) WiFi 问题优先：没连上学校 WiFi，重登也白搭
        if effective_wifi is False:
            if wifi_ok is False:
                conf = "高"
                why = f"现场读到当前 WiFi 是「{current_ssid}」，不是 {target}。"
            else:
                conf = "中"
                why = f"现场读不到 WiFi 状态，但你说电脑没连上 {target}。"
            add("wifi_disconnected", f"WiFi 没连上 {target}", conf, why,
                [f"当前 WiFi：{current_ssid or '读不到或没连'}"])
            if ACTION_WIFI in tried:
                return finish_terminal(
                    OUTCOME_ESCALATE,
                    f"刚才已经试着重连过 WiFi，还是没连上 {target}。请手动看一下无线开关、信号和已保存的 WiFi 密码；"
                    "连上以后再点我复查。",
                )
            return finish_action(
                ACTION_WIFI,
                f"重连 WiFi「{target}」",
                f"我会尝试连回 {target}，不会改 DNS、代理这些系统设置。可能要等几秒钟。",
            )

        # 4) 门户说“未登录”：先分被挤下线 / 认证过期 / 配置或限流
        if portal_state == keepalive.P_OFFLINE:
            if snapshot.get("flap_hold_until"):
                add("kicked_by_other_device", "账号可能被别的设备挤下线了", "高",
                    "门户说是未登录，而且保活记录显示刚登录就被踢、正在退避。"
                    "这通常是同一个账号在手机 / 另一台电脑上也登了校园网。",
                    [f"退避到：{snapshot.get('flap_hold_until')}"])
                return finish_terminal(
                    OUTCOME_WAIT,
                    "先退出手机或另一台设备上的校园网认证，等几分钟后再说。现在我不抢着重登——"
                    "两边来回挤只会互相踢。",
                )

            add("session_expired", "认证过期了，需要重新登录", "高",
                "门户页显示未登录（登录页），同时外网探针不通：这很像会话到期。"
                + ("你也看到网页跳到了登录页。" if answers["page"] == "login" else ""),
                ["门户判定：未登录 / 登录页"])
            if ACTION_RELOGIN in tried:
                return finish_terminal(
                    OUTCOME_ESCALATE,
                    "刚才已经重新登录过，但外网还是不通。先别再连续重试（免得触发锁号）；"
                    "把「导出诊断包」发给懂网络的同学或学校网络中心帮看。",
                )
            if not keepalive.Settings.from_cfg(self.cfg).relogin_enabled:
                return finish_terminal(
                    OUTCOME_WAIT,
                    "配置里关掉了自动重登（keepalive.relogin.enabled = false），所以我不会替你重登。"
                    "可以手动打开登录页，或者把 relogin.enabled 改回 true 后再点我。",
                )
            try:
                hourly = int(snapshot.get("relogins_last_hour") or 0) + doctor_attempts
            except (TypeError, ValueError):
                hourly = doctor_attempts
            max_hour = keepalive.Settings.from_cfg(self.cfg).max_per_hour
            if hourly >= max_hour:
                return finish_terminal(
                    OUTCOME_WAIT,
                    f"最近一小时已经重登 {hourly} 次，达到上限 {max_hour} 次。先歇一会儿，别再刷登录接口；"
                    "过几分钟再点我复查。",
                )
            setup_problem = config_mod.setup_reason(self.cfg)
            if setup_problem:
                add("account_incomplete", "账号配置还不完整", "高", setup_problem)
                return finish_terminal(
                    OUTCOME_OPEN_SETTINGS,
                    f"账号还没配置好：{setup_problem}。请先点「账号设置…」补全，再让我复查。",
                )
            return finish_action(
                ACTION_RELOGIN,
                "重新登录校园网",
                "我会用保存的账号先试安静的 HTTP 登录，不行再打开程序自己的浏览器窗口登录。"
                "重登可能把手机上的认证挤下线。",
            )

        # 5) 门户说仍在线，但探针不通：绝不能乱重登
        if portal_state == keepalive.P_ONLINE:
            add("portal_online_probe_blocked", "门户说仍在线，只是探针不通", "高",
                "门户判定你已经登录了，但外网探针没通。可能是探针被校园网拦截，或者出口临时异常；"
                "这时重登反而会把你刚连好的会话踢掉。",
                [f"门户：{_short(portal_detail, 100)}"])
            return finish_terminal(
                OUTCOME_WAIT,
                "门户显示账号还在线，外网探针却不通：我先不重登，免得把你正常会话踢掉。过 1–2 分钟再点我复查；"
                "如果浏览器所有网页也都打不开，再联系学校网络中心。",
            )

        # 6) 门户打不开：可能是整个入口 / 校园网维护，或者 WiFi 看起来连着其实不行
        if portal_state == keepalive.P_UNREACHABLE:
            add("portal_unreachable", "认证门户打不开", "中",
                "请求认证门户失败，可能是校园网网关维护或服务故障；也可能是本机网络没真正通。",
                [f"门户：{_short(portal_detail, 120)}"])
            if effective_wifi is not True and ACTION_WIFI not in tried:
                return finish_action(
                    ACTION_WIFI,
                    f"先重连 WiFi「{target}」",
                    f"当前 WiFi 是否正常还不能确定，先试一下重连 {target}；不改其它系统设置。",
                )
            if ACTION_WIFI in tried:
                return finish_terminal(
                    OUTCOME_ESCALATE,
                    "重连 WiFi 后认证门户还是打不开。可能是校园网网关维护，或者问题不在本机。"
                    "等 5 分钟再试；一直不行就把诊断包发给学校网络中心。",
                )
            return finish_terminal(
                OUTCOME_WAIT,
                "WiFi 显示连着，但认证门户打不开：可能是网关维护或校园网服务故障。先等几分钟再点我复查，"
                "现在反复重登没有用。",
            )

        # 7) 门户状态说不清：不猜，不重登
        add("portal_unknown", "门户状态说不清，证据不够", "低",
            "门户返回了看不懂的页面，没法确认你是真的掉线还是页面改版了。",
            [f"门户：{_short(portal_detail, 120)}"])
        return finish_terminal(
            OUTCOME_ESCALATE,
            "门户回了看不懂的状态，没法确定是不是掉线；我先不重登。把「导出诊断包」发给懂网络的同学或网络中心看一下。",
        )

    # ---------------- 执行动作 ---------------- #
    def execute(self, action: str) -> tuple[bool, str]:
        if action == ACTION_WIFI:
            return self._wifi_fix()
        if action == ACTION_RELOGIN:
            return self._relogin()
        return False, f"不认识的动作：{action}"

    def _wifi_fix(self) -> tuple[bool, str]:
        if self._wifi_fix_fn is not None:
            try:
                return self._wifi_fix_fn()
            except Exception as exc:  # noqa: BLE001
                return False, f"{type(exc).__name__}: {exc}"
        from . import wifi as wifi_mod

        target = self._target_ssid()
        wifi_cfg = self.cfg.get("wifi") or {}
        try:
            return wifi_mod.ensure_connected(
                target,
                timeout=int(wifi_cfg.get("connect_timeout", 25)),
                require_visible=bool(wifi_cfg.get("require_visible", True)),
                connect_if_scan_unavailable=bool(wifi_cfg.get("connect_if_scan_unavailable", False)),
                enable_radio_if_off=bool(wifi_cfg.get("enable_radio_if_off", True)),
                enable_wait=float(wifi_cfg.get("enable_wait", 3)),
                logger=self.logger,
            )
        except Exception as exc:  # noqa: BLE001
            return False, f"WiFi 重连出错：{type(exc).__name__}: {exc}"

    def _relogin(self) -> tuple[bool, str]:
        now = self._now()
        blocked = self._guard_block(now)
        if blocked:
            return False, f"上次登录出现账号问题，先暂停重试：{blocked}"
        settings = keepalive.Settings.from_cfg(self.cfg)
        if not settings.relogin_enabled:
            return False, "配置关闭了自动重登"
        problem = config_mod.setup_reason(self.cfg)
        if problem:
            return False, f"账号配置不完整：{problem}"
        try:
            snapshot = self._snapshot()
            hourly = int(snapshot.get("relogins_last_hour") or 0)
        except Exception:  # noqa: BLE001
            hourly = 0
        if hourly + len(self._guard_recent_attempts(now)) >= settings.max_per_hour:
            return False, f"最近一小时重登已达上限（{settings.max_per_hour} 次），先不试"
        # 先记账再动手：即使网络调用抛异常 / 被中断，也算一次尝试，避免连点绕过上限。
        self._guard_record_attempt(now)
        if self._relogin_fn is not None:
            try:
                ok, message = self._relogin_fn()
            except Exception as exc:  # noqa: BLE001
                ok, message = False, f"{type(exc).__name__}: {exc}"
        else:
            ok, message = self._relogin_real(settings)
        ok, message = bool(ok), str(message or "")
        if not ok and keepalive._is_fatal(message):
            self._guard_set_fatal(message, self._now())
        return ok, message

    def _relogin_real(self, settings) -> tuple[bool, str]:
        engine = settings.relogin_engine
        messages: list[str] = []

        if engine in ("http", "auto"):
            try:
                ok, message = portal_mod.login_via_http(self.cfg, self.logger)
            except Exception as exc:  # noqa: BLE001
                ok, message = False, f"{type(exc).__name__}: {exc}"
            if ok:
                return True, str(message or "HTTP 登录成功")
            messages.append("HTTP 未成功：" + _short(message, 120))
            if keepalive._is_fatal(str(message)):  # noqa: SLF001 - 同包共用同一套停止条件
                return False, str(message)

        if engine in ("browser", "auto"):
            from . import browser as browser_mod
            try:
                ok, message, session = browser_mod.login_via_browser(
                    self.cfg, self.logger, visible=True)
            except Exception as exc:  # noqa: BLE001
                return False, f"浏览器登录出错：{type(exc).__name__}: {exc}"
            if session is not None:
                try:
                    if bool((self.cfg.get("browser") or {}).get("close_after_login", False)):
                        session.quit(force=True)
                    else:
                        session.close_connection()
                except Exception as exc:  # noqa: BLE001
                    self.logger.debug("关闭浏览器会话失败：%s", exc)
            messages.append("浏览器：" + _short(message, 160))
            return bool(ok), str(message or "")

        return False, "；".join(messages) or "没有可用的登录方式"

    # ---------------- 一次完整诊断 ---------------- #
    def run(self, answers: dict[str, str] | None = None, *,
            confirm: Callable[[Assessment], bool] | None = None,
            on_event: Callable[[str], None] | None = None) -> dict[str, Any]:
        """跑完一轮诊断并返回病例报告。

        ``confirm(assessment)`` 每次要改网络状态前都会被调用；它为 False（或没提供）就不会动手，
        因此“默认只读、确认后才修”。``on_event(text)`` 用来实时向界面输出过程。
        """
        started_ts = self._now()
        wall0 = time.time()
        case_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        answers = normalize_answers(answers)
        events: list[str] = []
        timeline: list[dict[str, Any]] = []
        attempted: list[str] = []
        repairs = 0
        llm_trace: list[dict[str, Any]] = []
        memory_used: list[dict[str, Any]] = []
        memory_ids: set[str] = set()
        llm_stopped = False

        def emit(text: str) -> None:
            text = redact_sensitive(text, self.cfg)
            events.append(text)
            if on_event is not None:
                try:
                    on_event(text)
                except Exception:  # noqa: BLE001
                    pass

        timeline.append({"phase": "start", "at": _iso(self._now()), "answers": dict(answers)})
        emit("开始诊断：先现场看 WiFi、认证门户和外网探针（只读检查）。")
        assessment = self.assess(answers, attempted=attempted)
        final_outcome = ""
        final_summary = ""

        while True:
            # 规则先给出一个可执行/终态判断；只有在它允许的范围内才请模型复核。
            if (not llm_stopped and self.llm_planner is not None
                    and bool(getattr(self.llm_planner, "available", False))
                    and self._allowed_llm_actions(assessment)):
                updated, trace, similar = self._maybe_llm_decide(assessment, answers, attempted)
                if trace is not None:
                    llm_trace.append(trace)
                    if trace.get("ok"):
                        assessment = updated
                    else:
                        llm_stopped = True
                for case in similar:
                    cid = str(case.get("case_id") or "")
                    if cid and cid not in memory_ids:
                        memory_ids.add(cid)
                        memory_used.append({
                            "case_id": cid,
                            "when": str(case.get("when") or ""),
                            "cause": str(case.get("cause") or ""),
                            "outcome": str(case.get("outcome") or ""),
                            "actions": list(case.get("actions") or []),
                            "summary": _short(case.get("summary"), 180),
                            "similarity": case.get("similarity", 0),
                        })
            emit(describe_assessment(assessment))
            timeline.append({"phase": "assess", "at": _iso(self._now()),
                             **assessment.to_dict()})
            if assessment.terminal:
                final_outcome = assessment.outcome
                final_summary = assessment.summary
                break
            if not assessment.action:
                final_outcome = OUTCOME_ESCALATE
                final_summary = assessment.summary or "没有可执行的下一步。"
                break
            if self._now() - started_ts > self.settings["time_budget_seconds"]:
                final_outcome = OUTCOME_TIMEOUT
                final_summary = "检查时间超过上限，我先停下来；可以稍后重新点「我上不了网…」。"
                emit(final_summary)
                break
            if repairs >= self.settings["max_repair_actions"]:
                final_outcome = OUTCOME_ESCALATE
                final_summary = "已经试过允许的修复动作，网络还没恢复。继续乱试可能会触发锁号，我先停手。"
                emit(final_summary)
                break

            if assessment.action == ACTION_RECHECK:
                emit("模型建议再检查一次现场（只读）；正在重新读取 WiFi / 门户 / 探针…")
                timeline.append({"phase": "recheck", "at": _iso(self._now()),
                                 "llm": assessment.llm})
                attempted.append(ACTION_RECHECK)
                assessment = self.assess(answers, attempted=attempted)
                continue

            if assessment.needs_confirm:
                accepted = False
                if confirm is not None:
                    try:
                        accepted = bool(confirm(assessment))
                    except Exception:  # noqa: BLE001
                        accepted = False
                if not accepted:
                    final_outcome = OUTCOME_CANCELLED
                    final_summary = "你取消了这一步，网络没有被改动。"
                    emit(final_summary)
                    break
                # 用户在确认框前可能等了半天，网络也许已经自己恢复。动手前用最新现场
                # 再评估一次：已经在线就不执行；情况变了就按新情况重新问。
                fresh = self.assess(answers, attempted=attempted)
                if fresh.terminal or fresh.action != assessment.action:
                    assessment = fresh
                    continue
                assessment = fresh

            repairs += 1
            emit(f"开始执行：{assessment.action_label} …")
            try:
                ok, message = self.execute(str(assessment.action))
            except Exception as exc:  # noqa: BLE001
                ok, message = False, f"{type(exc).__name__}: {exc}"
            message = _short(message, 300)
            timeline.append({"phase": "action", "at": _iso(self._now()),
                             "action": assessment.action, "ok": bool(ok),
                             "message": message})
            emit(f"动作结果：{'成功' if ok else '没成功'}——{message}")
            attempted.append(str(assessment.action))
            assessment = self.assess(answers, attempted=attempted)

        duration = round(max(0.0, time.time() - wall0), 2)
        report: dict[str, Any] = {
            "version": 1,
            "case_id": case_id,
            "started_at": _iso(started_ts),
            "finished_at": _iso(self._now()),
            "duration_seconds": duration,
            "outcome": final_outcome,
            "outcome_label": OUTCOME_LABELS.get(final_outcome, final_outcome),
            "summary": final_summary,
            "answers": answers,
            "repairs": repairs,
            "attempted_actions": attempted,
            "events": events,
            "timeline": timeline,
            "assessment": assessment.to_dict(),
            "llm_trace": llm_trace,
            "memory": memory_used,
        }
        try:
            if self.llm_planner is not None and hasattr(self.llm_planner, "stats"):
                report["llm_stats"] = self.llm_planner.stats()
        except Exception:  # noqa: BLE001
            report["llm_stats"] = {}
        report = redact_data(report, self.cfg)
        report["text"] = redact_sensitive(build_report_text(report), self.cfg)
        self._append_case(report)
        return report

    # ---------------- 病历 / 报告 ---------------- #
    def _append_case(self, report: dict[str, Any]) -> None:
        if not self.settings.get("save_cases") or not self.case_path:
            return
        try:
            folder = os.path.dirname(os.path.abspath(self.case_path))
            os.makedirs(folder, exist_ok=True)
            safe_report = redact_data(report, self.cfg)
            line = json.dumps(safe_report, ensure_ascii=False)
            with open(self.case_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError as exc:
            self.logger.debug("写诊断病历失败：%s", exc)

    def export_report(self, report: dict[str, Any], folder: str | None = None) -> str:
        folder = folder or os.path.join(LOG_DIR, "doctor")
        os.makedirs(folder, exist_ok=True)
        case_id = str(report.get("case_id") or time.strftime("%Y%m%d-%H%M%S"))
        path = os.path.join(folder, f"doctor-report-{case_id}.txt")
        text = redact_sensitive(str(report.get("text") or build_report_text(report)), self.cfg)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path


def build_report_text(report: dict[str, Any]) -> str:
    """把一次病例报告排成可读的纯文本（导出 / 界面共用）。"""
    outcome_label = report.get("outcome_label") or OUTCOME_LABELS.get(
        str(report.get("outcome") or ""), str(report.get("outcome") or ""))
    lines = [
        "校园网医生 · 诊断报告",
        f"病例号：{report.get('case_id', '')}",
        f"开始时间：{report.get('started_at', '')}　耗时：{report.get('duration_seconds', 0)} 秒",
        f"结果：{outcome_label}",
        f"说明：{report.get('summary', '')}",
        "",
        "【过程记录】",
    ]
    for event in report.get("events") or []:
        lines.append("· " + str(event).replace("\n", "\n  "))
    attempted = report.get("attempted_actions") or []
    lines.append("")
    lines.append("【执行过的动作】" + ("、".join(str(x) for x in attempted) if attempted else "无"))
    lines.append("【账号 / 密码】报告中不包含，原文已做脱敏处理。")
    lines.append("")
    lines.append("—— 本报告只保存在你的电脑上；要发给别人前可再检查一遍。")
    return "\n".join(lines)
