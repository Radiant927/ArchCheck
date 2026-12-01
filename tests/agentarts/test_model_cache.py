"""Parsed-model disk cache and session pruning (no network)."""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agent_runtime import config, tools  # noqa: E402
from agent_runtime.session import SessionStore  # noqa: E402


def test_cache_roundtrip(tmp_path):
    bdata = {"floors": [{"rooms": []}], "project_name": "Demo"}
    tools._cache_write(tmp_path, "a" * 64, bdata, {"score": 100}, "Demo")
    got = tools._cache_read(tmp_path, "a" * 64)
    assert got and got["bdata"] == bdata
    assert got["qa"]["score"] == 100 and got["project"] == "Demo"
    assert tools._cache_read(tmp_path, "b" * 64) is None


def test_cache_prunes_to_max(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MODEL_CACHE_MAX", 2)
    bdata = {"floors": []}
    for h in "abcd":
        tools._cache_write(tmp_path, h * 64, bdata, {}, "x")
        time.sleep(0.02)
    kept = sorted(p.name.split(".")[0] for p in
                  (tmp_path / "_model_cache").glob("*.json.gz"))
    assert len(kept) == 2
    assert "a" * 64 not in kept  # oldest evicted
    assert "d" * 64 in kept


def test_corrupt_cache_reads_as_miss(tmp_path):
    d = tmp_path / "_model_cache"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{'c' * 64}.json.gz").write_bytes(b"not gzip")
    assert tools._cache_read(tmp_path, "c" * 64) is None


def test_prune_sessions_skips_shared_dirs(tmp_path):
    store = SessionStore(tmp_path)
    old = tmp_path / "oldsession"
    old.mkdir()
    os.utime(old, (0, 0))
    keep = tmp_path / "newsession"
    keep.mkdir()
    shared = tmp_path / "_model_cache"
    shared.mkdir()
    os.utime(shared, (0, 0))
    removed = store.prune_sessions(retention_days=7)
    assert removed == 1
    assert not old.exists()
    assert keep.exists()
    assert shared.exists()


def test_prune_sessions_disabled(tmp_path):
    store = SessionStore(tmp_path)
    old = tmp_path / "oldsession"
    old.mkdir()
    os.utime(old, (0, 0))
    assert store.prune_sessions(retention_days=0) == 0
    assert old.exists()
