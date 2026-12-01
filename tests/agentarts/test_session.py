from agent_runtime import config
from agent_runtime import session as session_module
from agent_runtime.session import SessionStore


def test_job_lifecycle(tmp_path):
    store = SessionStore(tmp_path)
    sid = "test-session-001"
    job = store.create_job(sid, {"ifc_url": "https://example/a.ifc"})
    assert job["status"] == "queued"
    assert store.get_latest_job(sid)["job_id"] == job["job_id"]

    store.update_job(sid, job["job_id"], status="running", stage="parse")
    state = store.get_job(sid, job["job_id"])
    assert state["status"] == "running"
    assert state["stage"] == "parse"

    store.save_result(sid, job["job_id"], {"status": "completed", "stage": "done",
                                           "summary": {"findings": 1}})
    assert store.get_job(sid, job["job_id"])["status"] == "completed"
    assert store.get_result(sid, job["job_id"])["summary"]["findings"] == 1


def test_stale_job_becomes_failed(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    sid = "test-session-002"
    job = store.create_job(sid, {})
    real_now = session_module._now
    monkeypatch.setattr(session_module, "_now", lambda: real_now() + 10)
    monkeypatch.setattr(config, "JOB_TIMEOUT_S", 1)
    state = store.get_job(sid, job["job_id"])
    assert state["status"] == "failed"
    assert state["stage"] == "timeout"


def test_download_cache(tmp_path):
    store = SessionStore(tmp_path)
    sid = "test-session-003"
    assert store.get_download(sid, "k") is None
    store.set_download(sid, "k", "/tmp/x.ifc", "abc")
    assert store.get_download(sid, "k")["sha256"] == "abc"
