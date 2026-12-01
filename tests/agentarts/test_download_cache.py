"""Regression: same-session re-download must not copy a file onto itself."""
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agent_runtime import obs_store  # noqa: E402
from agent_runtime.session import SessionStore  # noqa: E402


def test_samefile_does_not_raise(tmp_path):
    store = SessionStore(tmp_path)
    sid = "samesess"
    models = store.session_dir(sid) / "agent" / "models"
    models.mkdir(parents=True, exist_ok=True)
    dest = models / "input.ifc"
    payload = b"ISO-10303-21;" * 100
    dest.write_bytes(payload)
    sha = obs_store._sha256(dest)

    # Recorded download cache points at the same dest path (same workdir).
    fake_entry = {"path": str(dest), "sha256": sha}
    with mock.patch.object(store, "get_download", return_value=fake_entry):
        out, got_sha, nbytes = obs_store.download_ifc(
            "https://x.obs.cn-southwest-2.myhuaweicloud.com/a.ifc",
            models, sid, store)
    assert out == dest and got_sha == sha and nbytes == len(payload)
