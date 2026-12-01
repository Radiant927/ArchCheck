"""ArchCheck tools as a standalone MCP server (stdio, JSON-RPC 2.0).

Exposes the same seven tools the AgentArts runtime uses — model loading, spec
retrieval, the deterministic rule engine, self-review, 3D highlighting and the
two multi-agent handoffs — to any MCP client (Claude Desktop, IDE agents, …).

Design contract (unchanged):
  * Every call routes through agent_runtime.tools; no new judgement logic.
  * The deterministic engine remains the only source of compliance verdicts.
  * Zero third-party dependencies: stdio + newline-delimited JSON-RPC.

Usage:
  python -m mcp_server.server

Environment:
  MCP_SESSION_ROOT   session/working directory (default: temp dir)
  MCP_LLM_ENABLED    1 = wire llm.client.chat for analyse_domains/consult_reviewer
                     (without it those two degrade deterministically)
  DISABLE_SEMANTIC   1 = keyword RAG (recommended)

MCP client config example (Claude Desktop):
  {"mcpServers": {"archcheck": {"command": "python",
    "args": ["-m", "mcp_server.server"],
    "env": {"MCP_LLM_ENABLED": "1", "DISABLE_SEMANTIC": "1"}}}}
"""
import json
import os
import sys
import tempfile
import traceback
import uuid

from agent_runtime import tools

SERVER_INFO = {"name": "archcheck-tools", "version": "1.0.0"}
PROTOCOL_VERSION = "2024-11-05"

_CTX = None


def _ctx():
    """One long-lived tool context per MCP connection (session memory)."""
    global _CTX
    if _CTX is not None:
        return _CTX
    from agent_runtime.session import SessionStore
    root = os.environ.get("MCP_SESSION_ROOT") or os.path.join(
        tempfile.gettempdir(), "archcheck_mcp", uuid.uuid4().hex[:8])
    store = SessionStore(root)
    ctx = tools.ToolContext(store, "mcp-session", lang="zh")
    if os.environ.get("MCP_LLM_ENABLED", "0").strip() in ("1", "true", "yes", "on"):
        try:
            import llm.client as llm
            if llm.available():
                ctx.llm_chat = llm.chat
        except Exception:
            pass
    _CTX = ctx
    return ctx


def _tool_list():
    out = []
    for schema in tools.MULTI_TOOL_SCHEMAS:
        fn = schema.get("function", {})
        out.append({
            "name": fn.get("name", ""),
            "description": fn.get("description", ""),
            "inputSchema": fn.get("parameters", {"type": "object", "properties": {}}),
        })
    return out


def _result(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}


def _handle_tools_call(params):
    name = (params or {}).get("name", "")
    args = (params or {}).get("arguments") or {}
    try:
        envelope = tools.call_tool(_ctx(), name, args)
    except tools.ToolError as exc:
        return _result(json.dumps({"ok": False, "error": "tool_error",
                                   "message": str(exc)}, ensure_ascii=False),
                       is_error=True)
    except Exception as exc:  # defensive: never kill the connection
        return _result(f"{type(exc).__name__}: {exc}", is_error=True)
    ok = bool(envelope.get("ok"))
    return _result(json.dumps(envelope, ensure_ascii=False, default=str),
                   is_error=not ok)


def handle_message(msg):
    """Return a JSON-RPC response dict, or None for notifications."""
    method = msg.get("method")
    rid = msg.get("id")
    if method is None:
        return None
    try:
        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            }
        elif method in ("notifications/initialized", "initialized"):
            return None
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": _tool_list()}
        elif method == "tools/call":
            result = _handle_tools_call(msg.get("params") or {})
        else:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": f"method not found: {method}"}}
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        sys.stderr.write(traceback.format_exc())
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32603, "message": detail}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def serve(stdin=None, stdout=None):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32700, "message": "parse error"}}
        else:
            resp = handle_message(msg)
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()


if __name__ == "__main__":
    serve()
