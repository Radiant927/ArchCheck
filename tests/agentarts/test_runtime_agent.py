"""Runtime wiring for action="agent" (task list block 5).

The orchestrator itself is faked at the registry boundary; these tests cover
payload validation, sync/SSE envelopes, step-limit errors and regression of
the legacy actions.
"""
import asyncio

import pytest

from agent_runtime import orchestrator, runtime_app


class FakeOrchestrator:
    def __init__(self, result=None, raises=None):
        self._result = result or {
            "reply": "审查完成", "stopped_reason": "final_answer", "degraded": False,
            "trace": [{"ts": 1, "tool": "load_ifc_model", "args_digest": {},
                       "result_digest": "ok", "latency_ms": 5, "status": "ok"}],
            "trace_path": "/tmp/trace.jsonl", "tool_digests": ["ok"],
        }
        self._raises = raises
        self.on_event = None

    def run(self, message):
        if self._raises:
            raise self._raises
        if self.on_event:
            for rec in self._result["trace"]:
                self.on_event(rec)
        return self._result


def _call(payload):
    return asyncio.run(runtime_app.handler(payload, context=None))


def _payload(**over):
    base = {"action": "agent", "session_id": "s-runtime-001",
            "message": "审查这个模型的消防合规性"}
    base.update(over)
    return base


def test_agent_requires_message():
    out = _call(_payload(message=""))
    assert out["ok"] is False and out["error"] == "missing_message"


def test_agent_sync_returns_reply_and_trace(monkeypatch):
    fake = FakeOrchestrator()
    monkeypatch.setattr(orchestrator, "get_orchestrator",
                        lambda store, sid, lang="zh", **kw: fake)
    out = _call(_payload())
    assert out["ok"] is True
    assert out["reply"] == "审查完成"
    assert out["stopped_reason"] == "final_answer"
    assert out["trace"][0]["tool"] == "load_ifc_model"
    assert out["session_id"] == "s-runtime-001"


def test_agent_step_limit_is_structured_failure(monkeypatch):
    fake = FakeOrchestrator(raises=orchestrator.OrchestratorError("agent exceeded max 8 steps"))
    monkeypatch.setattr(orchestrator, "get_orchestrator",
                        lambda store, sid, lang="zh", **kw: fake)
    out = _call(_payload())
    assert out["ok"] is False and out["error"] == "agent_step_limit"
    assert "max 8" in out["message"]


def test_agent_sse_streams_trace_then_result(monkeypatch):
    fake = FakeOrchestrator()
    monkeypatch.setattr(orchestrator, "get_orchestrator",
                        lambda store, sid, lang="zh", **kw: fake)

    async def collect():
        gen = await runtime_app.handler(_payload(stream=True), context=None)
        events = []
        async for item in gen:
            events.append(item)
        return events

    events = asyncio.run(collect())
    assert events[0] == {"event": "stage", "stage": "agent_start"}
    assert events[1]["event"] == "trace" and events[1]["tool"] == "load_ifc_model"
    assert events[-1]["ok"] is True and events[-1]["reply"] == "审查完成"


def test_payload_ifc_url_is_injected_into_agent_message(monkeypatch):
    captured = {}

    class CapturingOrchestrator(FakeOrchestrator):
        def run(self, message):
            captured["message"] = message
            return super().run(message)

    monkeypatch.setattr(orchestrator, "get_orchestrator",
                        lambda store, sid, lang="zh", **kw: CapturingOrchestrator())
    out = _call(_payload(ifc_url="https://b.obs.cn-southwest-2.myhuaweicloud.com/m.ifc?Signature=x"))
    assert out["ok"] is True
    assert "https://b.obs.cn-southwest-2.myhuaweicloud.com/m.ifc?Signature=x" in captured["message"]


def test_ifc_url_already_in_message_is_not_duplicated(monkeypatch):
    url = "https://b.obs.cn-southwest-2.myhuaweicloud.com/m.ifc"
    captured = {}

    class CapturingOrchestrator(FakeOrchestrator):
        def run(self, message):
            captured["message"] = message
            return super().run(message)

    monkeypatch.setattr(orchestrator, "get_orchestrator",
                        lambda store, sid, lang="zh", **kw: CapturingOrchestrator())
    _call(_payload(message=f"审查 {url}", ifc_url=url))
    assert captured["message"].count(url) == 1


def test_legacy_actions_unchanged():
    help_out = _call({"action": "help", "session_id": "s-runtime-legacy"})
    assert help_out["ok"] is True and "capabilities" in help_out
    assert "agent" in help_out["capabilities"]

    status_out = _call({"action": "status", "session_id": "s-runtime-legacy"})
    assert status_out["ok"] is False and status_out["error"] == "no_job"

    review_out = _call({"action": "review", "session_id": "s-runtime-legacy"})
    assert review_out["ok"] is False and review_out["error"] == "missing_ifc_url"
