"""MCP server protocol tests (subprocess over stdio, no external deps)."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _start(env_extra=None):
    import os
    env = dict(os.environ)
    env.update({"DISABLE_SEMANTIC": "1", "MCP_LLM_ENABLED": "0",
                "MCP_SESSION_ROOT": tempfile.mkdtemp(prefix="mcp_test_"),
                "PYTHONIOENCODING": "utf-8"})
    if env_extra:
        env.update(env_extra)
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "mcp_server.server"],
        cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=env)
    return proc


def _rpc(proc, msg):
    proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, "server closed the stream"
    return json.loads(line)


def test_initialize_and_tool_list():
    proc = _start()
    try:
        init = _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {}})
        assert init["result"]["serverInfo"]["name"] == "archcheck-tools"
        assert "tools" in init["result"]["capabilities"]
        listed = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in listed["result"]["tools"]}
        assert names == {"load_ifc_model", "search_spec", "run_rule_check",
                         "self_review", "highlight_component",
                         "analyse_domains", "consult_reviewer"}
        for t in listed["result"]["tools"]:
            assert t["inputSchema"].get("type") == "object"
    finally:
        proc.kill()


def test_tool_call_search_spec_and_stateful_rule_check():
    proc = _start()
    try:
        _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        spec = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                           "params": {"name": "search_spec",
                                      "arguments": {"query": "GB 55037 疏散门 净宽",
                                                    "domain": "fire"}}})
        assert spec["result"]["isError"] is False
        env = json.loads(spec["result"]["content"][0]["text"])
        assert env["ok"] is True and env.get("data", {}).get("evidence")
        # rule check before any model is loaded must fail gracefully (isError)
        rc = _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                         "params": {"name": "run_rule_check",
                                    "arguments": {"domain": "all"}}})
        assert rc["result"]["isError"] is True
    finally:
        proc.kill()


def test_unknown_tool_and_method():
    proc = _start()
    try:
        _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        bad = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "no_such_tool", "arguments": {}}})
        assert bad["result"]["isError"] is True
        nf = _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "nope"})
        assert nf["error"]["code"] == -32601
    finally:
        proc.kill()
