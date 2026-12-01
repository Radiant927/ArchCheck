"""Small file-backed session/job store.

The AgentArts runtime provides a per-session sandbox; when session storage is
mounted at ``/home/session`` this directory survives sandbox restarts. Everything
here is intentionally plain JSON so a crashed job can still be inspected.
"""
import json
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from . import config, security

_LOCK = threading.RLock()


def _now() -> int:
    return int(time.time())


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str),
                   encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class SessionStore:
    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root or config.SESSION_ROOT)
        self.root.mkdir(parents=True, exist_ok=True)

    def prune_sessions(self, retention_days: int = None) -> int:
        """Remove session dirs idle longer than the retention window.

        Skips underscore-prefixed shared dirs (e.g. ``_model_cache``). Runs at
        runtime startup so /home/session does not grow unbounded.
        """
        days = (config.SESSION_RETENTION_DAYS if retention_days is None
                else retention_days)
        if days <= 0:
            return 0
        cutoff = time.time() - days * 86400
        removed = 0
        for child in self.root.iterdir():
            if not child.is_dir() or child.name.startswith("_"):
                continue
            try:
                if child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
        return removed

    # -- paths ---------------------------------------------------------
    def session_dir(self, session_id: str) -> Path:
        d = self.root / security.session_dir_name(session_id)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _session_file(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "session.json"

    def _job_dir(self, session_id: str, job_id: str) -> Path:
        safe = security.normalize_session_id(job_id)
        d = self.session_dir(session_id) / "runs" / safe
        d.mkdir(parents=True, exist_ok=True)
        return d

    def job_dir(self, session_id: str, job_id: str) -> Path:
        return self._job_dir(session_id, job_id)

    def _state_file(self, session_id: str, job_id: str) -> Path:
        return self._job_dir(session_id, job_id) / "state.json"

    def _result_file(self, session_id: str, job_id: str) -> Path:
        return self._job_dir(session_id, job_id) / "result.json"

    # -- session -------------------------------------------------------
    def load_session(self, session_id: str) -> Dict[str, Any]:
        with _LOCK:
            data = _read_json(self._session_file(session_id)) or {}
        data.setdefault("session_id", session_id)
        data.setdefault("created", _now())
        data.setdefault("downloads", {})
        return data

    def save_session(self, session_id: str, data: Dict[str, Any]) -> None:
        data["updated"] = _now()
        with _LOCK:
            _write_json(self._session_file(session_id), data)

    def set_last_job(self, session_id: str, job_id: str) -> None:
        with _LOCK:
            data = self.load_session(session_id)
            data["last_job_id"] = job_id
            self.save_session(session_id, data)

    # -- jobs ----------------------------------------------------------
    def create_job(self, session_id: str, request: Dict[str, Any]) -> Dict[str, Any]:
        job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        state = {
            "job_id": job_id,
            "status": "queued",
            "stage": "queued",
            "created": _now(),
            "updated": _now(),
            "error": None,
            "request": request,
        }
        with _LOCK:
            _write_json(self._state_file(session_id, job_id), state)
            data = self.load_session(session_id)
            data["last_job_id"] = job_id
            self.save_session(session_id, data)
        return state

    def update_job(self, session_id: str, job_id: str, **fields) -> Dict[str, Any]:
        with _LOCK:
            state = _read_json(self._state_file(session_id, job_id)) or {
                "job_id": job_id, "created": _now()
            }
            state.update(fields)
            state["updated"] = _now()
            _write_json(self._state_file(session_id, job_id), state)
        return state

    def get_job(self, session_id: str, job_id: str) -> Optional[Dict[str, Any]]:
        with _LOCK:
            state = _read_json(self._state_file(session_id, job_id))
            if not state:
                return None
            if state.get("status") in ("queued", "running"):
                if _now() - int(state.get("updated") or 0) > config.JOB_TIMEOUT_S:
                    state.update(status="failed", stage="timeout",
                                 error="job exceeded JOB_TIMEOUT_S")
                    _write_json(self._state_file(session_id, job_id), state)
        return state

    def get_latest_job(self, session_id: str) -> Optional[Dict[str, Any]]:
        data = self.load_session(session_id)
        job_id = data.get("last_job_id")
        if job_id:
            job = self.get_job(session_id, job_id)
            if job:
                return job
        runs = self.session_dir(session_id) / "runs"
        if not runs.is_dir():
            return None
        states = sorted(runs.glob("*/state.json"), key=lambda p: p.stat().st_mtime,
                        reverse=True)
        for path in states[:1]:
            return _read_json(path)
        return None

    def save_result(self, session_id: str, job_id: str, result: Dict[str, Any]) -> None:
        with _LOCK:
            _write_json(self._result_file(session_id, job_id), result)
            state = _read_json(self._state_file(session_id, job_id)) or {
                "job_id": job_id, "created": _now()
            }
            state.update(status=result.get("status", "completed"),
                         stage=result.get("stage", "done"),
                         updated=_now())
            _write_json(self._state_file(session_id, job_id), state)

    def get_result(self, session_id: str, job_id: str) -> Optional[Dict[str, Any]]:
        return _read_json(self._result_file(session_id, job_id))

    # -- download cache ------------------------------------------------
    def get_download(self, session_id: str, key: str) -> Optional[Dict[str, Any]]:
        return self.load_session(session_id).get("downloads", {}).get(key)

    def set_download(self, session_id: str, key: str, path: str, sha256: str) -> None:
        with _LOCK:
            data = self.load_session(session_id)
            data.setdefault("downloads", {})[key] = {
                "path": path, "sha256": sha256, "time": _now()
            }
            self.save_session(session_id, data)
