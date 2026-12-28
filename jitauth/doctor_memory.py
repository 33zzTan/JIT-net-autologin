"""校园网医生的轻量病历检索。

不引入向量库：只读 ``logs/doctor-cases.jsonl`` 最近的记录，按“根因 + 门户 / 探针 /
WiFi 状态 + 用户回答”计算相似度，把最像的几条旧病历作为参考交给 LLM 决策层。
全部在本机完成；不读 logs 以外的文件，不联网。
"""
from __future__ import annotations

import json
from typing import Any


def _short(value: Any, limit: int = 200) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _first_assessment(record: dict) -> dict:
    for item in record.get("timeline") or []:
        if isinstance(item, dict) and item.get("phase") == "assess":
            return item
    value = record.get("assessment")
    return value if isinstance(value, dict) else {}


def summarize_case(record: dict) -> dict[str, Any] | None:
    """把一条报告缩成给模型 / 界面看的短病历；不合格式的记录返回 None。"""
    if not isinstance(record, dict):
        return None
    first = _first_assessment(record)
    hyps = first.get("hypotheses") if isinstance(first.get("hypotheses"), list) else []
    top = hyps[0] if hyps and isinstance(hyps[0], dict) else {}
    cause = str(top.get("code") or "unknown")
    ev = first.get("evidence") if isinstance(first.get("evidence"), dict) else {}
    if not ev:
        ev = (record.get("assessment") or {}).get("evidence") or {}
    if not isinstance(ev, dict):
        ev = {}
    return {
        "case_id": str(record.get("case_id") or ""),
        "when": str(record.get("finished_at") or record.get("started_at") or ""),
        "cause": cause,
        "cause_title": str(top.get("title") or cause),
        "outcome": str(record.get("outcome") or ""),
        "outcome_label": str(record.get("outcome_label") or record.get("outcome") or ""),
        "actions": [str(x) for x in (record.get("attempted_actions") or [])][:6],
        "summary": _short(record.get("summary"), 220),
        "answers": dict(record.get("answers") or {}),
        "features": {
            "portal_state": str(ev.get("portal_state") or ""),
            "probe_online": ev.get("probe_online"),
            "wifi_ok": ev.get("wifi_ok"),
            "target_ssid": str(ev.get("target_ssid") or ""),
            "current_ssid": str(ev.get("current_ssid") or ""),
        },
    }


def _score(query: dict[str, Any], answers: dict[str, str], case: dict[str, Any]) -> float:
    score = 0.0
    qfeat = query.get("features") or {}
    cfeat = case.get("features") or {}
    if query.get("cause") and query.get("cause") == case.get("cause"):
        score += 4.0
    if qfeat.get("portal_state") and qfeat.get("portal_state") == cfeat.get("portal_state"):
        score += 2.0
    qprobe = qfeat.get("probe_online")
    if qprobe is not None and qprobe == cfeat.get("probe_online"):
        score += 1.0
    qwifi = qfeat.get("wifi_ok")
    if qwifi is not None and qwifi == cfeat.get("wifi_ok"):
        score += 1.0
    canswers = case.get("answers") or {}
    for key in ("phone", "wifi", "page"):
        qv = str((answers or {}).get(key) or "unknown")
        if qv != "unknown" and qv == str(canswers.get(key) or "unknown"):
            score += 0.25
    return score


class DoctorMemory:
    """读取本地病历并返回最相似的旧病例。"""

    def __init__(self, path: str | None, *, max_records: int = 300, limit: int = 3) -> None:
        self.path = path or ""
        self.max_records = max(1, int(max_records))
        self.limit = max(1, int(limit))

    def _load(self) -> list[dict]:
        if not self.path:
            return []
        try:
            with open(self.path, "r", encoding="utf-8", errors="replace") as fh:
                lines = [line for line in fh.readlines() if line.strip()]
        except OSError:
            return []
        out: list[dict] = []
        for line in lines[-self.max_records:]:
            try:
                value = json.loads(line)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict):
                out.append(value)
        return out

    def search(self, evidence: dict[str, Any], answers: dict[str, str] | None = None,
               *, cause: str = "", limit: int | None = None) -> list[dict[str, Any]]:
        """``evidence`` 是 Evidence 的字典（asdict）；``cause`` 是规则判断的根因代码。"""
        ev = evidence if isinstance(evidence, dict) else {}
        query = {
            "cause": str(cause or ev.get("cause") or ""),
            "features": {
                "portal_state": str(ev.get("portal_state") or ""),
                "probe_online": ev.get("probe_online"),
                "wifi_ok": ev.get("wifi_ok"),
                "target_ssid": str(ev.get("target_ssid") or ""),
                "current_ssid": str(ev.get("current_ssid") or ""),
            },
        }
        limit = max(1, int(limit or self.limit))
        scored: list[tuple[float, dict]] = []
        for rec in self._load():
            case = summarize_case(rec)
            if not case:
                continue
            score = _score(query, answers or {}, case)
            if score >= 3.0:
                case = dict(case)
                case["similarity"] = round(score, 2)
                scored.append((score, case))
        scored.sort(key=lambda item: (item[0], item[1].get("when", "")), reverse=True)
        return [case for _score_value, case in scored[:limit]]
