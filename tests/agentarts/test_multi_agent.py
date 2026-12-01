"""Multi-agent layer tests (single-runtime specialists).

Offline and deterministic: the specialist LLM is a scripted plain
(system, user) chat, and the supervisor is the existing ScriptedLLM pattern.
No network, no real rule data — reviews are seeded as engine-shaped dicts.
"""
import json

import pytest

from agent_runtime import config, orchestrator, tools
from agent_runtime.multi import MissionBudget
from agent_runtime.session import SessionStore


# ---------------------------------------------------------------------------
# Fixtures and scripted doubles
# ---------------------------------------------------------------------------
@pytest.fixture
def store(tmp_path):
    return SessionStore(tmp_path)


class ScriptedSupervisor:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def __call__(self, messages, schemas, **kwargs):
        i = min(self.calls, len(self.replies) - 1)
        self.calls += 1
        return self.replies[i]


def _tool_call(call_id, name, arguments):
    return {"content": "", "finish_reason": "tool_calls",
            "tool_calls": [{"id": call_id, "name": name, "arguments": arguments}]}


def _final(text):
    return {"content": text, "finish_reason": "stop", "tool_calls": []}


def _patch_ingestion(monkeypatch):
    monkeypatch.setattr(tools.obs_store, "download_ifc",
                        lambda url, d, sid, store, progress=None:
                        (d / "input.ifc", "sha-multi", 2048))
    monkeypatch.setattr(tools, "parse_ifc", lambda path: {
        "project_name": "Multi Tower",
        "qa": {"score": 90, "fatal": False, "checks": [], "stats": {"storeys": 2}},
    })
    monkeypatch.setattr(tools, "build_review_data",
                        lambda struct: {"source": "ifc", "project_name": "Multi Tower",
                                        "floors": [{"floor_id": "F1"}]})
    monkeypatch.setattr(tools, "enrich_review_data", lambda bdata: None)


def _finding(rule_id, dtype, gid=None, severity="High"):
    out = {"rule_id": rule_id, "type": dtype, "severity": severity,
           "title": rule_id, "description": "d", "location": "1F",
           "floor_name": "1F", "code_ref": "GB X",
           "review_status": "unreviewed", "review_evidence": ""}
    if gid:
        out["element_global_ids"] = [gid]
    return out


def _seed_all_domain_review(ctx):
    ctx.state.last_review = {
        "domain": "all", "standard": "sg", "issue_count": 4,
        "findings": [
            _finding("CIVIL-001", "civil", "g-civil-1"),
            _finding("EEE-001", "eee", "g-eee-1"),
            _finding("MEP-001", "mep"),
            _finding("STR-001", "structural", "g-str-1"),
        ],
        "results": {
            "coverage_findings": [
                {"rule_id": "GAP-1", "type": "mep", "severity": "NotChecked",
                 "title": "缺管径", "description": "x"},
            ],
            "conflicts": [
                {"title": "门厅冲突", "floor_name": "1F", "location": "门厅",
                 "type": "civil"},
            ],
        },
    }


class DomainChat:
    """Returns valid specialist JSON, including fabricated ids that must be
    filtered out, so the verdict-isolation rule is tested end to end."""

    def __init__(self):
        self.calls = 0
        self.systems = []

    def __call__(self, system, user, max_tokens=None):
        self.calls += 1
        self.systems.append(system)
        if "复核 Agent" in system:
            return json.dumps({
                "conflicts": [{"title": "门厅冲突", "why": "两专业处置不一致"}],
                "manual_review": [
                    {"rule_id": "CIVIL-001", "reason": "边界情形需人工确认"},
                    {"rule_id": "FAKE-RULE", "reason": "编造编号，应被过滤"},
                ],
                "evidence_gaps": [{"rule_id": "GAP-1", "reason": "缺管径字段"}],
            }, ensure_ascii=False)
        payload = {
            "headline": "本域发现重点问题",
            "top_findings": [
                {"rule_id": None, "severity": "High", "code_ref": "GB",
                 "explanation": "占位，下面按域修正", "action": "整改"},
            ],
            "not_checked": ["GAP-1", "GHOST-GAP"],
            "highlight_gids": [],
        }
        if "消防" in system:
            payload["top_findings"] = [
                {"rule_id": "CIVIL-001", "severity": "High", "code_ref": "GB",
                 "explanation": "疏散门净宽不足", "action": "加宽门洞"},
                {"rule_id": "FAKE-999", "severity": "High", "code_ref": "?",
                 "explanation": "模型编造的问题", "action": "无"},
            ]
            payload["highlight_gids"] = ["g-civil-1", "g-ghost"]
        elif "电气" in system:
            payload["top_findings"] = [
                {"rule_id": "EEE-001", "severity": "Medium", "code_ref": "GB",
                 "explanation": "配电间距不足", "action": "调整箱体"},
            ]
            payload["highlight_gids"] = ["g-eee-1"]
        elif "水暖通" in system:
            payload["top_findings"] = [
                {"rule_id": "MEP-001", "severity": "Low", "code_ref": "GB",
                 "explanation": "管道碰撞", "action": "改路由"},
            ]
        elif "结构" in system:
            payload["top_findings"] = [
                {"rule_id": "STR-001", "severity": "High", "code_ref": "GB",
                 "explanation": "承重构件异常", "action": "复核结构"},
            ]
            payload["highlight_gids"] = ["g-str-1"]
        return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------------------
# MissionBudget
# ---------------------------------------------------------------------------
def test_mission_budget_caps_calls():
    budget = MissionBudget(timeout_s=30, max_calls=2)
    assert budget.try_consume() is True
    assert budget.try_consume() is True
    assert budget.try_consume() is False
    assert budget.remaining_calls() == 0


# ---------------------------------------------------------------------------
# slice_review + analyse_domains
# ---------------------------------------------------------------------------
def test_slice_review_partitions_by_domain(tmp_path):
    ctx = tools.ToolContext(SessionStore(tmp_path), "s-slice")
    _seed_all_domain_review(ctx)
    fire = tools.slice_review(ctx.state.last_review, "fire")
    assert {f["rule_id"] for f in fire["findings"]} == {"CIVIL-001"}
    mep = tools.slice_review(ctx.state.last_review, "mep")
    assert {f["rule_id"] for f in mep["findings"]} == {"MEP-001"}
    assert {n["rule_id"] for n in mep["not_checked"]} == {"GAP-1"}


def test_analyse_domains_runs_specialists_and_cleans_fabrications(tmp_path):
    ctx = tools.ToolContext(SessionStore(tmp_path), "s-analyse")
    ctx.llm_chat = DomainChat()
    ctx.budget = MissionBudget(30, 10)
    _seed_all_domain_review(ctx)

    out = tools.call_tool(ctx, "analyse_domains", {})
    assert out["ok"] is True
    data = out["data"]
    assert data["active_domains"] == ["fire", "eee", "mep", "structural"]
    assert len(data["agent_traces"]) == 4
    assert {t["agent"] for t in data["agent_traces"]} == {
        "fire_analyst", "eee_analyst", "mep_analyst", "structural_analyst"}

    by_domain = {a["domain"]: a for a in data["domain_summaries"]}
    fire = by_domain["fire"]
    assert fire["status"] == "ok"
    assert [f["rule_id"] for f in fire["top_findings"]] == ["CIVIL-001"]
    assert fire["highlight_gids"] == ["g-civil-1"]
    assert fire["not_checked"] == []  # GAP-1 belongs to mep, GHOST-GAP not allowed
    mep = by_domain["mep"]
    assert mep["not_checked"] == ["GAP-1"]
    assert ctx.state.last_analyses == data["domain_summaries"]
    # four specialist LLM calls only (reviewer is a separate tool)
    assert ctx.llm_chat.calls == 4


def test_empty_domain_skips_llm_and_failure_degrades(tmp_path):
    ctx = tools.ToolContext(SessionStore(tmp_path), "s-empty")

    class FlakyChat:
        def __init__(self):
            self.calls = 0

        def __call__(self, system, user, max_tokens=None):
            self.calls += 1
            raise RuntimeError("endpoint down")

    ctx.llm_chat = FlakyChat()
    ctx.budget = MissionBudget(30, 10)
    # only a fire finding; the other three domains have no engine findings
    ctx.state.last_review = {
        "domain": "all", "standard": "sg", "issue_count": 1,
        "findings": [_finding("CIVIL-009", "civil", "g-1")],
        "results": {"coverage_findings": [], "conflicts": []},
    }
    out = tools.call_tool(ctx, "analyse_domains", {})
    summaries = {a["domain"]: a for a in out["data"]["domain_summaries"]}
    assert summaries["eee"]["status"] == "no_findings"
    assert summaries["mep"]["status"] == "no_findings"
    assert summaries["structural"]["status"] == "no_findings"
    # fire analyst attempted one LLM call which failed -> deterministic degrade
    assert summaries["fire"]["status"] == "degraded"
    assert summaries["fire"]["top_findings"][0]["rule_id"] == "CIVIL-009"
    assert ctx.llm_chat.calls == 1


def test_analyse_requires_review(tmp_path):
    ctx = tools.ToolContext(SessionStore(tmp_path), "s-no-review")
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "analyse_domains", {})


# ---------------------------------------------------------------------------
# consult_reviewer
# ---------------------------------------------------------------------------
def test_consult_reviewer_requires_order(tmp_path):
    ctx = tools.ToolContext(SessionStore(tmp_path), "s-order")
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "consult_reviewer", {})
    ctx.state.last_self_review = {"suggestions": [], "gaps": [], "conflicts": []}
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "consult_reviewer", {})


def test_consult_reviewer_cleans_fabricated_ids(tmp_path):
    ctx = tools.ToolContext(SessionStore(tmp_path), "s-reviewer")
    chat = DomainChat()
    ctx.llm_chat = chat
    ctx.budget = MissionBudget(30, 10)
    _seed_all_domain_review(ctx)
    tools.call_tool(ctx, "analyse_domains", {})
    ctx.state.last_self_review = {
        "suggestions": [{"rule_id": "CIVIL-001", "status": "pending"}],
        "gaps": [{"id": "GAP-1", "message": "缺管径"}],
        "conflicts": [{"title": "门厅冲突"}],
    }

    out = tools.call_tool(ctx, "consult_reviewer", {})
    assert out["ok"] is True
    data = out["data"]
    assert data["status"] == "ok"
    assert [m["rule_id"] for m in data["manual_review"]] == ["CIVIL-001"]
    assert [g["rule_id"] for g in data["evidence_gaps"]] == ["GAP-1"]
    assert data["conflicts"][0]["title"] == "门厅冲突"
    assert data["agent_traces"][0]["agent"] == "reviewer_agent"


# ---------------------------------------------------------------------------
# Orchestrator: forced multi-agent chain inside the ReAct loop
# ---------------------------------------------------------------------------
def test_run_multi_forces_full_specialist_chain(store, monkeypatch):
    _patch_ingestion(monkeypatch)
    script = ScriptedSupervisor([
        _tool_call("c1", "load_ifc_model",
                   {"ifc_url": "https://b.obs.cn-southwest-2.myhuaweicloud.com/m.ifc"}),
        _tool_call("c2", "run_rule_check", {"domain": "all", "standard": "sg"}),
        _final("多智能体审查完成。"),
    ])
    orch = orchestrator.Orchestrator(store, "s-multi-full", chat_tools=script)
    result = orch.run_multi("帮我做全专业审查")

    names = [t["tool"] for t in result["trace"]]
    assert names[:3] == ["load_ifc_model", "run_rule_check", "self_review"]
    assert "analyse_domains" in names and "consult_reviewer" in names
    # self_review is forced exactly once; specialist rows carry agent identity
    assert sum(1 for t in result["trace"] if t["tool"] == "self_review") == 1
    agent_rows = [t for t in result["trace"] if t.get("agent")]
    assert {t["agent"] for t in agent_rows} >= {
        "fire_analyst", "eee_analyst", "mep_analyst",
        "structural_analyst", "reviewer_agent"}
    # the supervisor saw the multi-agent contract in its system prompt
    assert "多智能体协作" in orch.messages[0]["content"]
    # portal data contract survives the multi-agent path
    assert "findings" in result and "review" in result
    assert result["stopped_reason"] == "final_answer" and result["degraded"] is False


def test_run_multi_budget_exhaustion_degrades_deterministically(store, monkeypatch):
    monkeypatch.setattr(config, "MULTI_AGENT_MAX_LLM_CALLS", 2)
    _patch_ingestion(monkeypatch)
    script = ScriptedSupervisor([
        _tool_call("c1", "load_ifc_model",
                   {"ifc_url": "https://b.obs.cn-southwest-2.myhuaweicloud.com/m.ifc"}),
        _tool_call("c2", "run_rule_check", {"domain": "all", "standard": "sg"}),
        _final("不应到达的最终答复"),
    ])
    orch = orchestrator.Orchestrator(store, "s-multi-budget", chat_tools=script)
    result = orch.run_multi("全专业审查")

    assert result["stopped_reason"] == "budget_exhausted"
    assert result["degraded"] is True
    names = [t["tool"] for t in result["trace"]]
    # the forced chain still ran; the reviewer had no budget left
    assert "analyse_domains" in names and "consult_reviewer" in names
    reviewer = [t for t in result["trace"] if t.get("agent") == "reviewer_agent"][0]
    assert reviewer["status"] == "budget_skipped"


def test_single_agent_run_does_not_expose_specialist_tools(store, monkeypatch):
    _patch_ingestion(monkeypatch)
    seen = {}

    def capture(messages, schemas):
        seen["n_tools"] = len(schemas)
        seen["names"] = [s["function"]["name"] for s in schemas]
        return _final("直接回答，不调工具")

    orchestrator.Orchestrator(store, "s-single", chat_tools=capture).run("你好")
    assert seen["n_tools"] == 5
    assert "analyse_domains" not in seen["names"]


def test_multi_agent_schema_set_has_seven_tools():
    assert len(tools.TOOL_SCHEMAS) == 5
    assert len(tools.MULTI_TOOL_SCHEMAS) == 7
    assert {s["function"]["name"] for s in tools.MULTI_TOOL_SCHEMAS} == {
        "load_ifc_model", "search_spec", "run_rule_check", "self_review",
        "highlight_component", "analyse_domains", "consult_reviewer"}
