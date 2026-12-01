"""AgentArts high-code runtime package.

Import order matters: ``config`` maps the platform/MaaS environment variables
onto the names read by ``llm/client.py``; everything else is imported after.
"""
from . import config  # noqa: F401  (must run before core/agents/llm imports)
from . import compat

compat.install()

from . import llm_guard

llm_guard.install()

__all__ = ["config", "compat", "llm_guard"]
