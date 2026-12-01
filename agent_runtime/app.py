"""Entry shim.

The AgentArts runtime expects ``app:app`` at the container root. This module is
copied to ``/app/app.py`` by ``Dockerfile.agentarts``; the actual implementation
lives in ``agent_runtime/runtime_app.py``.
"""
import os

from agent_runtime.runtime_app import app

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("AGENT_RUN_PORT", "8080")))
