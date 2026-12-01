import socket

import pytest

from agent_runtime import security


def _public(host, port, type=0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _private(host, port, type=0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]


HOST = "bucket.obs.cn-southwest-2.myhuaweicloud.com"


def test_accepts_allowlisted_obs_host(monkeypatch):
    monkeypatch.setattr(security.socket, "getaddrinfo", _public)
    url = f"https://{HOST}/a/model.ifc?sign=1"
    assert security.validate_ifc_url(url) == url


def test_typographic_dashes_are_normalised(monkeypatch):
    monkeypatch.setattr(security.socket, "getaddrinfo", _public)
    # U+2011 in the bucket name and the signed query (pasted from a slide)
    dirty = ("https://archcheck‑demo.obs.cn‑southwest‑2."
             "myhuaweicloud.com/ifc/a.ifc?x‑obs‑signature=abc")
    clean = security.validate_ifc_url(dirty)
    assert "‑" not in clean
    assert clean.startswith("https://archcheck-demo.obs.cn-southwest-2.")
    assert "x-obs-signature=abc" in clean


def test_rejects_http(monkeypatch):
    monkeypatch.setattr(security.socket, "getaddrinfo", _public)
    with pytest.raises(security.UrlRejected):
        security.validate_ifc_url(f"http://{HOST}/a.ifc")


def test_rejects_foreign_host(monkeypatch):
    monkeypatch.setattr(security.socket, "getaddrinfo", _public)
    with pytest.raises(security.UrlRejected):
        security.validate_ifc_url("https://evil.example/a.ifc")


def test_rejects_private_resolution(monkeypatch):
    monkeypatch.setattr(security.socket, "getaddrinfo", _private)
    with pytest.raises(security.UrlRejected):
        security.validate_ifc_url(f"https://{HOST}/a.ifc")


def test_rejects_credentials_and_odd_port(monkeypatch):
    monkeypatch.setattr(security.socket, "getaddrinfo", _public)
    with pytest.raises(security.UrlRejected):
        security.validate_ifc_url(f"https://u:p@{HOST}/a.ifc")
    with pytest.raises(security.UrlRejected):
        security.validate_ifc_url(f"https://{HOST}:8443/a.ifc")


def test_session_id_is_sanitised():
    assert security.normalize_session_id("abcDEF_123-xyz") == "abcDEF_123-xyz"
    hostile = security.normalize_session_id("../../etc/passwd")
    assert security.SESSION_RE.match(hostile)
    generated = security.normalize_session_id(None)
    assert security.SESSION_RE.match(generated)
