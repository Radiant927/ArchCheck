"""Domain analyst and reviewer agents.

Every function returns a plain dict and never raises for LLM failures: a broken
analyst only weakens its own domain summary, so one bad call cannot take down
the whole review. Rule ids and global ids produced by the model are filtered
against the engine slice it was given, which makes fabricated findings
impossible to surface.
"""
import json
import time
from typing import Any, Dict, List

from .. import config
from . import prompts


def _parse_json(text: Any) -> Dict[str, Any]:
    if not isinstance(text, str):
        return {}
    body = text.strip()
    if body.startswith("```"):
        body = "\n".join(line for line in body.splitlines()
                         if not line.strip().startswith("```")).strip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        parsed = json.loads(body[start:end + 1])
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _gids(findings: List[Dict[str, Any]]) -> set:
    out = set()
    for finding in findings:
        for gid in finding.get("element_global_ids") or []:
            if gid:
                out.add(str(gid))
    return out


def _rule_ids(items: List[Dict[str, Any]]) -> set:
    return {str(item.get("rule_id")) for item in items if item.get("rule_id")}


def _counts(findings: List[Dict[str, Any]]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for finding in findings:
        sev = str(finding.get("severity") or "Unknown")
        out[sev] = out.get(sev, 0) + 1
    return out


def _call(ctx, system: str, user: str, max_tokens: int) -> str:
    chat = getattr(ctx, "llm_chat", None)
    if not callable(chat):
        return ""
    try:
        return chat(system, user, max_tokens=max_tokens,
                    retries=config.MULTI_AGENT_LLM_RETRIES) or ""
    except TypeError:
        # Scripted test doubles may accept only (system, user) or lack retries.
        try:
            return chat(system, user, max_tokens=max_tokens) or ""
        except TypeError:
            try:
                return chat(system, user) or ""
            except Exception:
                return ""
        except Exception:
            return ""
    except Exception:
        return ""


def _degraded_analysis(domain: str, slice_data: Dict[str, Any],
                       status: str = "degraded") -> Dict[str, Any]:
    findings = slice_data.get("findings") or []
    counts = _counts(findings)
    top = []
    for finding in findings[:3]:
        top.append({
            "rule_id": finding.get("rule_id"),
            "severity": finding.get("severity"),
            "code_ref": finding.get("code_ref"),
            "explanation": finding.get("title") or finding.get("description") or "",
            "action": "",
        })
    if findings:
        headline = (f"{prompts.DOMAIN_ZH[domain]}域规则引擎判定 {len(findings)} 条问题"
                    f"（LLM 分析不可用，以下为引擎结果）")
    else:
        headline = f"{prompts.DOMAIN_ZH[domain]}域未发现规则引擎问题"
    digest = (f"{domain} 分析降级：{len(findings)} 条引擎问题，"
              f"{len(slice_data.get('not_checked') or [])} 项未检查")
    return {
        "agent": f"{domain}_analyst",
        "domain": domain,
        "status": status,
        "headline": headline,
        "top_findings": top,
        "not_checked": [item.get("rule_id") for item in slice_data.get("not_checked") or []
                        if item.get("rule_id")],
        "highlight_gids": [],
        "by_severity": counts,
        "digest": digest,
        "latency_ms": 0,
    }


def run_analyst(ctx, domain: str, slice_data: Dict[str, Any]) -> Dict[str, Any]:
    started = time.monotonic()
    budget = getattr(ctx, "budget", None)
    if budget is not None and not budget.try_consume():
        result = _degraded_analysis(domain, slice_data, status="budget_skipped")
        result["latency_ms"] = int((time.monotonic() - started) * 1000)
        return result

    findings = slice_data.get("findings") or []
    allowed_ids = _rule_ids(findings)
    allowed_gids = _gids(findings)
    allowed_gaps = _rule_ids(slice_data.get("not_checked") or [])

    text = _call(ctx, prompts.ANALYST_SYSTEM[domain],
                 json.dumps(slice_data, ensure_ascii=False, default=str),
                 config.MULTI_AGENT_ANALYST_MAX_TOKENS)
    parsed = _parse_json(text)
    if not parsed:
        result = _degraded_analysis(domain, slice_data)
        result["latency_ms"] = int((time.monotonic() - started) * 1000)
        return result

    top: List[Dict[str, Any]] = []
    for item in parsed.get("top_findings") or []:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("rule_id") or "")
        if rule_id not in allowed_ids:
            continue
        top.append({
            "rule_id": rule_id,
            "severity": item.get("severity"),
            "code_ref": item.get("code_ref"),
            "explanation": str(item.get("explanation") or "")[:600],
            "action": str(item.get("action") or "")[:400],
        })
        if len(top) >= 8:
            break

    not_checked = []
    for rule_id in parsed.get("not_checked") or []:
        rule_id = str(rule_id)
        if rule_id in allowed_gaps and rule_id not in not_checked:
            not_checked.append(rule_id)

    highlight_gids = []
    for gid in parsed.get("highlight_gids") or []:
        gid = str(gid)
        if gid in allowed_gids and gid not in highlight_gids:
            highlight_gids.append(gid)
        if len(highlight_gids) >= 100:
            break

    headline = str(parsed.get("headline") or "").strip()
    if not headline:
        headline = f"{prompts.DOMAIN_ZH[domain]}域分析完成：{len(findings)} 条引擎问题"
    digest = (f"{domain} 分析完成：{len(top)} 条重点，"
              f"{len(highlight_gids)} 个可高亮构件")
    return {
        "agent": f"{domain}_analyst",
        "domain": domain,
        "status": "ok",
        "headline": headline[:400],
        "top_findings": top,
        "not_checked": not_checked,
        "highlight_gids": highlight_gids,
        "by_severity": _counts(findings),
        "digest": digest,
        "latency_ms": int((time.monotonic() - started) * 1000),
    }


def _degraded_reviewer(self_review: Dict[str, Any]) -> Dict[str, Any]:
    conflicts = []
    for item in (self_review.get("conflicts") or [])[:8]:
        if isinstance(item, dict):
            conflicts.append({"title": item.get("title") or "跨专业冲突",
                              "why": "来自确定性 self_review 的结构化冲突记录"})
    manual = []
    for item in (self_review.get("suggestions") or [])[:8]:
        if isinstance(item, dict) and item.get("rule_id"):
            manual.append({"rule_id": item.get("rule_id"),
                           "reason": str(item.get("reason") or "待人工复核")[:400]})
    gaps = []
    for item in (self_review.get("gaps") or [])[:8]:
        if isinstance(item, dict) and item.get("id"):
            gaps.append({"rule_id": item.get("id"),
                         "reason": str(item.get("message") or item.get("description") or
                                       "模型缺少判定所需数据")[:400]})
    return {"conflicts": conflicts, "manual_review": manual, "evidence_gaps": gaps}


def run_reviewer(ctx, self_review: Dict[str, Any],
                 analyses: List[Dict[str, Any]]) -> Dict[str, Any]:
    started = time.monotonic()
    budget = getattr(ctx, "budget", None)
    if budget is not None and not budget.try_consume():
        data = _degraded_reviewer(self_review)
        data.update({"agent": "reviewer_agent", "status": "budget_skipped",
                     "digest": "复核降级：预算已用尽，仅回传 self_review 结构化内容",
                     "latency_ms": int((time.monotonic() - started) * 1000)})
        return data

    allowed_ids = set()
    for analysis in analyses:
        allowed_ids |= _rule_ids(analysis.get("top_findings") or [])
        allowed_ids |= {str(item) for item in analysis.get("not_checked") or []}
    allowed_ids |= _rule_ids(self_review.get("suggestions") or [])
    allowed_ids |= {str(item.get("id")) for item in self_review.get("gaps") or []
                    if item.get("id")}

    payload = {"self_review": self_review, "analyses": analyses}
    text = _call(ctx, prompts.REVIEWER_SYSTEM,
                 json.dumps(payload, ensure_ascii=False, default=str),
                 config.MULTI_AGENT_REVIEWER_MAX_TOKENS)
    parsed = _parse_json(text)
    if not parsed:
        data = _degraded_reviewer(self_review)
        data.update({"agent": "reviewer_agent", "status": "degraded",
                     "digest": "复核降级：回传 self_review 结构化内容",
                     "latency_ms": int((time.monotonic() - started) * 1000)})
        return data

    conflicts = []
    for item in parsed.get("conflicts") or []:
        if isinstance(item, dict) and item.get("title"):
            conflicts.append({"title": str(item.get("title"))[:300],
                              "why": str(item.get("why") or "")[:600]})
        if len(conflicts) >= 8:
            break

    manual = []
    for item in parsed.get("manual_review") or []:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("rule_id") or "")
        if rule_id not in allowed_ids:
            continue
        manual.append({"rule_id": rule_id,
                       "reason": str(item.get("reason") or "")[:400]})
        if len(manual) >= 8:
            break

    gaps = []
    for item in parsed.get("evidence_gaps") or []:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("rule_id") or "")
        if rule_id not in allowed_ids:
            continue
        gaps.append({"rule_id": rule_id,
                     "reason": str(item.get("reason") or "")[:400]})
        if len(gaps) >= 8:
            break

    digest = (f"复核完成：{len(conflicts)} 处冲突，{len(manual)} 条待人工复核，"
              f"{len(gaps)} 项证据缺口")
    return {"agent": "reviewer_agent", "status": "ok",
            "conflicts": conflicts, "manual_review": manual,
            "evidence_gaps": gaps, "digest": digest,
            "latency_ms": int((time.monotonic() - started) * 1000)}
