"""Per-review LLM budget guard.

Existing modules call ``llm.client.chat`` directly, so we patch the module
attribute once at startup. State is thread-local: reviews and follow-up advice
can run on different threads without sharing a counter.
"""
import threading

from . import config
from llm import client as _client

_tls = threading.local()
_installed = False
_orig_chat = _client.chat
_orig_available = _client.available


def begin(max_calls=None) -> None:
    _tls.calls = 0
    _tls.max_calls = int(max_calls or config.LLM_MAX_CALLS_PER_REVIEW)
    _tls.tokens = 0
    _tls.degraded = False


def _state():
    if not hasattr(_tls, "calls"):
        begin()
    return _tls


def chat(system, user, *args, **kwargs):
    st = _state()
    if not config.LLM_ENABLED or st.calls >= st.max_calls:
        st.degraded = True
        return ""
    st.calls += 1
    out = _orig_chat(system, user, *args, **kwargs)
    st.tokens += (len(system or "") + len(user or "")) // 3 + len(out or "") // 3
    if not out:
        st.degraded = True
    return out


def available() -> bool:
    if not config.LLM_ENABLED:
        return False
    try:
        return bool(_orig_available())
    except Exception:
        return False


def install() -> None:
    global _installed
    if _installed:
        return
    _client.chat = chat
    _client.available = available
    _installed = True


def usage() -> dict:
    st = _state()
    return {
        "llm_calls": int(getattr(st, "calls", 0)),
        "llm_tokens_est": int(getattr(st, "tokens", 0)),
        "degraded": bool(getattr(st, "degraded", False)),
    }
