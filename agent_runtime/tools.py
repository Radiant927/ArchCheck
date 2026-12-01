"""Deterministic tools exposed to the ReAct orchestrator (task list block 2).

Hard contract — the competition guardrail:
  * The LLM only chooses tools and arguments. No tool here contains a
    compliance judgment; every verdict comes from core.engine's rule engine.
  * Every tool returns the uniform envelope ``{"ok", "data", "digest"}``;
    ``digest`` is a short, trace-safe summary (never a signed URL).
  * ``self_review`` is structurally isolated: it receives deep copies and its
    return value contains only ``suggestions / gaps / conflicts`` — there is
    no path that rewrites an engine finding.
"""
import copy
import gzip
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from agents.arbitrator import _retrieve_evidence
from agents.enricher import enrich_review_data
from agents.reviewer import review_issues
from bim.parser import build_review_data, parse_ifc
from core import engine, i18n

from . import config, engine_guard, llm_guard, obs_store
from .multi import agents as multi_agents
from .multi.prompts import DOMAIN_ZH, DOMAINS as MULTI_DOMAINS
from .pipeline import _finding

DOMAINS = ("fire", "eee", "mep", "structural", "all")
_STANDARDS = tuple(sid for sid, _ in engine.list_standards()) or ("cn", "sg")

# Agent-facing domain -> engine issue ``type`` prefixes. "fire" covers both
# room/door fire rules (civil) and whole-building fire requirements.
_DOMAIN_TYPES = {
    "fire": {"civil", "building"},
    "eee": {"eee"},
    "mep": {"mep"},
    "structural": {"structural"},
    "all": None,
}

# Optional corpus preference for search_spec; applied softly so a domain with
# no matching document still returns evidence from the rest of the free KB.
_DOMAIN_HINTS = {
    "fire": ("fire", "防火", "消防", "gb_55037"),
    "eee": ("electric", "电气"),
    "mep": ("pipe", "duct", "管道", "风管", "sustainability"),
    "structural": ("struct", "结构", "buildability", "building_control"),
}


class ToolError(RuntimeError):
    """Caller (the LLM) misuse: unknown tool, bad arguments, wrong order."""


def _envelope(ok: bool, data: Dict[str, Any], digest: str) -> Dict[str, Any]:
    return {"ok": ok, "data": data, "digest": digest}


def _redact_url(url: str) -> str:
    """Host + object key only; query string (signatures/tokens) dropped."""
    try:
        p = urlparse(url)
        return f"{p.netloc}{p.path}"
    except Exception:
        return "<unparseable-url>"


# ---------------------------------------------------------------------------
# Session-scoped state
# ---------------------------------------------------------------------------
@dataclass
class AgentState:
    model: Optional[Dict[str, Any]] = None       # sha256, path, project, qa
    bdata: Optional[Dict[str, Any]] = None       # in-memory parsed model
    last_review: Optional[Dict[str, Any]] = None # domain/standard + engine results
    last_highlight: Optional[Dict[str, Any]] = None  # directive for the viewer
    last_self_review: Optional[Dict[str, Any]] = None  # hard-isolated self_review data
    last_analyses: Optional[List[Dict[str, Any]]] = None  # domain analyst outputs


class ToolContext:
    """One context per gateway session; shared across the conversation turns."""

    def __init__(self, store, session_id: str, lang: str = "zh"):
        self.store = store
        self.session_id = session_id
        self.lang = lang or config.DEFAULT_LANGUAGE
        self.state = AgentState()
        self.workdir = store.session_dir(session_id) / "agent"
        self.workdir.mkdir(parents=True, exist_ok=True)
        # Injected by the Orchestrator in multi-agent mode; None in standalone
        # tool calls/tests so the specialist agents degrade deterministically.
        self.llm_chat = None
        self.budget = None
        self.on_event = None

    def _persist_pointer(self) -> None:
        """Write the lightweight agent_state pointer into session.json (4.1)."""
        data = self.store.load_session(self.session_id)
        pointer = {"updated": int(time.time())}
        if self.state.model:
            m = self.state.model
            pointer["model"] = {
                "sha256": m.get("sha256"), "project": m.get("project"),
                "qa_score": (m.get("qa") or {}).get("score"),
                "source": m.get("source"), "cache_path": m.get("path"),
            }
        if self.state.last_review:
            r = self.state.last_review
            pointer["last_review"] = {
                "domain": r.get("domain"), "standard": r.get("standard"),
                "issue_count": r.get("issue_count"), "ts": r.get("ts"),
            }
        data["agent_state"] = pointer
        self.store.save_session(self.session_id, data)


# ---------------------------------------------------------------------------
# Tool 1: load_ifc_model
# ---------------------------------------------------------------------------
def _model_cache_dir(root):
    d = root / "_model_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_read(root, sha256: str):
    """Cross-session parsed-model cache; None on miss/corruption."""
    p = _model_cache_dir(root) / f"{sha256}.json.gz"
    if not p.exists():
        return None
    try:
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) and data.get("bdata") else None
    except Exception:
        return None


def _cache_write(root, sha256: str, bdata: Dict[str, Any], qa: Dict[str, Any],
                 project: str) -> None:
    d = _model_cache_dir(root)
    tmp = d / f"{sha256}.tmp"
    try:
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump({"bdata": bdata, "qa": qa, "project": project}, fh,
                      ensure_ascii=False)
        os.replace(tmp, d / f"{sha256}.json.gz")
        files = sorted(d.glob("*.json.gz"),
                       key=lambda x: x.stat().st_mtime, reverse=True)
        for old in files[config.MODEL_CACHE_MAX:]:
            old.unlink(missing_ok=True)
    except Exception:
        pass


def load_ifc_model(ctx: ToolContext, arguments: Dict[str, Any]) -> Dict[str, Any]:
    url = (arguments.get("ifc_url") or "").strip()
    if not url:
        raise ToolError("缺少必填参数 ifc_url")

    llm_guard.begin()
    try:
        ifc_path, sha256, nbytes = obs_store.download_ifc(
            url, ctx.workdir / "models", ctx.session_id, ctx.store
        )
        if ctx.state.model and ctx.state.model.get("sha256") == sha256 \
                and ctx.state.bdata is not None:
            # Same-session follow-up: download cache + parsed model reused (4.2).
            m = ctx.state.model
            return _envelope(
                True,
                {"cached": True, "sha256": sha256, "project": m.get("project"),
                 "floors": len((ctx.state.bdata or {}).get("floors", [])),
                 "qa_score": (m.get("qa") or {}).get("score")},
                f"模型已在会话缓存中（{m.get('project') or sha256[:8]}），无需重复解析",
            )

        cached = _cache_read(ctx.store.root, sha256)
        if cached:
            bdata = cached["bdata"]
            qa = cached.get("qa") or {}
            project = cached.get("project") or bdata.get("project_name") or ""
            ctx.state.bdata = bdata
            ctx.state.model = {"sha256": sha256, "path": str(ifc_path),
                               "project": project, "qa": qa, "nbytes": nbytes,
                               "source": _redact_url(url), "cache": "disk"}
            ctx.state.last_review = None
            ctx.state.last_highlight = None
            ctx.state.last_self_review = None
            ctx.state.last_analyses = None
            ctx._persist_pointer()
            data = {
                "cached": True, "sha256": sha256, "project": project,
                "size_mb": round(nbytes / 1048576, 2),
                "floors": len(bdata.get("floors", [])),
                "qa_score": qa.get("score"), "qa_stats": qa.get("stats", {}),
            }
            return _envelope(
                True, data,
                f"已从模型缓存加载 {project or sha256[:8]}：{data['floors']} 层，"
                f"QA {qa.get('score', 0)}/100，{data['size_mb']} MB（跳过解析）",
            )

        with engine_guard.review_slot():
            struct = parse_ifc(str(ifc_path))
            qa = struct.get("qa") or {}
            if qa.get("fatal"):
                reason = qa.get("reason") or qa.get("summary") or "模型可用性检查未通过"
                ctx.state.model = {"sha256": sha256, "path": str(ifc_path),
                                   "qa": qa, "project": "", "source": _redact_url(url)}
                ctx._persist_pointer()
                return _envelope(
                    False,
                    {"qa": qa, "reason": reason},
                    f"模型未通过可用性检查（QA {qa.get('score', 0)}/100），审查中止",
                )
            bdata = build_review_data(struct)
            if bdata.get("source") == "ifc":
                enrich_review_data(bdata)

        project = bdata.get("project_name") or struct.get("project_name") or ""
        ctx.state.bdata = bdata
        ctx.state.model = {
            "sha256": sha256, "path": str(ifc_path), "project": project,
            "qa": qa, "nbytes": nbytes, "source": _redact_url(url),
        }
        ctx.state.last_review = None
        ctx.state.last_highlight = None
        ctx.state.last_self_review = None
        ctx.state.last_analyses = None
        ctx._persist_pointer()
        _cache_write(ctx.store.root, sha256, bdata, qa, project)
        data = {
            "cached": False, "sha256": sha256, "project": project,
            "size_mb": round(nbytes / 1048576, 2),
            "floors": len(bdata.get("floors", [])),
            "qa_score": qa.get("score"), "qa_stats": qa.get("stats", {}),
        }
        return _envelope(
            True, data,
            f"已加载模型 {project or sha256[:8]}：{data['floors']} 层，"
            f"QA {qa.get('score', 0)}/100，{data['size_mb']} MB",
        )
    except Exception as exc:
        return _envelope(False, {"error": f"{type(exc).__name__}: {exc}"},
                         f"模型加载失败：{type(exc).__name__}")


# ---------------------------------------------------------------------------
# Tool 2: search_spec
# ---------------------------------------------------------------------------
def search_spec(ctx: ToolContext, arguments: Dict[str, Any]) -> Dict[str, Any]:
    query = (arguments.get("query") or "").strip()
    if not query:
        raise ToolError("缺少必填参数 query")
    domain = (arguments.get("domain") or "all").lower()
    if domain not in DOMAINS:
        raise ToolError(f"domain 必须是 {DOMAINS} 之一")

    evidence = _retrieve_evidence(query, top_k=5)
    hints = _DOMAIN_HINTS.get(domain)
    if hints and evidence:
        preferred = [e for e in evidence
                     if any(h in e.get("doc", "").lower() for h in hints)]
        if preferred:
            evidence = preferred

    data = {
        "query": query, "domain": domain,
        "evidence": [{"doc": e.get("doc"), "score": e.get("score"),
                      "snippet": e.get("text", "")[:300]} for e in evidence],
    }
    docs = ", ".join(sorted({e.get("doc", "?") for e in evidence})) or "无匹配语料"
    return _envelope(
        True, data,
        f"规范库检索到 {len(evidence)} 条片段，出处：{docs}",
    )


# ---------------------------------------------------------------------------
# Tool 3: run_rule_check
# ---------------------------------------------------------------------------
def _filter_by_domain(issues: List[Dict[str, Any]], domain: str) -> List[Dict[str, Any]]:
    types = _DOMAIN_TYPES.get(domain)
    if types is None:
        return list(issues)
    return [i for i in issues if i.get("type") in types]


def run_rule_check(ctx: ToolContext, arguments: Dict[str, Any]) -> Dict[str, Any]:
    if ctx.state.bdata is None:
        raise ToolError("尚未加载模型，请先调用 load_ifc_model")
    domain = (arguments.get("domain") or "all").lower()
    if domain not in DOMAINS:
        raise ToolError(f"domain 必须是 {DOMAINS} 之一")
    standard = (arguments.get("standard") or config.DEFAULT_STANDARD).lower()
    if _STANDARDS and standard not in _STANDARDS:
        raise ToolError(f"standard 必须是 {_STANDARDS} 之一")

    llm_guard.begin()
    with engine_guard.review_slot():
        engine.set_standard(standard)
        i18n.set_language(ctx.lang)
        results = engine.run_full_review(ctx.state.bdata)
        review_issues(results.get("all_issues", []))

    scoped = _filter_by_domain(results.get("all_issues", []), domain)
    not_checked = _filter_by_domain(results.get("coverage_findings", []), domain)
    conflicts = _filter_by_domain(results.get("conflicts", []), domain) \
        if domain != "all" else results.get("conflicts", [])

    findings = [_finding(i) for i in scoped[: config.MAX_FINDINGS]]
    truncated = len(scoped) > config.MAX_FINDINGS
    by_severity: Dict[str, int] = {}
    for i in scoped:
        sev = str(i.get("severity") or "Unknown")
        by_severity[sev] = by_severity.get(sev, 0) + 1

    ctx.state.last_review = {
        "domain": domain, "standard": standard, "ts": int(time.time()),
        "results": results, "issue_count": len(scoped),
        "findings": findings,
    }
    ctx.state.last_highlight = None
    ctx.state.last_self_review = None
    ctx.state.last_analyses = None
    ctx._persist_pointer()

    data = {
        "domain": domain, "standard": standard,
        "issue_count": len(scoped), "by_severity": by_severity,
        "not_checked_count": len(not_checked),
        "conflict_count": len(conflicts),
        "findings_truncated": truncated,
        "findings": findings,
        "not_checked": [_finding(i) for i in not_checked[:20]],
    }
    digest = (
        f"{standard} 标准·{domain} 审查完成：{len(scoped)} 条问题"
        f"（{', '.join(f'{k} {v}' for k, v in sorted(by_severity.items())) or '无'}），"
        f"未检查 {len(not_checked)} 项，跨专业冲突 {len(conflicts)} 处"
    )
    return _envelope(True, data, digest)


# ---------------------------------------------------------------------------
# Tool 4: self_review (hard-isolated, approval point 2)
# ---------------------------------------------------------------------------
def self_review(ctx: ToolContext, arguments: Dict[str, Any]) -> Dict[str, Any]:
    if ctx.state.last_review is None:
        raise ToolError("尚无审查结果，请先调用 run_rule_check")
    review = ctx.state.last_review
    results = copy.deepcopy(review["results"])     # read-only copy: engine output never mutated
    bdata = copy.deepcopy(ctx.state.bdata)
    findings_src = copy.deepcopy(review.get("findings") or [])

    # gaps (a): model usability warnings/errors from the QA gate
    qa = (ctx.state.model or {}).get("qa") or {}
    gaps = [
        {"source": "qa", "level": c.get("level"), "id": c.get("id"),
         "message": c.get("message") if ctx.lang == "zh" else c.get("message_en")}
        for c in qa.get("checks", []) if c.get("level") in ("warn", "error")
    ]
    # gaps (b): rules that could not judge because the model lacks the field
    for cov in results.get("coverage_findings", [])[:20]:
        gaps.append({"source": "coverage", "id": cov.get("rule_id"),
                     "title": cov.get("title"), "severity": cov.get("severity"),
                     "description": cov.get("description")})

    # cross-discipline conflicts (structured engine output only)
    conflicts = [
        {"title": c.get("title"), "floor_name": c.get("floor_name"),
         "location": c.get("location"), "related_issues": c.get("related_issues")}
        for c in results.get("conflicts", [])
    ]

    # pending arbitration suggestions — capped, always status=pending
    llm_guard.begin()
    suggestions: List[Dict[str, Any]] = []
    seen = set()
    with engine_guard.review_slot():
        for issue in findings_src:
            rule_id = issue.get("rule_id")
            if not rule_id or rule_id in seen:
                continue
            rule = engine.find_rule(rule_id)
            if not rule or not (rule.get("arbitration") or {}).get("required"):
                continue
            seen.add(rule_id)
            suggestion = engine.arbitrate_finding(issue, rule, bdata)
            if suggestion:
                suggestion.setdefault("status", "pending")
                suggestions.append(suggestion)
            if len(suggestions) >= config.MAX_ARBITRATIONS:
                break

    data = {"suggestions": suggestions, "gaps": gaps, "conflicts": conflicts}
    ctx.state.last_self_review = data
    digest = (
        f"自省完成：{len(suggestions)} 条待人工仲裁建议、"
        f"{len(gaps)} 项数据缺口、{len(conflicts)} 处跨专业冲突"
    )
    return _envelope(True, data, digest)


# ---------------------------------------------------------------------------
# Tool 5: highlight_component — viewer directive, never a verdict
# ---------------------------------------------------------------------------
MAX_HIGHLIGHT_IDS = 500


def highlight_component(ctx: ToolContext, arguments: Dict[str, Any]) -> Dict[str, Any]:
    raw_ids = arguments.get("global_ids") or []
    rule_ids = arguments.get("rule_ids") or []
    if isinstance(raw_ids, str):
        raw_ids = [raw_ids]
    if isinstance(rule_ids, str):
        rule_ids = [rule_ids]

    ids = [str(i).strip() for i in raw_ids if str(i).strip()]
    if rule_ids:
        if ctx.state.last_review is None:
            raise ToolError("按 rule_ids 高亮需要先调用 run_rule_check 得到审查结果")
        wanted = {str(r) for r in rule_ids}
        for f in ctx.state.last_review.get("findings") or []:
            if f.get("rule_id") in wanted:
                ids.extend(str(g) for g in (f.get("element_global_ids") or []) if g)

    seen = set()
    gids = []
    for g in ids:
        if g not in seen:
            seen.add(g)
            gids.append(g)
    if not gids:
        raise ToolError("没有可高亮的构件：请传 global_ids，或传含构件问题的 rule_ids")
    gids = gids[:MAX_HIGHLIGHT_IDS]
    ctx.state.last_highlight = {"global_ids": gids, "ts": int(time.time())}
    return _envelope(
        True, {"global_ids": gids, "count": len(gids)},
        f"已下发高亮指令至三维视图（{len(gids)} 个构件）",
    )


# ---------------------------------------------------------------------------
# Tool 6/7: single-runtime multi-agent consultation
#
# The specialists are LLM agents with NO verdict tools and NO write access to
# engine state: they only explain the deterministic review slice they receive.
# Rule ids / global ids they emit are validated against that slice inside
# multi.agents, so a fabricated finding can never reach the response.
# ---------------------------------------------------------------------------
def slice_review(review: Dict[str, Any], domain: str) -> Dict[str, Any]:
    """Read-only domain slice of the last review (findings are already
    serialized by pipeline._finding; coverage/conflicts are raw engine rows)."""
    results = review.get("results") or {}
    findings = _filter_by_domain(review.get("findings") or [], domain)
    not_checked = _filter_by_domain(results.get("coverage_findings") or [], domain)
    conflicts_raw = results.get("conflicts") or []
    conflicts = (conflicts_raw if domain == "all"
                 else _filter_by_domain(conflicts_raw, domain))
    by_severity: Dict[str, int] = {}
    for finding in findings:
        sev = str(finding.get("severity") or "Unknown")
        by_severity[sev] = by_severity.get(sev, 0) + 1
    return {
        "domain": domain,
        "findings": findings,
        "not_checked": [_finding(i) for i in not_checked[:20]],
        "conflicts": conflicts[:10],
        "by_severity": by_severity,
    }


def _empty_analysis(domain: str, slice_data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "agent": f"{domain}_analyst", "domain": domain, "status": "no_findings",
        "headline": f"{DOMAIN_ZH[domain]}域未发现规则引擎问题",
        "top_findings": [],
        "not_checked": [item.get("rule_id") for item in slice_data["not_checked"]
                        if item.get("rule_id")],
        "highlight_gids": [], "by_severity": {},
        "digest": f"{domain} 无规则引擎问题，跳过 LLM 分析", "latency_ms": 0,
    }


def _trace_of(analysis: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "agent": analysis.get("agent"), "domain": analysis.get("domain"),
        "status": analysis.get("status"), "digest": analysis.get("digest", ""),
        "latency_ms": analysis.get("latency_ms", 0),
    }


def analyse_domains(ctx: ToolContext, arguments: Dict[str, Any]) -> Dict[str, Any]:
    if ctx.state.last_review is None:
        raise ToolError("尚无审查结果，请先调用 run_rule_check")
    review = ctx.state.last_review
    slices = {domain: slice_review(review, domain) for domain in MULTI_DOMAINS}
    active = [domain for domain, data in slices.items() if data["findings"]]

    analyses: List[Dict[str, Any]] = []
    if not active or not getattr(ctx, "llm_chat", None):
        for domain in MULTI_DOMAINS:
            if slices[domain]["findings"]:
                analyses.append(multi_agents.run_analyst(ctx, domain, slices[domain]))
            else:
                analyses.append(_empty_analysis(domain, slices[domain]))
    else:
        workers = max(1, min(config.MULTI_AGENT_WORKERS, len(active)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(multi_agents.run_analyst, ctx, domain, slices[domain]): domain
                for domain in active
            }
            by_domain: Dict[str, Dict[str, Any]] = {}
            for future in as_completed(futures):
                domain = futures[future]
                try:
                    by_domain[domain] = future.result()
                except Exception as exc:  # specialist isolation: one failure stays local
                    by_domain[domain] = multi_agents._degraded_analysis(
                        domain, slices[domain], status="failed")
                    by_domain[domain]["digest"] = (
                        f"{domain} 分析失败：{type(exc).__name__}，已降级为引擎摘要")
        for domain in MULTI_DOMAINS:
            analyses.append(by_domain[domain] if domain in by_domain
                            else _empty_analysis(domain, slices[domain]))

    ctx.state.last_analyses = analyses
    agent_traces = [_trace_of(analysis) for analysis in analyses]
    degraded = sum(1 for analysis in analyses
                   if analysis.get("status") in ("degraded", "budget_skipped", "failed"))
    digest = (f"多专业域分析完成：{len(active)} 个域启动分析 Agent，"
              f"{len(analyses) - len(active)} 个域无问题跳过"
              + (f"，{degraded} 个域降级" if degraded else ""))
    return _envelope(
        True,
        {"domain_summaries": analyses, "active_domains": active,
         "agent_traces": agent_traces},
        digest,
    )


def consult_reviewer(ctx: ToolContext, arguments: Dict[str, Any]) -> Dict[str, Any]:
    if ctx.state.last_self_review is None:
        raise ToolError("尚无自省结果，请先调用 self_review")
    if not ctx.state.last_analyses:
        raise ToolError("尚无专业域分析，请先调用 analyse_domains")

    output = multi_agents.run_reviewer(
        ctx, ctx.state.last_self_review, ctx.state.last_analyses)
    agent_trace = _trace_of(output)
    data = {
        "conflicts": output.get("conflicts", []),
        "manual_review": output.get("manual_review", []),
        "evidence_gaps": output.get("evidence_gaps", []),
        "status": output.get("status"),
        "agent_traces": [agent_trace],
    }
    return _envelope(True, data, output.get("digest", "复核完成"))


# ---------------------------------------------------------------------------
# Schema + handler registry (single source of truth for the orchestrator)
# ---------------------------------------------------------------------------
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "load_ifc_model",
            "description": "从 OBS 预签名链接下载并解析 IFC 建筑模型，执行模型可用性检查，"
                           "结果缓存到当前会话。审查流程的第一步必须先加载模型。",
            "parameters": {
                "type": "object",
                "properties": {
                    "ifc_url": {"type": "string",
                                "description": "IFC 文件的 OBS 预签名下载链接（https）"},
                },
                "required": ["ifc_url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_spec",
            "description": "在本地规范条文库（免费法规语料）中检索条文片段与出处文件名，"
                           "用于回答规范原文类问题；不产生任何合规判定。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词或条文问题（中文）"},
                    "domain": {"type": "string", "enum": list(DOMAINS),
                               "description": "专业域：fire 消防 / eee 电气 / mep 水暖通 / "
                                              "structural 结构 / all 全部"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_rule_check",
            "description": "调用确定性规则引擎对已加载模型执行合规审查，返回结构化问题清单。"
                           "合规判定只能由本工具产生，不能由你自行分析下结论。",
            "parameters": {
                "type": "object",
                "properties": {
                    "domain": {"type": "string", "enum": list(DOMAINS),
                               "description": "审查专业域：fire 消防 / eee 电气 / mep 水暖通 / "
                                              "structural 结构 / all 全专业"},
                    "standard": {"type": "string", "enum": list(_STANDARDS),
                                 "description": "规则标准集，如 cn 中国标准 / sg 新加坡标准"},
                },
                "required": ["domain"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "self_review",
            "description": "对最近一次审查结果做自省：数据缺口、跨专业冲突、待人工仲裁建议。"
                           "只输出建议（pending），不会修改规则引擎的任何判定。",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["last"],
                              "description": "自省范围，目前仅支持最近一次审查结果"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "highlight_component",
            "description": "把指定构件高亮到三维视图。可直接传 global_ids，或传 rule_ids "
                           "从最近一次审查结果中取出涉及构件。只下发高亮指令，不等待渲染结果。",
            "parameters": {
                "type": "object",
                "properties": {
                    "global_ids": {"type": "array", "items": {"type": "string"},
                                   "description": "要高亮的构件 IFC GlobalId 列表"},
                    "rule_ids": {"type": "array", "items": {"type": "string"},
                                 "description": "规则编号列表；按最近审查结果里这些规则"
                                                "涉及的构件高亮（需先审查）"},
                },
                "required": [],
            },
        },
    },
]

_MULTI_EXTRA_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "analyse_domains",
            "description": "多智能体协作工具：对最近一次全专业审查结果，并行启动消防/电气/"
                           "水暖通/结构四个专业域分析 Agent，返回各域结构化解释、整改建议与"
                           "可高亮构件。分析 Agent 没有判定权，不能修改规则引擎结论。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "consult_reviewer",
            "description": "多智能体协作工具：请求复核 Agent 基于 self_review 与各域分析，"
                           "解释跨专业冲突、待人工复核项与证据缺口。必须在 analyse_domains "
                           "之后调用，整个任务只调用一次。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]

# Single-agent mode exposes TOOL_SCHEMAS (5 tools); multi-agent mode adds the
# two specialist-consultation tools. The handler registry always contains both
# so forced multi-agent calls work even when the LLM never saw the schema.
MULTI_TOOL_SCHEMAS = TOOL_SCHEMAS + _MULTI_EXTRA_SCHEMAS

_HANDLERS = {
    "load_ifc_model": load_ifc_model,
    "search_spec": search_spec,
    "run_rule_check": run_rule_check,
    "self_review": self_review,
    "highlight_component": highlight_component,
    "analyse_domains": analyse_domains,
    "consult_reviewer": consult_reviewer,
}

def call_tool(ctx: ToolContext, name: str, arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Dispatch one tool call. ToolError is raised for caller misuse so the
    orchestrator can feed the message back to the model; handlers themselves
    catch execution errors and return ``ok=False`` envelopes."""
    handler = _HANDLERS.get(name)
    if handler is None:
        raise ToolError(f"未知工具：{name}")
    args = arguments or {}
    if not isinstance(args, dict):
        raise ToolError("工具参数必须是 JSON 对象")
    return handler(ctx, args)
