"""AgentArts high-code runtime entrypoint.

All traffic arrives on ``POST /invocations``; the ``action`` field selects the
operation. Reviews run as tracked background tasks so status polling stays fast
and the platform reports ``HealthyBusy`` while a long review is in flight.
"""
import asyncio
import logging
from typing import Any, Dict, Optional

from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware

from agentarts.sdk import AgentArtsRuntimeApp, RequestContext

from . import advice, config, obs_store, orchestrator, pipeline, security
from .schemas import AgentRequest, fail, ok
from .session import SessionStore

logger = logging.getLogger("archcheck.runtime")

_middleware = None
if config.ALLOW_CORS:
    _middleware = [Middleware(CORSMiddleware, allow_origins=["*"],
                              allow_methods=["*"], allow_headers=["*"])]

app = AgentArtsRuntimeApp(max_concurrency=8, middleware=_middleware)
store = SessionStore()
try:
    store.prune_sessions()
except Exception:
    pass  # housekeeping must never block startup
_tasks: set = set()

_HELP_ZH = (
    "我是 ArchCheck 建筑规范审查智能体。\n\n"
    "用法：\n"
    "1. 提供 IFC 模型的 OBS 预签名链接（https）。\n"
    "2. 选择规范：`cn`（国标）或 `sg`（新加坡 Fire Code）。\n"
    "3. 我会完成解析、语义归一、规则审查、规范复核，并返回报告与 3D 查看器链接。\n\n"
    "审查完成后可以继续问我：某条问题为什么不合规、如何整改、生成复检说明。"
)
_HELP_EN = (
    "I am ArchCheck, a building-code review agent.\n\n"
    "Usage:\n"
    "1. Provide a pre-signed OBS URL (https) for an IFC model.\n"
    "2. Pick a standard: `cn` (GB) or `sg` (Singapore Fire Code).\n"
    "3. I parse the model, normalise semantics, run deterministic rules, verify "
    "findings against the regulation corpus, and return a report plus a 3D viewer link.\n\n"
    "After the review you can ask why a finding failed, how to fix it, or for a "
    "re-check note."
)


def _lang(req: AgentRequest) -> str:
    return req.language or config.DEFAULT_LANGUAGE


def _session_id(payload: Dict[str, Any], context: Optional[RequestContext]) -> str:
    sid = getattr(context, "session_id", None) if context is not None else None
    if not sid and isinstance(payload, dict):
        sid = payload.get("session_id")
    return security.normalize_session_id(sid)


def _resolve_action(req: AgentRequest, session_id: str) -> str:
    if req.action != "auto":
        return req.action
    if req.job_id:
        return "status"
    if req.ifc_url:
        return "review"
    message = req.message.lower()
    if any(k in message for k in ("状态", "进度", "完成了吗", "status", "progress")):
        if store.get_latest_job(session_id):
            return "status"
    if store.get_latest_job(session_id) and req.message:
        return "advice"
    return "help"


def _job_request(req: AgentRequest) -> Dict[str, Any]:
    return {
        "ifc_url": req.ifc_url,
        "standard": req.standard,
        "language": req.language,
        "arbitrate": req.arbitrate,
        "message": req.message,
    }


@app.entrypoint
async def handler(payload: Dict[str, Any],
                  context: RequestContext = None) -> Dict[str, Any]:
    req = AgentRequest.from_payload(payload)
    session_id = _session_id(payload, context)
    action = _resolve_action(req, session_id)
    lang = _lang(req)

    if action == "diag":
        # Self-diagnosis: probe the configured LLM endpoint from inside the
        # runtime and return the real status/error so failures are observable
        # without digging through logs.
        import socket
        import time as _time
        from urllib.parse import urlparse
        import requests as _rq
        import llm.client as llmc
        info = {"base_url": llmc.BASE_URL, "model": llmc.MODEL,
                "style": llmc.API_STYLE, "key_len": len(llmc.API_KEY),
                "key_ws": any(ch.isspace() for ch in llmc.API_KEY)}
        try:
            host = urlparse(llmc.BASE_URL).hostname
            info["dns"] = socket.getaddrinfo(host, 443)[0][4][0]
        except Exception as _exc:
            info["dns"] = f"{type(_exc).__name__}: {_exc}"
        _url = llmc.BASE_URL.rstrip("/")
        if not _url.endswith("/chat/completions"):
            _url = _url + ("/v1/chat/completions" if "/v1" not in _url
                           else "/chat/completions")
        t0 = _time.time()
        try:
            resp = _rq.post(
                _url,
                json={"model": llmc.MODEL, "max_tokens": 8,
                      "messages": [{"role": "user", "content": "reply OK"}]},
                headers={"Authorization": f"Bearer {llmc.API_KEY}",
                         "Content-Type": "application/json"}, timeout=30)
            info["http"] = resp.status_code
            info["body"] = resp.text[:240]
        except Exception as _exc:
            info["http_err"] = f"{type(_exc).__name__}: {str(_exc)[:200]}"
        info["latency_s"] = round(_time.time() - t0, 2)
        return ok(diag=info)

    if action == "agent":
        if not req.message:
            return fail("missing_message",
                        "agent 动作需要在 message 中给出自然语言指令。"
                        if lang == "zh" else "The agent action requires a message.")
        message = req.message
        if req.ifc_url and req.ifc_url not in req.message:
            message = f"{req.message}\n\nIFC 模型链接：{req.ifc_url}"
        if req.stream:
            return _stream_agent(session_id, message, lang, req.standard or "")
        loop = asyncio.get_running_loop()
        try:
            result = await loop.run_in_executor(
                None, _run_agent, session_id, message, lang, None,
                req.standard or "")
        except orchestrator.OrchestratorError as exc:
            return fail("agent_step_limit", str(exc))
        return ok(session_id=session_id, **result)

    if action == "review":
        if not req.ifc_url:
            return fail("missing_ifc_url",
                        "请提供 IFC 的 OBS 预签名链接。"
                        if lang == "zh" else "Provide a pre-signed OBS URL for the IFC.")
        if req.stream:
            return _stream_review(session_id, req)
        job = store.create_job(session_id, _job_request(req))
        task = asyncio.create_task(_run_review_task(session_id, job["job_id"], req))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return ok(session_id=session_id, job_id=job["job_id"], status="queued",
                  stage="queued",
                  reply=("已接收，正在排队审查。" if lang == "zh"
                         else "Queued for review."))

    if action == "status":
        job_id = req.job_id
        if not job_id:
            latest = store.get_latest_job(session_id)
            job_id = (latest or {}).get("job_id")
        if not job_id:
            return fail("no_job", "当前会话还没有审查任务。"
                        if lang == "zh" else "No review job in this session.")
        state = store.get_job(session_id, job_id)
        if not state:
            return fail("job_not_found", "任务不存在。"
                        if lang == "zh" else "Job not found.")
        if state.get("status") in ("completed", "blocked", "failed"):
            result = store.get_result(session_id, job_id) or {}
            if result.get("artifact_keys"):
                links = obs_store.re_sign(result["artifact_keys"])
                if links:
                    result["links"] = links
            result.setdefault("session_id", session_id)
            result["status"] = state.get("status")
            return ok(**result)
        return ok(session_id=session_id, job_id=job_id, status=state.get("status"),
                  stage=state.get("stage"),
                  reply=("审查进行中，请稍候。" if lang == "zh"
                         else "Review in progress."))

    if action == "advice":
        latest = store.get_latest_job(session_id)
        if not latest or latest.get("status") != "completed":
            return ok(session_id=session_id, reply=_HELP_ZH if lang == "zh" else _HELP_EN)
        result = store.get_result(session_id, latest["job_id"]) or {}
        answer = advice.answer(req.message, result, lang)
        return ok(session_id=session_id, job_id=latest["job_id"], reply=answer,
                  links=result.get("links", {}))

    if action == "report":
        latest = store.get_latest_job(session_id)
        if not latest:
            return fail("no_job", "当前会话还没有审查任务。"
                        if lang == "zh" else "No review job in this session.")
        result = store.get_result(session_id, latest["job_id"]) or {}
        links = obs_store.re_sign(result.get("artifact_keys", {})) or result.get("links", {})
        return ok(session_id=session_id, job_id=latest["job_id"],
                  reply=("报告与查看器链接如下。" if lang == "zh"
                         else "Report and viewer links are below."),
                  links=links)

    return ok(session_id=session_id, reply=_HELP_ZH if lang == "zh" else _HELP_EN,
              capabilities=["agent", "review", "status", "advice", "report"])


def _run_agent(session_id: str, message: str, lang: str, on_event,
               standard: str = ""):
    """Blocking ReAct run; executed in a thread so the event loop stays free.
    Multi-agent mode (config flag) adds the specialist analysts + reviewer."""
    orch = orchestrator.get_orchestrator(store, session_id, lang)
    if standard in ("cn", "sg"):
        orch.standard = standard
    orch.on_event = on_event
    if config.MULTI_AGENT_ENABLED and hasattr(orch, "run_multi"):
        return orch.run_multi(message)
    return orch.run(message)


async def _stream_agent(session_id: str, message: str, lang: str,
                        standard: str = ""):
    """SSE channel for the agent. A client disconnect stops the generator but
    never the worker: the run finishes and its JSONL trace still lands on disk."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def on_event(rec: Dict[str, Any]):
        loop.call_soon_threadsafe(queue.put_nowait, {"event": "trace", **rec})

    def worker():
        try:
            result = _run_agent(session_id, message, lang, on_event, standard)
            loop.call_soon_threadsafe(queue.put_nowait,
                                      {"event": "result", "result": result})
        except orchestrator.OrchestratorError as exc:
            loop.call_soon_threadsafe(queue.put_nowait,
                                      {"event": "error", "error": str(exc)})
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, {"event": "_done"})

    future = loop.run_in_executor(None, worker)
    yield {"event": "stage", "stage": "agent_start"}
    while True:
        item = await queue.get()
        if item["event"] == "_done":
            break
        if item["event"] == "result":
            yield ok(session_id=session_id, **item["result"])
        else:
            yield item
    await future


@app.async_task
async def _run_review_task(session_id: str, job_id: str, req: AgentRequest):
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, pipeline.run_job, store, session_id, job_id, req)


async def _stream_review(session_id: str, req: AgentRequest):
    """Async generator: the SDK turns each yielded dict into an SSE event."""
    job = store.create_job(session_id, _job_request(req))
    job_id = job["job_id"]
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def progress(stage: str, detail: Dict):
        loop.call_soon_threadsafe(queue.put_nowait,
                                  {"event": "stage", "job_id": job_id,
                                   "stage": stage, **(detail or {})})

    def worker():
        try:
            result = pipeline.run_job(store, session_id, job_id, req, progress=progress)
            loop.call_soon_threadsafe(queue.put_nowait,
                                      {"event": "result", "result": result})
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, {"event": "_done"})

    future = loop.run_in_executor(None, worker)
    yield {"event": "stage", "job_id": job_id, "stage": "queued"}
    while True:
        item = await queue.get()
        if item["event"] == "_done":
            break
        if item["event"] == "result":
            yield item["result"]
        else:
            yield item
    await future
