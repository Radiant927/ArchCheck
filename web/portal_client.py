"""Platform → AgentArts runtime adapter (competition phase 2).

The full Streamlit platform keeps its own IFC parsing (model QA + 3D geometry),
but the compliance verdict is produced by the multi-agent runtime behind the
same-origin portal:

    Streamlit upload → portal /api/invoke (SSE) → AgentArts agent action
                    → ReAct supervisor + 4 analysts + reviewer

The runtime and the platform ship the *same* deterministic core/engine.py, so
the runtime findings are authoritative while the local engine only supplies the
geometry-bearing issue objects the platform needs to draw plans / drive the 3D
viewer. Set ARCHCHECK_BACKEND=local to restore the purely local path.

IFC transport:
    ARCHCHECK_RUNTIME_IFC=path  local dev — the host runtime has the local file
                                hook enabled and reads the uploaded temp path.
    ARCHCHECK_RUNTIME_IFC=url   cloud — ifc_source must be an https presigned
                                URL (OBS); auto file upload is a later step.
"""
import json
import os
import urllib.request

import requests

PORTAL_URL = (os.environ.get("ARCHCHECK_PORTAL_URL", "") or "").rstrip("/")
_BACKEND = (os.environ.get("ARCHCHECK_BACKEND", "auto") or "auto").strip().lower()
_IFC_MODE = (os.environ.get("ARCHCHECK_RUNTIME_IFC", "path") or "path").strip().lower()

# Local-issue types produced by core/engine.py, in display bucket order.
_DISCIPLINE_TYPES = ("civil", "eee", "building", "structural", "mep",
                     "accessibility")


def portal_healthy() -> bool:
    if not PORTAL_URL:
        return False
    try:
        with urllib.request.urlopen(PORTAL_URL + "/api/health", timeout=2) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def backend_mode(healthy: bool) -> str:
    """'remote' when the review button should drive the multi-agent runtime."""
    if _BACKEND == "local":
        return "local"
    if not PORTAL_URL or not healthy:
        return "local"
    return "remote"  # explicit ARCHCHECK_BACKEND=local is the only remote opt-out


def remote_eligible(ifc_source: str, healthy: bool) -> bool:
    if backend_mode(healthy) != "remote" or not ifc_source:
        return False
    if _IFC_MODE == "url" and not str(ifc_source).lower().startswith("http"):
        return False
    return True


def _message(ifc_source: str, standard: str, language: str) -> str:
    std_name = ("中国 GB 标准" if standard == "cn" else "新加坡 Fire Code 标准")
    if _IFC_MODE == "url" or str(ifc_source).lower().startswith("http"):
        if language == "en":
            return f"Review this IFC model: {ifc_source}. Apply the {std_name}."
        return f"请审查这个 IFC 模型：{ifc_source}。使用{std_name}。"
    # local file hook (host runtime, never enabled on the cloud platform)
    if language == "en":
        return (f"Review this IFC model: {ifc_source}. The runtime local-file "
                "hook IFC_LOCAL_PATH=1 is enabled: pass this absolute path "
                "verbatim as ifc_url to load_ifc_model; do not require an https URL.")
    return (f"请审查这个 IFC 模型：{ifc_source}。说明：运行时本地文件钩子 "
            "IFC_LOCAL_PATH=1 已启用，请把该绝对路径原样作为 ifc_url 传给 "
            "load_ifc_model 工具，不要要求 https 链接。"
            f"使用{std_name}。")


def stream_agent_review(ifc_source, standard="sg", language="zh",
                        on_event=None, session_id=None, timeout_s=300):
    """Run the multi-agent review through the portal; return the final result.

    ``on_event(rec)`` receives each parsed SSE event (stage/trace) as it arrives.
    Raises RuntimeError on transport failure so the caller can fall back locally.
    """
    if not PORTAL_URL:
        raise RuntimeError("ARCHCHECK_PORTAL_URL is not set")
    sid = session_id or ("plat-" + os.urandom(8).hex())
    return _stream_agent(
        {"action": "agent", "stream": True, "session_id": sid,
         "message": _message(ifc_source, standard, language),
         "standard": standard, "language": language},
        sid, on_event, timeout_s)


def stream_agent_chat(message, session_id, language="zh", on_event=None,
                      timeout_s=180):
    """Continue the conversation in an existing runtime session.

    Reuses the session id of the review, so the runtime keeps the loaded model
    and the latest review result — no IFC link or re-upload needed.
    """
    if not PORTAL_URL:
        raise RuntimeError("ARCHCHECK_PORTAL_URL is not set")
    return _stream_agent(
        {"action": "agent", "stream": True, "session_id": session_id,
         "message": message, "language": language},
        session_id, on_event, timeout_s)


def _stream_agent(payload, sid, on_event, timeout_s):
    headers = {"Content-Type": "application/json", "X-Session-Id": sid}
    final = None
    try:
        with requests.post(PORTAL_URL + "/api/invoke", json=payload,
                           headers=headers, stream=True,
                           timeout=(10, timeout_s)) as resp:
            if resp.status_code != 200:
                raise RuntimeError(f"portal HTTP {resp.status_code}: {resp.text[:200]}")
            for raw in resp.iter_lines():
                if not raw:
                    continue
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:].strip())
                except ValueError:
                    continue
                if on_event:
                    on_event(ev)
                # The terminal message is the bare result envelope (no "event").
                if "event" not in ev and isinstance(ev.get("ok"), bool):
                    final = ev
    except requests.RequestException as exc:
        raise RuntimeError(f"runtime unreachable: {exc}") from exc
    if final is None:
        raise RuntimeError("stream ended without a result envelope")
    return final


def _synthesise_issue(rf: dict) -> dict:
    """Minimal issue when a runtime finding has no local geometry match."""
    return {
        "rule_id": rf.get("rule_id", ""),
        "type": rf.get("type", "civil"),
        "severity": rf.get("severity", "Medium"),
        "title": rf.get("title", rf.get("rule_id", "")),
        "description": rf.get("description", ""),
        "location": rf.get("location", ""),
        "floor_name": rf.get("floor_name", ""),
        "floor_id": rf.get("floor_id", ""),
        "code_ref": rf.get("code_ref", ""),
        "element_global_ids": rf.get("element_global_ids") or [],
        "review_status": rf.get("review_status"),
    }


def align_results(local: dict, runtime: dict):
    """Order/authorise local geometry-rich issues by the runtime findings.

    Returns the session-key map, or None when the runtime returned no findings
    (the caller should then present the deterministic local results directly).
    """
    findings = runtime.get("findings") if runtime else None
    if not findings:
        return None

    pool = {}
    by_rule = {}
    for iss in local.get("all_issues", []):
        pool.setdefault((iss.get("rule_id"), iss.get("floor_id"),
                         iss.get("location")), []).append(iss)
        by_rule.setdefault(iss.get("rule_id"), []).append(iss)

    consumed = set()
    displayed = []

    def _claim(candidates):
        for iss in candidates:
            if id(iss) not in consumed:
                consumed.add(id(iss))
                return iss
        return None

    for rf in findings:
        rid = rf.get("rule_id")
        issue = _claim(pool.get((rid, rf.get("floor_id"), rf.get("location")), []))
        if issue is None and rf.get("element_global_ids"):
            gids = {str(g) for g in rf["element_global_ids"]}
            issue = _claim(i for i in by_rule.get(rid, [])
                           if gids & {str(g) for g in (i.get("element_global_ids") or [])})
        if issue is None:
            issue = _claim(by_rule.get(rid, []))
        if issue is None:
            issue = _synthesise_issue(rf)
        elif rf.get("element_global_ids") and not issue.get("element_global_ids"):
            # local geometry-rich issues carry no gids; borrow the runtime's so
            # the platform can locate the exact element in 3D.
            issue = dict(issue, element_global_ids=list(rf["element_global_ids"]))
        displayed.append(issue)

    buckets = {t: [] for t in _DISCIPLINE_TYPES}
    for iss in displayed:
        t = iss.get("type")
        buckets.setdefault(t, []).append(iss) if t in buckets else None
        if t not in buckets:
            buckets.setdefault(t, []).append(iss)

    kept_keys = {(i.get("floor_id"), i.get("location"))
                 for i in displayed if i.get("type") in ("civil", "eee")}
    conflicts = [c for c in local.get("conflicts", [])
                 if (c.get("floor_id"), c.get("location")) in kept_keys]

    return {
        "civil_results": buckets.get("civil", []),
        "eee_results": buckets.get("eee", []),
        "building_results": buckets.get("building", []),
        "structural_results": buckets.get("structural", []),
        "mep_results": buckets.get("mep", []),
        "accessibility_results": buckets.get("accessibility", []),
        "all_issues": displayed,
        "conflicts": conflicts,
        # platform-only capabilities stay local (risk prediction / MEP clashes)
        "predictive_results": local.get("predictive_results", []),
        "predictive_ranking": local.get("predictive_ranking", []),
        "predictive_monitor": local.get("predictive_monitor", {}),
        "coverage_findings": local.get("coverage_findings", []),
        "clash_candidates": local.get("clash_candidates", []),
        "discipline_checked": local.get("discipline_checked", {}),
        "discipline_notes": local.get("discipline_notes", {}),
    }
