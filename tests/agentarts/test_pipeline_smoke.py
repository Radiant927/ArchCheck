"""End-to-end pipeline smoke test (skipped unless ARCHCHECK_E2E=1).

Runs the real ifcopenshell parse and deterministic rule engine on office_3f.ifc
with the LLM budget set to zero, so it is offline and deterministic.
"""
import os

import pytest

from agent_runtime import config, llm_guard, pipeline
from agent_runtime.schemas import AgentRequest
from agent_runtime.session import SessionStore

pytestmark = pytest.mark.skipif(
    os.environ.get("ARCHCHECK_E2E") != "1",
    reason="set ARCHCHECK_E2E=1 to run the full office_3f review",
)


def test_office_3f_review(tmp_path, repo_root, monkeypatch):
    monkeypatch.setattr(config, "ALLOW_LOCAL_PATH", True)
    monkeypatch.setattr(config, "LLM_MAX_CALLS_PER_REVIEW", 0)
    llm_guard.begin(0)

    store = SessionStore(tmp_path)
    sid = "e2e-session-001"
    req = AgentRequest(
        action="review",
        ifc_url=str(repo_root / "bim" / "samples" / "office_3f.ifc"),
        standard="sg",
        language="zh",
    )
    job = store.create_job(sid, {"ifc_url": req.ifc_url})
    result = pipeline.run_review(store, sid, job["job_id"], req)

    assert result["status"] == "completed"
    assert result["summary"]["findings"] >= 0
    assert "report" not in (result.get("links") or {})  # OBS disabled in tests
    workdir = store.job_dir(sid, job["job_id"])
    assert (workdir / "artifacts" / "report.html").is_file()
    assert store.get_result(sid, job["job_id"])["status"] == "completed"
