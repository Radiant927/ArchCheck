"""Review summary and grounded follow-up answers."""
import json
import re
from typing import Dict, List

import llm.client as llm

from . import llm_guard

_SEV_ZH = {"High": "高", "Medium": "中", "Low": "低", "Missing": "缺数据",
           "Predictive": "预测"}
_SEV_EN = {"High": "High", "Medium": "Medium", "Low": "Low", "Missing": "Missing",
           "Predictive": "Predictive"}


def _sev(sev: str, lang: str) -> str:
    return (_SEV_ZH if lang == "zh" else _SEV_EN).get(sev, sev or "-")


def summarize(summary: Dict, findings: List[Dict], lang: str = "zh") -> str:
    n = summary.get("findings", 0)
    by_sev = summary.get("by_severity", {}) or {}
    project = summary.get("project") or ("未命名项目" if lang == "zh" else "Untitled project")
    qa = summary.get("qa_score")
    if lang == "zh":
        parts = [f"**审查完成：{project}**", ""]
        if qa is not None:
            parts.append(f"- 模型可用性评分：{qa}/100")
        parts.append(f"- 共发现 {n} 项问题：" +
                     "、".join(f"{_sev(k, lang)} {v}" for k, v in by_sev.items()))
        if findings:
            parts.append("")
            parts.append("**优先处理：**")
            for i, f in enumerate(findings[:5], 1):
                parts.append(
                    f"{i}. [{_sev(f.get('severity'), lang)}] "
                    f"{f.get('floor_name', '')} · {f.get('location', '')} — "
                    f"{f.get('title', '')}（{f.get('code_ref', '-')}）"
                )
        parts.append("")
        parts.append("可以继续问我某条问题的原因、整改建议，或让我生成复检说明。")
    else:
        parts = [f"**Review complete: {project}**", ""]
        if qa is not None:
            parts.append(f"- Model QA score: {qa}/100")
        parts.append(f"- {n} findings: " +
                     ", ".join(f"{_sev(k, lang)} {v}" for k, v in by_sev.items()))
        if findings:
            parts.append("")
            parts.append("**Priority items:**")
            for i, f in enumerate(findings[:5], 1):
                parts.append(
                    f"{i}. [{_sev(f.get('severity'), lang)}] "
                    f"{f.get('floor_name', '')} · {f.get('location', '')} — "
                    f"{f.get('title', '')} ({f.get('code_ref', '-')})"
                )
        parts.append("")
        parts.append("Ask me why an item failed, how to fix it, or for a re-check note.")
    return "\n".join(parts)


def _tokens(text: str) -> List[str]:
    return [t for t in re.split(r"[\s,，。;；:：()（）]+", text or "") if len(t) >= 2]


def _deterministic_answer(question: str, result: Dict, lang: str) -> str:
    findings = result.get("findings", []) or []
    tokens = _tokens(question)
    scored = []
    for f in findings:
        blob = " ".join(str(f.get(k, "")) for k in
                        ("rule_id", "title", "location", "floor_name", "code_ref",
                         "description"))
        hits = sum(blob.count(t) for t in tokens)
        if hits:
            scored.append((hits, f))
    scored.sort(key=lambda x: (-x[0], {"High": 0, "Medium": 1, "Low": 2}.get(
        x[1].get("severity"), 3)))

    if not scored:
        return summarize(result.get("summary", {}), findings, lang)

    lines = ["根据本次审查结果：" if lang == "zh" else "From this review:"]
    for _, f in scored[:5]:
        if lang == "zh":
            lines.append(
                f"- [{_sev(f.get('severity'), lang)}] {f.get('floor_name', '')} "
                f"{f.get('location', '')}：{f.get('title', '')}\n"
                f"  依据：{f.get('code_ref', '-')}；"
                f"说明：{f.get('description', '')[:180]}"
            )
            if f.get("review_evidence"):
                lines.append(f"  证据：{f['review_evidence'][:180]}")
        else:
            lines.append(
                f"- [{_sev(f.get('severity'), lang)}] {f.get('floor_name', '')} "
                f"{f.get('location', '')}: {f.get('title', '')}\n"
                f"  Reference: {f.get('code_ref', '-')}; "
                f"{str(f.get('description', ''))[:180]}"
            )
            if f.get("review_evidence"):
                lines.append(f"  Evidence: {f['review_evidence'][:180]}")
    lines.append("")
    lines.append("以上结论来自本次确定性规则审查与规范文本复核。"
                 if lang == "zh" else
                 "These items come from the deterministic rule review and KB lookup.")
    return "\n".join(lines)


def answer(question: str, result: Dict, lang: str = "zh") -> str:
    """Answer a follow-up grounded on the stored review result."""
    findings = result.get("findings", []) or []
    if not findings:
        return _deterministic_answer(question, result, lang)

    context = {
        "summary": result.get("summary", {}),
        "findings": findings[:15],
    }
    system = (
        "You are ArchCheck, a building-code review assistant. Answer ONLY from "
        "the supplied review JSON. Cite rule_id/code_ref. Never invent clauses, "
        "dimensions or numbers. If the JSON does not contain the answer, say so "
        "and suggest re-running the review. Reply in Chinese." if lang == "zh" else
        "You are ArchCheck, a building-code review assistant. Answer ONLY from "
        "the supplied review JSON. Cite rule_id/code_ref. Never invent clauses, "
        "dimensions or numbers. If the JSON does not contain the answer, say so "
        "and suggest re-running the review. Reply in English."
    )
    user = (
        f"question: {question}\n\n"
        f"review_json:\n{json.dumps(context, ensure_ascii=False)[:12000]}"
    )
    llm_guard.begin(max_calls=2)
    out = llm.chat(system, user, max_tokens=900)
    return out.strip() if out.strip() else _deterministic_answer(question, result, lang)
