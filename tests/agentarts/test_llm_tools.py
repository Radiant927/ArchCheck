"""Tests for the function-calling layer in llm/client.py (task list 1.5).

Covers the three required mock cases — native tool_calls, plain-text answer,
malformed arguments — plus the JSON-planning fallback protocol and the
error envelope the orchestrator relies on for graceful degradation.
"""
import json

import pytest

from llm import client


class _FakeResp:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = {} if payload is None else payload
        self.text = text if text is not None else json.dumps(self._payload)

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


@pytest.fixture
def openai_style(monkeypatch):
    monkeypatch.setattr(client, "API_STYLE", "openai")
    monkeypatch.setattr(client, "BASE_URL", "https://api.example.com")
    monkeypatch.setattr(client, "API_KEY", "sk-test")
    monkeypatch.setattr(client, "MODEL", "test-model")


_TOOLS = [{
    "type": "function",
    "function": {
        "name": "run_rule_check",
        "description": "运行确定性规则引擎审查",
        "parameters": {
            "type": "object",
            "properties": {"domain": {"type": "string"}},
            "required": ["domain"],
        },
    },
}]


def _openai_msg(content=None, tool_calls=None, finish="tool_calls"):
    msg = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return _FakeResp(payload={
        "id": "chatcmpl-1",
        "choices": [{"message": msg, "finish_reason": finish}],
    })


def test_native_tool_calls_are_parsed(openai_style, monkeypatch):
    raw_calls = [{
        "id": "call_abc",
        "type": "function",
        "function": {
            "name": "run_rule_check",
            "arguments": json.dumps({"domain": "fire"}),
        },
    }]
    monkeypatch.setattr(client.requests, "post",
                        lambda *a, **k: _openai_msg(tool_calls=raw_calls))

    out = client.chat_tools([{"role": "user", "content": "查消防"}], _TOOLS)

    assert out["finish_reason"] == "tool_calls"
    assert out["content"] == ""
    assert len(out["tool_calls"]) == 1
    call = out["tool_calls"][0]
    assert call["id"] == "call_abc"
    assert call["name"] == "run_rule_check"
    assert call["arguments"] == {"domain": "fire"}


def test_plain_text_response_has_no_calls(openai_style, monkeypatch):
    monkeypatch.setattr(
        client.requests, "post",
        lambda *a, **k: _openai_msg(content="请先提供需要审查的 IFC 模型链接。",
                                    finish="stop"),
    )

    out = client.chat_tools([{"role": "user", "content": "你好"}], _TOOLS)

    assert out["finish_reason"] == "stop"
    assert out["tool_calls"] == []
    assert "IFC" in out["content"]


def test_malformed_arguments_raise(openai_style, monkeypatch):
    raw_calls = [{
        "id": "call_bad",
        "type": "function",
        "function": {"name": "load_ifc_model", "arguments": "{not-json"},
    }]
    monkeypatch.setattr(client.requests, "post",
                        lambda *a, **k: _openai_msg(tool_calls=raw_calls))

    with pytest.raises(client.ToolCallError):
        client.chat_tools([{"role": "user", "content": "加载模型"}], _TOOLS)


def test_transport_failure_returns_error_envelope(openai_style, monkeypatch):
    def _raise(*a, **k):
        raise client.requests.RequestException("connection reset")

    monkeypatch.setattr(client.requests, "post", _raise)

    out = client.chat_tools([{"role": "user", "content": "ping"}], _TOOLS)

    assert out["finish_reason"] == "error"
    assert out["tool_calls"] == []
    assert out["content"] == ""


def test_unsupported_tools_400_switches_to_json_fallback(openai_style, monkeypatch):
    calls = iter([
        _FakeResp(status_code=400, text="tools are unsupported by this model"),
    ])
    monkeypatch.setattr(client.requests, "post", lambda *a, **k: next(calls))
    fallback_text = (
        f"```{client._TOOL_FALLBACK_MARKER}\n"
        '{"tool_calls":[{"name":"run_rule_check",'
        '"arguments":{"domain":"fire","standard":"cn"}}]}\n```'
    )
    monkeypatch.setattr(client, "chat", lambda *a, **k: fallback_text)

    out = client.chat_tools([{"role": "user", "content": "查消防"}], _TOOLS)

    assert out["finish_reason"] == "tool_calls"
    assert out["tool_calls"][0]["name"] == "run_rule_check"
    assert out["tool_calls"][0]["arguments"] == {"domain": "fire", "standard": "cn"}


def test_fallback_plain_text_is_final_answer(monkeypatch):
    monkeypatch.setattr(client, "API_STYLE", "anthropic")
    monkeypatch.setattr(client, "chat",
                        lambda *a, **k: "请先上传 IFC 模型，我才能开始审查。")

    out = client.chat_tools([{"role": "user", "content": "开始"}], _TOOLS)

    assert out["finish_reason"] == "stop"
    assert out["tool_calls"] == []
    assert "IFC" in out["content"]


def test_fallback_bad_json_retries_then_errors(monkeypatch):
    monkeypatch.setattr(client, "API_STYLE", "anthropic")
    attempts = {"n": 0}

    def _bad_chat(*a, **k):
        attempts["n"] += 1
        return '{"tool_calls": [{"name": "run_rule_check", "arguments": }]}'

    monkeypatch.setattr(client, "chat", _bad_chat)

    out = client.chat_tools([{"role": "user", "content": "查消防"}],
                            _TOOLS, retries=2)

    assert attempts["n"] == 2
    assert out["finish_reason"] == "error"
    assert out["tool_calls"] == []


def test_fallback_recovers_after_one_bad_reply(monkeypatch):
    monkeypatch.setattr(client, "API_STYLE", "anthropic")
    good = (
        f"```{client._TOOL_FALLBACK_MARKER}\n"
        '{"tool_calls":[{"name":"search_spec","arguments":{"query":"疏散宽度"}}]}\n```'
    )
    replies = iter(['{"tool_calls": [', good])
    monkeypatch.setattr(client, "chat", lambda *a, **k: next(replies))

    out = client.chat_tools([{"role": "user", "content": "查规范"}],
                            _TOOLS, retries=3)

    assert out["finish_reason"] == "tool_calls"
    assert out["tool_calls"][0]["name"] == "search_spec"
