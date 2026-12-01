from fastapi.testclient import TestClient

from portal import app as portal


def test_config_endpoint(monkeypatch):
    monkeypatch.setattr(portal, "RUNTIME_URL", "")
    monkeypatch.setattr(portal, "RUNTIME_API_KEY", "")
    client = TestClient(portal.app)
    resp = client.get("/api/config")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["runtime_configured"] is False


def test_invoke_requires_configuration(monkeypatch):
    monkeypatch.setattr(portal, "RUNTIME_URL", "")
    monkeypatch.setattr(portal, "RUNTIME_API_KEY", "")
    client = TestClient(portal.app)
    resp = client.post("/api/invoke", json={"action": "help"})
    assert resp.status_code == 503


def test_index_serves_chat():
    client = TestClient(portal.app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "ArchCheck" in resp.text
    assert "三维视图" in resp.text
    assert "开始智能体审查" in resp.text


def test_config_reports_obs_viewer_base(monkeypatch):
    monkeypatch.setattr(portal, "VIEWER_BASE", "https://b.obs.example.com/viewer/index.html")
    client = TestClient(portal.app)
    assert client.get("/api/config").json()["viewer_base"] == \
        "https://b.obs.example.com/viewer/index.html"


def test_config_falls_back_to_local_viewer(monkeypatch):
    monkeypatch.setattr(portal, "VIEWER_BASE", "")
    monkeypatch.setattr(portal, "LOCAL_VIEWER", True)
    client = TestClient(portal.app)
    assert client.get("/api/config").json()["viewer_base"] == "/viewer/index.html"
