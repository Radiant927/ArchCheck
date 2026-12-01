"""Request/response shapes for the single ``/invocations`` entrypoint."""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
VALID_ACTIONS = {"auto", "review", "status", "advice", "report", "help", "agent", "diag"}
VALID_STANDARDS = {"cn", "sg"}
VALID_LANGUAGES = {"zh", "en"}


@dataclass
class AgentRequest:
    action: str = "auto"
    message: str = ""
    ifc_url: Optional[str] = None
    standard: str = "sg"
    language: Optional[str] = None
    job_id: Optional[str] = None
    arbitrate: bool = False
    stream: bool = False
    session_id: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: Any) -> "AgentRequest":
        payload = payload if isinstance(payload, dict) else {}
        message = str(payload.get("message") or payload.get("prompt") or "").strip()
        action = str(payload.get("action") or "auto").strip().lower()
        if action not in VALID_ACTIONS:
            action = "auto"
        standard = str(payload.get("standard") or "sg").strip().lower()
        if standard not in VALID_STANDARDS:
            standard = "sg"
        language = str(payload.get("language") or "").strip().lower() or None
        if language not in VALID_LANGUAGES:
            language = None
        ifc_url = payload.get("ifc_url") or payload.get("url")
        if not ifc_url:
            found = URL_RE.search(message)
            if found:
                ifc_url = found.group(0).rstrip(").,;]")
        return cls(
            action=action,
            message=message,
            ifc_url=str(ifc_url).strip() if ifc_url else None,
            standard=standard,
            language=language,
            job_id=payload.get("job_id"),
            arbitrate=bool(payload.get("arbitrate", False)),
            stream=bool(payload.get("stream", False)),
            session_id=payload.get("session_id"),
            raw=payload,
        )


def ok(**kwargs) -> Dict[str, Any]:
    out = {"ok": True}
    out.update(kwargs)
    return out


def fail(code: str, message: str, **kwargs) -> Dict[str, Any]:
    out = {"ok": False, "error": code, "message": message}
    out.update(kwargs)
    return out
