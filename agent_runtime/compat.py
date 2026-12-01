"""Runtime-only compatibility switches applied before the pipeline imports."""
from . import config


def install() -> None:
    if not config.DISABLE_SEMANTIC:
        return
    try:
        from kb import semantic
    except Exception:
        return
    # reviewer/arbitrator already fall back to keyword search when this returns
    # an empty list; stubbing it prevents a multi-GB model download on first use.
    semantic.search = lambda *args, **kwargs: []
    semantic.accept = lambda *args, **kwargs: True
