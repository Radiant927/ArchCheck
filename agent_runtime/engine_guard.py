"""Serialize reviews because the rule engine and i18n use process globals."""
import contextlib
import threading

from . import config

_LOCK = threading.RLock()
_SEM = threading.Semaphore(max(1, config.REVIEW_CONCURRENCY))


@contextlib.contextmanager
def review_slot():
    """Run a review with the engine's global state safely locked.

    Only one heavy review runs at a time (2 vCPU runtime). Status/help requests
    never take this slot, so polling stays responsive.
    """
    _SEM.acquire()
    try:
        with _LOCK:
            yield
    finally:
        _SEM.release()
