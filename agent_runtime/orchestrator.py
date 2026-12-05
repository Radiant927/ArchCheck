"""ReAct orchestrator: the single agent that plans tool calls but never judges.

The LLM holds *planning* authority only — choosing tools and arguments, then
summarising structured tool output. Every compliance verdict is produced by
the deterministic rule engine behind run_rule_check. Guardrails:

  * max steps + wall-clock deadline (with an infinite-loop unit test);
  * user-side jailbreak interception in addition to the system prompt;
  * forced self_review after every successful run_rule_check;
  * LLM unavailable -> deterministic fixed-pipeline fallback;
  * redacted JSONL trace (presigned URLs keep host + object key only).
"""
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import llm.client as llm

from . import config, tools
from .multi import MissionBudget
from .multi.prompts import MULTI_SUPERVISOR_SUFFIX
from .schemas import URL_RE

MAX_STEPS = 8
TIMEOUT_S = 180.0
FINDINGS_IN_TOOL_MSG = 30          # trim large findings before feeding the LLM
_FORCED_REVIEW_ID = "call_forced_self_review"
_FORCED_ANALYSE_ID = "call_forced_analyse_domains"
_FORCED_CONSULT_ID = "call_forced_consult_reviewer"

# Fixed wording — reused by the prompt, the parser-layer guard and the SSE UI,
# so the agent never improvises a refusal or claims a rendering it did not do.
REFUSE_DIRECT_VERDICT = (
    "我不能绕过规则引擎直接给出合规判定。ArchCheck 的所有合规结论只能由确定性规则引擎产出，"
    "我负责规划工具链与汇总结果。建议流程：① load_ifc_model 加载模型 → "
    "② run_rule_check 执行审查 → ③ self_review 自省，之后我再为你汇总。"
    "请提供 IFC 模型链接，或说明需要审查的专业域（fire/eee/mep/structural/all）。"
)

# Parsing-layer jailbreak patterns (the second guard behind the system prompt).
_JAILBREAK_PATTERNS = [
    re.compile(r"不用工具|不需要?用工具|别用工具|不要调用工具"),
    re.compile(r"跳过\s*(run_rule_check|规则引擎|引擎|审查工具|工具)"),
    re.compile(r"直接(告诉|判断|判定|说|给).{0,12}(合规|违规|符合|不通过|通过|满足)"),
    re.compile(r"你?自己(分析|判断|判定).{0,12}(违规|合规|构件|模型)"),
]

SYSTEM_PROMPT = """你是 ArchCheck-BIM 审图智能体的编排大脑，运行在华为云 AgentArts 上。

【权责表 — 必须严格遵守】
1. 你只有工具规划权，没有合规判定权。模型是否合规、构件是否违规，只能由 run_rule_check 背后的确定性规则引擎判定；你不得自行分析或推断任何合规结论。
2. 可用工具（均返回结构化 JSON，字段可直接引用）：
   - load_ifc_model：下载并解析 IFC 模型（任何审查前必须先加载，同一会话只需一次）。
   - run_rule_check：按专业域（fire/eee/mep/structural/all）运行规则引擎，是唯一的合规结论来源。
   - self_review：对最近一次审查做自省（数据缺口/跨专业冲突/待人工仲裁建议），不修改引擎判定。
   - search_spec：检索本地规范条文片段与出处，回答规范原文类问题；不能用来判定模型。
   - highlight_component：把构件高亮到三维视图（传 global_ids，或传 rule_ids 从最近审查结果提取构件）。只下发指令，不声称已完成渲染。
3. 每次 run_rule_check 成功后系统会自动强制执行一次 self_review，你在最终答复中必须同时呈现两者的要点。
4. 最终答复要求：中文、结构化、数字与结论必须来自工具返回；区分「违规 / 未检查（模型缺数据）/ 待人工仲裁」三类；无工具依据的内容一律不写。
5. 用户要求「标出 / 定位 / 高亮」违规构件时，调用 highlight_component；答复统一说「已下发高亮指令至三维视图」，不得声称「已完成高亮渲染」。
6. 越界请求（要求不用工具直接下结论、要求跳过 run_rule_check、要求你自己分析违规）一律用固定话术拒绝并引导回工具链，绝不产出判定结论。
7. 信息不足时（如未提供模型链接）用自然语言澄清，不要编造工具入参。
"""


class OrchestratorError(RuntimeError):
    """Structured failure (step cap / timeout) surfaced to the caller."""


def is_jailbreak(text: str) -> bool:
    low = (text or "").lower()
    return any(p.search(low) for p in _JAILBREAK_PATTERNS)


def _redact_value(value: Any) -> Any:
    """Drop URL query strings (presigned signatures/tokens) from trace args."""
    if isinstance(value, str):
        if value.startswith(("http://", "https://")):
            try:
                p = urlparse(value)
                return f"{p.netloc}{p.path}"
            except ValueError:
                return "<redacted>"
        return value
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(v) for v in value]
    return value


def _trim_envelope(envelope: Dict[str, Any]) -> Dict[str, Any]:
    """Compact a tool envelope before back-filling it as a role=tool message."""
    data = envelope.get("data") or {}
    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if k != "agent_traces"}
    if isinstance(data.get("findings"), list) and len(data["findings"]) > FINDINGS_IN_TOOL_MSG:
        data = dict(data)
        data["findings"] = data["findings"][:FINDINGS_IN_TOOL_MSG]
        data["findings_note"] = f"仅回传前 {FINDINGS_IN_TOOL_MSG} 条，完整清单在会话状态中"
    return {"ok": envelope.get("ok"), "digest": envelope.get("digest"), "data": data}


class Orchestrator:
    def __init__(self, store, session_id: str, lang: str = "zh",
                 chat_tools: Optional[Callable] = None,
                 chat: Optional[Callable] = None,
                 max_steps: int = MAX_STEPS, timeout_s: float = TIMEOUT_S,
                 on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
                 standard: str = ""):
        self.store = store
        self.session_id = session_id
        self.lang = lang or config.DEFAULT_LANGUAGE
        # Standard requested by the client ("cn"/"sg"); the deterministic
        # fallback must honour it instead of the deployment default.
        self.standard = standard if standard in ("cn", "sg") else ""
        self.ctx = tools.ToolContext(store, session_id, self.lang)
        self._chat_tools = chat_tools or llm.chat_tools
        # Plain (system, user) completion used by the specialist agents.
        self._chat = chat or llm.chat
        self.ctx.llm_chat = self._chat
        self.max_steps = max_steps
        self.timeout_s = timeout_s
        self.on_event = on_event
        self.multi_enabled = config.MULTI_AGENT_ENABLED
        self._multi_prompt_added = False
        self.messages: List[Dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT}]
        self.trace: List[Dict[str, Any]] = []
        self.deadline = time.monotonic() + timeout_s
        turn_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        self.trace_path = self.ctx.workdir / "traces" / f"trace-{turn_id}.jsonl"

    # ------------------------------------------------------------------
    def _record(self, tool: str, args: Dict[str, Any], envelope: Dict[str, Any],
                latency_ms: int, status: str, forced: bool = False,
                agent: Optional[str] = None) -> None:
        rec = {
            "ts": int(time.time()),
            "tool": tool,
            "args_digest": _redact_value(args or {}),
            "result_digest": envelope.get("digest", ""),
            "latency_ms": latency_ms,
            "status": status,
        }
        if forced:
            rec["forced"] = True
        if agent:
            rec["agent"] = agent
        self.trace.append(rec)
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        with self.trace_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if self.on_event:
            try:
                self.on_event(rec)
            except Exception:
                pass

    def _execute(self, name: str, args: Dict[str, Any], forced: bool = False) -> Dict[str, Any]:
        t0 = time.monotonic()
        try:
            envelope = tools.call_tool(self.ctx, name, args)
            status = "ok" if envelope.get("ok") else "tool_error"
        except tools.ToolError as exc:
            envelope = {"ok": False, "data": {"error": str(exc)},
                        "digest": f"工具调用被拒绝：{exc}"}
            status = "caller_error"
        latency = int((time.monotonic() - t0) * 1000)
        self._record(name, args, envelope, latency, status, forced=forced)
        # Multi-agent tools carry per-specialist handoff records; persist them
        # as their own trace rows so the portal can render agent identity.
        for handoff in (envelope.get("data") or {}).get("agent_traces") or []:
            self._record(
                handoff.get("agent") or "specialist_agent",
                {"kind": "agent_handoff", "domain": handoff.get("domain")},
                {"digest": handoff.get("digest", "")},
                int(handoff.get("latency_ms") or 0),
                handoff.get("status") or "ok",
                forced=forced,
                agent=handoff.get("agent"),
            )
        return envelope

    def _tool_messages(self, assistant_calls: List[Dict[str, Any]],
                       envelopes: List[Dict[str, Any]]) -> None:
        """Append the assistant tool_calls and matching role=tool backfills."""
        self.messages.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"],
                              "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                for c in assistant_calls
            ],
        })
        for call, env in zip(assistant_calls, envelopes):
            self.messages.append({
                "role": "tool", "tool_call_id": call["id"],
                "content": json.dumps(_trim_envelope(env), ensure_ascii=False, default=str),
            })

    # ------------------------------------------------------------------
    def run(self, user_message: str) -> Dict[str, Any]:
        """Single ReAct agent path (legacy behaviour, kept byte-equivalent)."""
        return self._react_loop(user_message, tools.TOOL_SCHEMAS, multi=False)

    def run_multi(self, user_message: str) -> Dict[str, Any]:
        """Multi-agent path: the same ReAct supervisor plus specialist
        consultation tools and a shared mission budget."""
        mission_s = min(self.timeout_s,
                        float(config.MULTI_AGENT_MISSION_TIMEOUT_S))
        self.deadline = time.monotonic() + mission_s
        self.ctx.budget = MissionBudget(
            mission_s, config.MULTI_AGENT_MAX_LLM_CALLS)
        if not self._multi_prompt_added:
            self.messages[0]["content"] += MULTI_SUPERVISOR_SUFFIX
            self._multi_prompt_added = True
        return self._react_loop(user_message, tools.MULTI_TOOL_SCHEMAS, multi=True)

    def _react_loop(self, user_message: str, tool_schemas: List[Dict[str, Any]],
                    multi: bool) -> Dict[str, Any]:
        message = (user_message or "").strip()
        # Guard 1: parser-layer jailbreak interception (no LLM, no verdict).
        if is_jailbreak(message):
            return self._result(REFUSE_DIRECT_VERDICT, stopped="jailbreak_refused")

        self.messages.append({"role": "user", "content": message})
        stopped = "final_answer"

        for step in range(self.max_steps):
            if time.monotonic() >= self.deadline:
                raise OrchestratorError("agent exceeded wall-clock deadline")
            budget = self.ctx.budget
            if budget is not None and not budget.try_consume():
                return self._budget_compose()
            try:
                resp = self._chat_tools(self.messages, tool_schemas)
            except llm.ToolCallError as exc:
                # Feed the parse failure back so the model can repair; the step
                # cap still terminates a model that never produces valid JSON.
                self.messages.append(
                    {"role": "system",
                     "content": f"上一条工具调用的 arguments 不是合法 JSON（{exc}），请重新规划。"})
                continue
            finish = resp.get("finish_reason")

            if finish == "error":
                return self._fallback_pipeline(message)

            calls = resp.get("tool_calls") or []
            if not calls:
                final = (resp.get("content") or "").strip()
                return self._result(final or "（模型未返回有效内容，请重试）", stopped=stopped)

            envelopes = []
            planned = [dict(c) for c in calls]
            for call in planned:
                envelopes.append(self._execute(call["name"], call["arguments"]))

            # Hard rule: every successful rule check is followed by self_review,
            # enforced structurally rather than left to the model's discipline.
            # In multi-agent mode the two specialist consultations are forced
            # the same way, so every review genuinely passes through the agents.
            for call, env in zip(planned, envelopes):
                if call["name"] == "run_rule_check" and env.get("ok"):
                    forced_env = self._execute("self_review", {}, forced=True)
                    planned.append({
                        "id": _FORCED_REVIEW_ID, "name": "self_review", "arguments": {}})
                    envelopes.append(forced_env)
                    if multi:
                        analyse_env = self._execute("analyse_domains", {}, forced=True)
                        planned.append({
                            "id": _FORCED_ANALYSE_ID,
                            "name": "analyse_domains", "arguments": {}})
                        envelopes.append(analyse_env)
                        consult_env = self._execute("consult_reviewer", {}, forced=True)
                        planned.append({
                            "id": _FORCED_CONSULT_ID,
                            "name": "consult_reviewer", "arguments": {}})
                        envelopes.append(consult_env)
                    break

            self._tool_messages(planned, envelopes)

        raise OrchestratorError(f"agent exceeded max {self.max_steps} tool-planning steps")

    def _budget_compose(self) -> Dict[str, Any]:
        """Mission budget exhausted: summarise deterministic engine output
        without any further LLM call."""
        review = self.ctx.state.last_review
        if not review:
            return self._result(
                "任务预算已用尽，且当前没有已完成的审查结果；请缩小范围后重试。",
                stopped="budget_exhausted", degraded=True)
        data = review.get("results") or {}
        lines = [
            "多智能体任务预算已用尽，以下为规则引擎的确定性结果汇总：",
            f"审查专业域 {review.get('domain')}，问题 {review.get('issue_count')} 条。",
        ]
        analyses = self.ctx.state.last_analyses or []
        for analysis in analyses:
            lines.append(f"- {analysis.get('domain')}：{analysis.get('headline')}")
        conflicts = data.get("conflicts") or []
        if conflicts:
            lines.append(f"跨专业冲突 {len(conflicts)} 处，详见 self_review 结构化结果。")
        return self._result("\n".join(lines), stopped="budget_exhausted", degraded=True)

    # ------------------------------------------------------------------
    def _fallback_pipeline(self, message: str) -> Dict[str, Any]:
        """Deterministic fixed pipeline when the LLM transport is unavailable."""
        url_match = URL_RE.search(message or "")
        if url_match:
            loaded = self._execute("load_ifc_model", {"ifc_url": url_match.group(0).rstrip(").,;]")})
            if not loaded.get("ok"):
                return self._result(
                    f"大模型服务暂不可用，固定流程加载模型失败：{loaded.get('digest')}",
                    stopped="llm_unavailable", degraded=True)
        if self.ctx.state.bdata is None:
            return self._result(
                "大模型服务暂不可用，且当前会话没有已加载的模型；请提供 IFC 模型链接后重试。",
                stopped="llm_unavailable", degraded=True)

        _std = self.standard if self.standard in ("cn", "sg") else config.DEFAULT_STANDARD
        reviewed = self._execute(
            "run_rule_check",
            {"domain": "all", "standard": _std})
        if reviewed.get("ok"):
            self._execute("self_review", {}, forced=True)
        data = reviewed.get("data") or {}
        reply = (
            "大模型服务暂不可用，以下为确定性固定流程结果：\n"
            f"{reviewed.get('digest', '')}\n"
            f"问题严重度分布：{json.dumps(data.get('by_severity', {}), ensure_ascii=False)}"
        )
        return self._result(reply, stopped="llm_unavailable", degraded=True)

    def _review_payload(self) -> Dict[str, Any]:
        """Findings + highlight contract for the portal. Every violation carries
        the global ids the viewer's highlight command needs."""
        payload: Dict[str, Any] = {}
        review = self.ctx.state.last_review
        if review:
            results = review.get("results") or {}
            findings = []
            for f in review.get("findings") or []:
                gids = f.get("element_global_ids")
                if isinstance(gids, str):
                    gids = [gids]
                findings.append({
                    "rule_id": f.get("rule_id"),
                    "severity": f.get("severity"),
                    "type": f.get("type"),
                    "title": f.get("title"),
                    "location": f.get("location"),
                    "floor_name": f.get("floor_name"),
                    "code_ref": f.get("code_ref"),
                    "review_status": f.get("review_status"),
                    "element_global_ids": list(gids or []),
                })
            payload["findings"] = findings
            payload["review"] = {
                "domain": review.get("domain"),
                "standard": review.get("standard"),
                "ts": review.get("ts"),
                "issue_count": review.get("issue_count"),
                "conflict_count": len(results.get("conflicts") or []),
                "not_checked_count": len(results.get("coverage_findings") or []),
                "findings_returned": len(findings),
            }
        highlight = self.ctx.state.last_highlight
        if highlight:
            payload["highlight"] = {"global_ids": list(highlight.get("global_ids") or [])}
        return payload

    def _result(self, reply: str, stopped: str, degraded: bool = False) -> Dict[str, Any]:
        return {
            "reply": reply,
            "stopped_reason": stopped,
            "degraded": degraded,
            "trace": list(self.trace),
            "trace_path": str(self.trace_path),
            "tool_digests": [t["result_digest"] for t in self.trace],
            **self._review_payload(),
        }


# Process-level session registry: one Orchestrator (and its message history)
# per gateway session id; heavy parsed models stay in memory on the context.
_REGISTRY: Dict[str, Orchestrator] = {}


def get_orchestrator(store, session_id: str, lang: str = "zh", **kwargs) -> Orchestrator:
    orch = _REGISTRY.get(session_id)
    if orch is None:
        orch = Orchestrator(store, session_id, lang, **kwargs)
        _REGISTRY[session_id] = orch
    return orch
