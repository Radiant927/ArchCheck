"""LLM-down fallback must honour the client-requested standard.

Regression for the audit finding: the deterministic fallback pipeline used to
ignore the requested standard and always run DEFAULT_STANDARD (sg).
"""
import pathlib
import tempfile

from agent_runtime import orchestrator
from agent_runtime.session import SessionStore


def _make_orch(store, standard):
    calls = []

    def fake_execute(name, args, **kwargs):
        calls.append((name, dict(args or {})))
        if name == "load_ifc_model":
            return {"ok": True, "data": {"model_id": 1}, "digest": "loaded"}
        if name == "run_rule_check":
            return {"ok": True, "data": {"by_severity": {}}, "digest": "checked"}
        return {"ok": True, "data": {}, "digest": "ok"}

    orch = orchestrator.Orchestrator(
        store, "s-fb-" + (standard or "none"),
        chat_tools=lambda *a, **k: {"finish_reason": "error"},
        standard=standard)
    orch._execute = fake_execute
    orch.ctx.state.bdata = {"floors": [{"floor_id": "F1"}]}
    return orch, calls


def test_fallback_uses_requested_standard_cn():
    store = SessionStore(pathlib.Path(tempfile.mkdtemp()))
    orch, calls = _make_orch(store, "cn")
    orch.run("审查一下")
    used = [a.get("standard") for n, a in calls if n == "run_rule_check"]
    assert used == ["cn"]


def test_fallback_uses_requested_standard_sg():
    store = SessionStore(pathlib.Path(tempfile.mkdtemp()))
    orch, calls = _make_orch(store, "sg")
    orch.run("审查一下")
    used = [a.get("standard") for n, a in calls if n == "run_rule_check"]
    assert used == ["sg"]
