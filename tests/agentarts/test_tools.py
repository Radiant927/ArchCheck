"""Tests for the four deterministic agent tools (task list 2.7).

Fast tests use synthetic models / patched retrieval; the full office_3f chain
is gated behind ARCHCHECK_E2E=1 like the pipeline smoke test.
"""
import os

import pytest

from agent_runtime import config, llm_guard, tools
from agent_runtime.session import SessionStore

ENVELOPE_KEYS = {"ok", "data", "digest"}


@pytest.fixture
def ctx(tmp_path):
    return tools.ToolContext(SessionStore(tmp_path), "s-tools-001", lang="zh")


def _issue(rule_id, dtype, severity="High", gids=None):
    out = {"rule_id": rule_id, "type": dtype, "severity": severity,
           "title": "t", "description": "d", "location": "loc",
           "floor_name": "1F", "code_ref": "GB X"}
    if gids is not None:
        out["element_global_ids"] = gids
    return out


# ---------------------------------------------------------------------------
# domain filtering (2.3, 2.7)
# ---------------------------------------------------------------------------
def test_domain_filter_maps_fire_to_civil_and_building():
    issues = [_issue("C1", "civil"), _issue("B1", "building"),
              _issue("E1", "eee"), _issue("M1", "mep"), _issue("S1", "structural")]
    fire = tools._filter_by_domain(issues, "fire")
    assert {i["rule_id"] for i in fire} == {"C1", "B1"}
    assert {i["rule_id"] for i in tools._filter_by_domain(issues, "eee")} == {"E1"}
    assert {i["rule_id"] for i in tools._filter_by_domain(issues, "mep")} == {"M1"}
    assert {i["rule_id"] for i in tools._filter_by_domain(issues, "structural")} == {"S1"}
    assert len(tools._filter_by_domain(issues, "all")) == len(issues)


# ---------------------------------------------------------------------------
# ordering guards and envelope shape
# ---------------------------------------------------------------------------
def test_rule_check_requires_loaded_model(ctx):
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "run_rule_check", {"domain": "fire"})


def test_self_review_requires_prior_review(ctx):
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "self_review", {})


def test_unknown_tool_and_bad_arguments(ctx):
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "no_such_tool", {})
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "search_spec", {})
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "run_rule_check", {"domain": "bogus"})


def test_load_ifc_model_requires_url(ctx):
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "load_ifc_model", {})


# ---------------------------------------------------------------------------
# load_ifc_model with patched ingestion (fast, no real IFC)
# ---------------------------------------------------------------------------
def _patch_ingestion(monkeypatch, fatal=False, source="ifc"):
    monkeypatch.setattr(tools.obs_store, "download_ifc",
                        lambda url, d, sid, store, progress=None:
                        (d / "input.ifc", "sha-abc", 1024))
    monkeypatch.setattr(tools, "parse_ifc", lambda path: {
        "project_name": "Synthetic Tower",
        "qa": {"score": 88, "fatal": fatal,
               "checks": [{"id": "spaces", "level": "warn",
                           "message": "缺少空间", "message_en": "no spaces"}],
               "stats": {"storeys": 3}},
    })
    monkeypatch.setattr(tools, "build_review_data",
                        lambda struct: {"source": source, "project_name": "Synthetic Tower",
                                        "floors": [{"floor_id": "F1"}]})
    monkeypatch.setattr(tools, "enrich_review_data", lambda bdata: None)


def test_load_ifc_model_success_and_cache_reuse(ctx, monkeypatch):
    _patch_ingestion(monkeypatch)
    out = tools.call_tool(ctx, "load_ifc_model",
                          {"ifc_url": "https://b.obs.cn-southwest-2.myhuaweicloud.com/a.ifc?X-Signature=secret"})
    assert set(out.keys()) == ENVELOPE_KEYS and out["ok"] is True
    assert out["data"]["project"] == "Synthetic Tower"
    assert out["data"]["floors"] == 1
    # digest must never carry the presigned query string
    assert "secret" not in out["digest"] and "X-Signature" not in out["digest"]

    # second load of the same sha256 hits the session cache (4.2)
    out2 = tools.call_tool(ctx, "load_ifc_model",
                           {"ifc_url": "https://b.obs.cn-southwest-2.myhuaweicloud.com/a.ifc?X-Signature=other"})
    assert out2["ok"] is True and out2["data"]["cached"] is True

    persisted = ctx.store.load_session(ctx.session_id)["agent_state"]
    assert persisted["model"]["sha256"] == "sha-abc"
    assert "X-Signature" not in persisted["model"]["source"]


def test_load_ifc_model_fatal_qa_blocks_review(ctx, monkeypatch):
    _patch_ingestion(monkeypatch, fatal=True)
    out = tools.call_tool(ctx, "load_ifc_model",
                          {"ifc_url": "https://b.obs.cn-southwest-2.myhuaweicloud.com/a.ifc"})
    assert out["ok"] is False and "qa" in out["data"]
    # a blocked model must not be reviewable
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "run_rule_check", {"domain": "all"})


# ---------------------------------------------------------------------------
# search_spec (2.2): structured evidence, source filenames, no LLM prose
# ---------------------------------------------------------------------------
def test_search_spec_returns_structured_evidence(ctx, monkeypatch):
    monkeypatch.setattr(tools, "_retrieve_evidence",
                        lambda query, top_k: [
                            {"doc": "GB_55037.txt", "score": 0.71, "text": "疏散门净宽不应小于 0.9m"},
                            {"doc": "Fire_Code_2023.txt", "score": 0.66, "text": "exit door width"},
                        ])
    out = tools.call_tool(ctx, "search_spec", {"query": "疏散门宽度", "domain": "fire"})
    assert out["ok"] is True
    ev = out["data"]["evidence"]
    assert {e["doc"] for e in ev} == {"GB_55037.txt", "Fire_Code_2023.txt"}
    assert all(set(e.keys()) == {"doc", "score", "snippet"} for e in ev)


def test_search_spec_domain_hint_soft_filters(ctx, monkeypatch):
    monkeypatch.setattr(tools, "_retrieve_evidence",
                        lambda query, top_k: [
                            {"doc": "Building_Control_Act.txt", "score": 0.7, "text": "x"},
                            {"doc": "GB_55037.txt", "score": 0.6, "text": "y"},
                        ])
    out = tools.call_tool(ctx, "search_spec", {"query": "防火", "domain": "fire"})
    docs = {e["doc"] for e in out["data"]["evidence"]}
    assert docs == {"GB_55037.txt"}


# ---------------------------------------------------------------------------
# self_review hard isolation (approval point 2)
# ---------------------------------------------------------------------------
def _seed_review(ctx):
    ctx.state.model = {"qa": {"checks": [
        {"id": "unit", "level": "ok", "message": "单位正常", "message_en": "ok"},
        {"id": "spaces", "level": "warn", "message": "缺少房间", "message_en": "no rooms"},
    ]}}
    ctx.state.last_review = {
        "domain": "all", "standard": "sg", "issue_count": 1,
        "findings": [_issue("CIVIL-001", "civil")],
        "results": {
            "coverage_findings": [
                {"rule_id": "M1", "title": "管道规则（未检查）", "severity": "NotChecked",
                 "description": "缺字段 diameter_m"}],
            "conflicts": [
                {"title": "1F 门厅冲突区", "floor_name": "1F", "location": "门厅",
                 "related_issues": "civil: a | eee: b"}],
        },
    }


def test_self_review_is_hard_isolated(ctx):
    _seed_review(ctx)
    original = ctx.state.last_review["results"]
    out = tools.call_tool(ctx, "self_review", {})

    assert set(out.keys()) == ENVELOPE_KEYS
    # return structure contains ONLY the three allowed collections (no findings)
    assert set(out["data"].keys()) == {"suggestions", "gaps", "conflicts"}
    assert "findings" not in out["data"]
    assert len(out["data"]["gaps"]) == 2          # one QA warn + one coverage gap
    assert out["data"]["conflicts"][0]["location"] == "门厅"

    # mutating the returned payload must not touch the stored engine results
    out["data"]["gaps"].clear()
    out["data"]["conflicts"].append({"title": "injected"})
    assert len(ctx.state.last_review["results"]["coverage_findings"]) == 1
    assert original is ctx.state.last_review["results"]
    assert all("injected" != c.get("title")
               for c in ctx.state.last_review["results"]["conflicts"])


def test_run_rule_check_rejects_bad_standard(ctx, monkeypatch):
    _patch_ingestion(monkeypatch)
    tools.call_tool(ctx, "load_ifc_model",
                    {"ifc_url": "https://b.obs.cn-southwest-2.myhuaweicloud.com/a.ifc"})
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "run_rule_check", {"domain": "all", "standard": "jp"})


# ---------------------------------------------------------------------------
# highlight_component (7.3): viewer directive only, fixed wording
# ---------------------------------------------------------------------------
def test_highlight_component_dedupes_global_ids(ctx):
    out = tools.call_tool(ctx, "highlight_component",
                          {"global_ids": ["g1", "g2", "g1"]})
    assert set(out.keys()) == ENVELOPE_KEYS and out["ok"] is True
    assert out["data"]["global_ids"] == ["g1", "g2"]
    assert out["data"]["count"] == 2
    assert out["digest"] == "已下发高亮指令至三维视图（2 个构件）"


def test_highlight_component_resolves_rule_ids_from_review(ctx):
    ctx.state.last_review = {"findings": [
        {"rule_id": "CIVIL-004", "element_global_ids": ["g1", "g2"]},
        {"rule_id": "CIVIL-007", "element_global_ids": []},
    ]}
    out = tools.call_tool(ctx, "highlight_component", {"rule_ids": ["CIVIL-004"]})
    assert out["data"]["global_ids"] == ["g1", "g2"]


def test_highlight_component_requires_resolvable_ids(ctx):
    with pytest.raises(tools.ToolError):
        tools.call_tool(ctx, "highlight_component", {})
    with pytest.raises(tools.ToolError):
        # rule_ids need a completed review
        tools.call_tool(ctx, "highlight_component", {"rule_ids": ["CIVIL-004"]})


# ---------------------------------------------------------------------------
# Full deterministic chain on the real sample model (gated)
# ---------------------------------------------------------------------------
@pytest.mark.skipif(os.environ.get("ARCHCHECK_E2E") != "1",
                    reason="set ARCHCHECK_E2E=1 to run the full office_3f chain")
def test_office_3f_tool_chain(tmp_path, repo_root, monkeypatch):
    monkeypatch.setattr(config, "ALLOW_LOCAL_PATH", True)
    llm_guard.begin(0)
    store = SessionStore(tmp_path)
    ctx = tools.ToolContext(store, "s-e2e-tools", lang="zh")

    loaded = tools.call_tool(ctx, "load_ifc_model", {
        "ifc_url": str(repo_root / "bim" / "samples" / "office_3f.ifc")})
    assert loaded["ok"] is True

    reviewed = tools.call_tool(ctx, "run_rule_check", {"domain": "all", "standard": "sg"})
    assert reviewed["ok"] is True
    assert isinstance(reviewed["data"]["findings"], list)
    # every serialized finding uses the uniform finding keys; physical findings
    # carry element_global_ids for the phase-2 highlighter (2.4, 2.7)
    for f in reviewed["data"]["findings"]:
        assert "rule_id" in f and "severity" in f
        if f.get("element_global_ids"):
            assert all(isinstance(g, str) and g for g in f["element_global_ids"])

    # tool output carries structured fields only — no free-form LLM verdict keys
    allowed = {"domain", "standard", "issue_count", "by_severity", "not_checked_count",
               "conflict_count", "findings_truncated", "findings", "not_checked"}
    assert set(reviewed["data"].keys()) <= allowed

    introspected = tools.call_tool(ctx, "self_review", {})
    assert set(introspected["data"].keys()) == {"suggestions", "gaps", "conflicts"}

    # same-session reload is served from cache (acceptance 4.2)
    again = tools.call_tool(ctx, "load_ifc_model", {
        "ifc_url": str(repo_root / "bim" / "samples" / "office_3f.ifc")})
    assert again["data"]["cached"] is True
