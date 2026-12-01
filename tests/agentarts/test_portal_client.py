"""Phase-2 platform adapter: result alignment and backend gating (no network)."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from web import portal_client as pc  # noqa: E402


def _local_issue(rid, ftype, loc="R1", fid="L1", gids=("g1",)):
    return {"rule_id": rid, "type": ftype, "severity": "High", "title": rid,
            "location": loc, "floor_id": fid, "floor_name": f"L1",
            "element_global_ids": list(gids)}


def _runtime_finding(rid, ftype, loc="R1", fid="L1", gids=None):
    out = {"rule_id": rid, "type": ftype, "severity": "High", "title": rid,
           "location": loc, "floor_id": fid}
    if gids:
        out["element_global_ids"] = list(gids)
    return out


def _local_review():
    issues = [_local_issue("CIVIL-001", "civil"),
              _local_issue("EEE-001", "eee", loc="R2", gids=("g2",)),
              _local_issue("MEP-003", "mep", loc="R3", gids=("g3",))]
    return {"all_issues": issues, "conflicts": [],
            "predictive_results": [{"rule_id": "PRED-1"}],
            "predictive_ranking": [], "predictive_monitor": {},
            "coverage_findings": [], "clash_candidates": [],
            "discipline_checked": {}, "discipline_notes": {}}


def test_align_maps_runtime_findings_to_local_geometry():
    local = _local_review()
    runtime = {"findings": [_runtime_finding("CIVIL-001", "civil"),
                            _runtime_finding("MEP-003", "mep", loc="R3")]}
    out = pc.align_results(local, runtime)
    assert [i["rule_id"] for i in out["all_issues"]] == ["CIVIL-001", "MEP-003"]
    # matched issues keep local geometry-bearing objects
    assert out["all_issues"][0] is local["all_issues"][0]
    # findings not returned by the runtime are dropped (runtime is authoritative)
    assert len(out["civil_results"]) == 1 and out["eee_results"] == []


def test_align_synthesises_when_no_geometry_match():
    runtime = {"findings": [_runtime_finding("GEN-999", "mep", loc="R9")]}
    out = pc.align_results(_local_review(), runtime)
    assert len(out["all_issues"]) == 1
    assert out["all_issues"][0]["rule_id"] == "GEN-999"
    assert out["mep_results"][0]["rule_id"] == "GEN-999"


def test_align_returns_none_without_runtime_findings():
    assert pc.align_results(_local_review(), {"findings": []}) is None
    assert pc.align_results(_local_review(), None) is None


def test_align_keeps_platform_only_capabilities():
    out = pc.align_results(_local_review(),
                           {"findings": [_runtime_finding("CIVIL-001", "civil")]})
    assert out["predictive_results"] == [{"rule_id": "PRED-1"}]


def test_backend_mode_gating(monkeypatch):
    monkeypatch.setattr(pc, "PORTAL_URL", "http://127.0.0.1:8081")
    monkeypatch.setattr(pc, "_BACKEND", "auto")
    assert pc.backend_mode(healthy=True) == "remote"
    assert pc.backend_mode(healthy=False) == "local"
    monkeypatch.setattr(pc, "_BACKEND", "local")
    assert pc.backend_mode(healthy=True) == "local"
    monkeypatch.setattr(pc, "_BACKEND", "auto")
    monkeypatch.setattr(pc, "PORTAL_URL", "")
    assert pc.backend_mode(healthy=False) == "local"


def test_remote_eligible_respects_ifc_mode(monkeypatch):
    monkeypatch.setattr(pc, "_BACKEND", "auto")
    monkeypatch.setattr(pc, "PORTAL_URL", "http://portal")
    monkeypatch.setattr(pc, "_IFC_MODE", "path")
    assert pc.remote_eligible(r"C:\tmp\a.ifc", healthy=True)
    monkeypatch.setattr(pc, "_IFC_MODE", "url")
    assert not pc.remote_eligible(r"C:\tmp\a.ifc", healthy=True)
    assert pc.remote_eligible("https://obs/x.ifc?sig=1", healthy=True)


def test_message_mentions_local_hook_only_for_paths():
    path_msg = pc._message(r"C:\tmp\a.ifc", "sg", "zh")
    assert "IFC_LOCAL_PATH=1" in path_msg
    url_msg = pc._message("https://obs/x.ifc", "sg", "zh")
    assert "IFC_LOCAL_PATH" not in url_msg and "https://obs/x.ifc" in url_msg
