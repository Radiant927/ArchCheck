"""Headless review pipeline: download → parse → enrich → rules → report → upload."""
import json
import time
import traceback
from collections import Counter
from typing import Callable, Dict, Optional

import llm.client as llm
from agents.enricher import enrich_review_data
from agents.reviewer import review_issues
from bim.parser import build_review_data, parse_ifc
from core import engine, i18n

from . import advice, config, engine_guard, llm_guard, obs_store, render
from .schemas import AgentRequest

Progress = Optional[Callable[[str, Dict], None]]


def _emit(progress: Progress, stage: str, **detail) -> None:
    if not progress:
        return
    try:
        progress(stage, detail)
    except Exception:
        pass


def _finding(issue: Dict) -> Dict:
    keys = ("rule_id", "type", "severity", "title", "description", "location",
            "floor_name", "floor_id", "code_ref", "review_status", "review_evidence",
            "element_global_ids")
    out = {k: issue.get(k) for k in keys if issue.get(k) is not None}
    if issue.get("arbitration"):
        out["arbitration"] = issue["arbitration"]
    return out


def _arbitrate(results: Dict, bdata: Dict, limit: int) -> int:
    seen = set()
    count = 0
    for issue in results.get("all_issues", []):
        rule_id = issue.get("rule_id")
        if not rule_id or rule_id in seen:
            continue
        rule = engine.find_rule(rule_id)
        if not rule or not (rule.get("arbitration") or {}).get("required"):
            continue
        seen.add(rule_id)
        suggestion = engine.arbitrate_finding(issue, rule, bdata)
        if suggestion:
            issue["arbitration"] = suggestion
        count += 1
        if count >= limit:
            break
    return count


def run_review(store, session_id: str, job_id: str, req: AgentRequest,
               progress: Progress = None) -> Dict:
    started = time.time()
    timings: Dict[str, float] = {}
    warnings = []
    lang = req.language or config.DEFAULT_LANGUAGE
    workdir = store.job_dir(session_id, job_id)

    store.update_job(session_id, job_id, status="running", stage="download")
    _emit(progress, "download")

    t0 = time.time()
    ifc_path, sha256, nbytes = obs_store.download_ifc(
        req.ifc_url, workdir, session_id, store, progress=progress
    )
    timings["download"] = round(time.time() - t0, 2)
    if nbytes > config.WARN_IFC_MB * 1024 * 1024:
        warnings.append(
            f"模型较大（{nbytes / 1048576:.1f} MB），在 2vCPU 运行时上解析可能需要数分钟。"
            if lang == "zh" else
            f"Large model ({nbytes / 1048576:.1f} MB); parsing on 2 vCPU may take minutes."
        )

    llm_guard.begin()
    truncated = False
    with engine_guard.review_slot():
        store.update_job(session_id, job_id, stage="parse")
        _emit(progress, "parse")

        t0 = time.time()
        std = engine.set_standard(req.standard)
        lang = req.language or (std.get("meta") or {}).get("language") or lang
        i18n.set_language(lang)
        struct = parse_ifc(str(ifc_path))
        qa = struct.get("qa") or {}
        timings["parse"] = round(time.time() - t0, 2)
        _emit(progress, "qa", score=qa.get("score"), fatal=bool(qa.get("fatal")))

        if qa.get("fatal"):
            result = _blocked_result(session_id, job_id, qa, timings, lang)
            store.save_result(session_id, job_id, result)
            return result

        store.update_job(session_id, job_id, stage="enrich")
        _emit(progress, "enrich")
        t0 = time.time()
        bdata = build_review_data(struct)
        if bdata.get("source") == "ifc":
            enrich_review_data(bdata)
        timings["enrich"] = round(time.time() - t0, 2)

        store.update_job(session_id, job_id, stage="rules")
        _emit(progress, "rules")
        t0 = time.time()
        results = engine.run_full_review(bdata)
        timings["rules"] = round(time.time() - t0, 2)

        t0 = time.time()
        review_issues(results.get("all_issues", []))
        timings["review"] = round(time.time() - t0, 2)

        arbitrated = 0
        if req.arbitrate:
            t0 = time.time()
            arbitrated = _arbitrate(results, bdata, config.MAX_ARBITRATIONS)
            timings["arbitrate"] = round(time.time() - t0, 2)
            if arbitrated >= config.MAX_ARBITRATIONS:
                warnings.append(
                    f"仲裁已按上限处理 {arbitrated} 条规则。"
                    if lang == "zh" else
                    f"Arbitration capped at {arbitrated} rules."
                )

        store.update_job(session_id, job_id, stage="render")
        _emit(progress, "render")
        t0 = time.time()
        images, truncated = render.annotate_floors(bdata, results)
        timings["render"] = round(time.time() - t0, 2)
        if truncated:
            warnings.append(
                f"仅渲染前 {config.MAX_RENDER_FLOORS} 层平面图。"
                if lang == "zh" else
                f"Only the first {config.MAX_RENDER_FLOORS} floors were rendered."
            )

        store.update_job(session_id, job_id, stage="report")
        _emit(progress, "report")
        t0 = time.time()
        std_meta = std.get("meta") or engine.STD_META
        report_html = render.build_report(bdata, results, std_meta, images)
        timings["report"] = round(time.time() - t0, 2)
        render.save_artifacts(workdir, images, report_html)

    all_issues = results.get("all_issues", [])
    findings = [_finding(i) for i in all_issues[: config.MAX_FINDINGS]]
    if len(all_issues) > config.MAX_FINDINGS:
        warnings.append(
            f"响应仅返回前 {config.MAX_FINDINGS} 条问题，完整清单见报告。"
            if lang == "zh" else
            f"Only the first {config.MAX_FINDINGS} findings are returned; see the report."
        )

    summary = {
        "project": bdata.get("project_name") or struct.get("project_name") or "",
        "qa_score": qa.get("score"),
        "findings": len(all_issues),
        "by_severity": dict(Counter(str(i.get("severity") or "Unknown")
                                    for i in all_issues)),
        "by_discipline": dict(Counter(str(i.get("type") or "other")
                                      for i in all_issues)),
    }
    usage = llm_guard.usage()
    degraded = bool(usage.get("degraded")) or not llm.available()
    if not llm.available():
        warnings.append(
            "LLM 未配置或不可用：语义归一与解释使用确定性兜底。"
            if lang == "zh" else
            "LLM unavailable: using deterministic fallbacks for enrichment and advice."
        )

    result = {
        "ok": True,
        "status": "completed",
        "stage": "done",
        "job_id": job_id,
        "session_id": session_id,
        "language": lang,
        "reply": advice.summarize(summary, findings, lang),
        "summary": summary,
        "findings": findings,
        "links": {},
        "artifact_keys": {},
        "qa": qa,
        "timings": {**timings, "total": round(time.time() - started, 2)},
        "usage": usage,
        "degraded": degraded,
        "warnings": warnings,
    }

    store.update_job(session_id, job_id, stage="upload")
    _emit(progress, "upload")
    upload = obs_store.upload_run(
        session_id, job_id, workdir, images, report_html, ifc_path,
        json.dumps(result, ensure_ascii=False, default=str).encode("utf-8"),
    )
    result["links"] = upload.get("links", {})
    result["artifact_keys"] = upload.get("keys", {})
    if not upload.get("enabled"):
        if upload.get("error"):
            warnings.append(f"OBS 上传失败：{upload['error']}")
        else:
            warnings.append(
                "OBS 未配置：报告与查看器外链不可用。"
                if lang == "zh" else
                "OBS not configured: report/viewer links are unavailable."
            )
    result["warnings"] = warnings
    store.save_result(session_id, job_id, result)
    _emit(progress, "done", status="completed", summary=summary)
    return result


def _blocked_result(session_id: str, job_id: str, qa: Dict,
                    timings: Dict, lang: str) -> Dict:
    reason = qa.get("reason") or qa.get("summary") or ""
    reply = (
        f"模型可用性检查未通过（评分 {qa.get('score', 0)}/100），审查已中止。"
        f"{('原因：' + str(reason)) if reason else ''}"
        if lang == "zh" else
        f"Model QA gate failed (score {qa.get('score', 0)}/100); review aborted. "
        f"{('Reason: ' + str(reason)) if reason else ''}"
    )
    return {
        "ok": True,
        "status": "blocked",
        "stage": "qa",
        "job_id": job_id,
        "session_id": session_id,
        "reply": reply,
        "summary": {"project": "", "qa_score": qa.get("score"), "findings": 0,
                    "by_severity": {}, "by_discipline": {}},
        "findings": [],
        "links": {},
        "artifact_keys": {},
        "qa": qa,
        "timings": {**timings, "total": round(sum(timings.values()), 2)},
        "usage": llm_guard.usage(),
        "degraded": False,
        "warnings": [],
    }


def run_job(store, session_id: str, job_id: str, req: AgentRequest,
            progress: Progress = None) -> Dict:
    """Background job wrapper: never raises; failure is persisted for polling."""
    try:
        return run_review(store, session_id, job_id, req, progress=progress)
    except Exception as exc:  # noqa: BLE001 - surfaced to the client
        result = {
            "ok": False,
            "status": "failed",
            "stage": "failed",
            "job_id": job_id,
            "session_id": session_id,
            "error": f"{type(exc).__name__}: {exc}",
            "reply": f"审查执行失败：{type(exc).__name__}: {exc}",
            "findings": [],
            "links": {},
            "warnings": [],
        }
        try:
            store.save_result(session_id, job_id, result)
            store.update_job(session_id, job_id, status="failed", stage="failed",
                             error=result["error"])
        except Exception:
            traceback.print_exc()
        _emit(progress, "error", message=result["error"])
        return result
