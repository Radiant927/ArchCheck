"""
ArchCheck — Building Plan Automated Review Platform
Multi-floor support · Standard switching (CN GB / SG FC23)
"""
import io
import hashlib
import html
import json
import threading
import os
import time
import re
import urllib.request
import uuid
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
from PIL import Image

# 3D viewer 点击事件桥接组件（接收 iframe postMessage → 传给 Python）
_bridge_path = Path(__file__).resolve().parent / "web" / "viewer_bridge"
_click_bridge = components.declare_component("viewer_click_bridge", path=str(_bridge_path))
_viewer_embed_path = Path(__file__).resolve().parent / "web" / "viewer_embed"
_viewer_embed = components.declare_component("viewer_embed", path=str(_viewer_embed_path))
_vr_embed_path = Path(__file__).resolve().parent / "web" / "vr_embed"
_vr_embed = components.declare_component("vr_embed", path=str(_vr_embed_path))

from core import engine
import core.i18n as i18n
from core.config import C, OUTPUT
from core.drawing import (generate_sample_image, annotate_image,
                          generate_correction_image, generate_building_section,
                          generate_building_3d, render_room_plan, annotate_room_plan,
                          _fix_map, build_image_overlay_plan)
from core.report import generate_report
from core.i18n import _room_type_label, _floor_label
from core.engine import DEMO_DATA, run_full_review
from bim.parser import parse_ifc, build_review_data
from agents.enricher import enrich_review_data
from agents.arbitrator import _retrieve_evidence
import llm.client as llm
from web.serve import get_server
from web import portal_client
from risk import csv_io as risk_csv

_DEL = {ord(c): '_' for c in '\\/:*?"<>|'}


_ENGINE_LOCK = threading.RLock()  # rulesets/language are process globals


def _safe_filename(name):
    """Windows-safe file stem (floor names may contain '?' and friends)."""
    return str(name).translate(_DEL).strip() or 'floor'


def _xlsx_safe(v):
    """Neutralise spreadsheet formulas from model/user-derived text."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v

# 预启动 3D viewer 的静态文件服务（app 启动时就起好，避免懒加载导致 404）
VIEWER_SERVER = get_server(port=8765)
VIEWER_BASE = VIEWER_SERVER.base_url + "/viewer"

# ============================================================
# PAGE CONFIG — must be first Streamlit call
# ============================================================
st.set_page_config(
    page_title="ArchCheck — Building Plan Review",
    page_icon="🏗️",
    layout="wide",
    initial_sidebar_state="auto",
)

# GLOBAL CSS
# ============================================================
st.markdown(f"""<style>
.stApp {{
    background-color: {C["bg"]};
    background-image:
        linear-gradient({C["border"]} 1px, transparent 1px),
        linear-gradient(90deg, {C["border"]} 1px, transparent 1px);
    background-size: 32px 32px;
}}
.aicher-band {{
    display:flex; height:6px; border-radius:3px; margin-bottom:20px; overflow:hidden;
}}
.aicher-band div {{ height:100%; }}
.aicher-band .band-civil {{ flex:2; background:{C["blue"]}; }}
.aicher-band .band-eee   {{ flex:1; background:{C["orange"]}; }}
.aicher-band .band-bld   {{ flex:1; background:{C["purple"]}; }}
.aicher-band .band-risk  {{ flex:1; background:{C["red"]}; }}
.aicher-band .band-pass  {{ flex:.6; background:{C["green"]}; }}
.aicher-stat {{
    text-align:center; padding:20px 12px; background:#FFFFFF;
    border:1px solid {C["border"]}; border-radius:4px;
}}
.aicher-stat .value {{
    font-size:42px; font-weight:800; color:{C["text"]}; line-height:1.1;
}}
.aicher-stat .label {{
    font-size:12px; color:{C["silver"]}; letter-spacing:0.08em;
    text-transform:uppercase; margin-top:4px;
}}
.aicher-stat.blue   .value {{ color:{C["blue"]}; }}
.aicher-stat.orange .value {{ color:{C["orange"]}; }}
.aicher-stat.purple .value {{ color:{C["purple"]}; }}
.aicher-stat.red    .value {{ color:{C["red"]}; }}
.aicher-stat.green  .value {{ color:{C["green"]}; }}
.aicher-label {{
    font-size:13px; letter-spacing:0.28em; color:{C["silver"]};
    font-weight:600; text-transform:uppercase;
}}
.aicher-divider {{
    border:none; border-top:2px solid {C["text"]};
    margin:28px 0; opacity:0.08;
}}
.aicher-img-frame {{
    border:1px solid {C["border"]}; border-radius:4px;
    padding:8px; background:#FFFFFF;
}}
.aicher-card {{
    background:#FFFFFF; border:1px solid {C["border"]}; border-radius:8px;
    padding:20px; transition: border-color 0.15s;
}}
.aicher-card:hover {{ border-color:{C["silver"]}66; }}
.aicher-feature-icon {{
    width:40px; height:40px; border-radius:4px; display:flex;
    align-items:center; justify-content:center; font-size:24px;
    margin-bottom:12px;
}}
[data-testid="stSidebar"] {{
    background:#FFFFFF; border-right:1px solid {C["border"]};
}}
.stButton > button {{
    border-radius:6px; font-weight:600; letter-spacing:0.02em;
    border:1px solid {C["border"]}; transition: all 0.15s;
}}
.stButton > button[kind="primary"] {{
    background:{C["text"]}; color:#FFFFFF; border-color:{C["text"]};
}}
.stButton > button[kind="primary"]:hover {{
    background:{C["blue"]}; border-color:{C["blue"]};
}}
[data-testid="stFileUploader"] {{
    border:2px dashed {C["border"]}; border-radius:4px;
    background:#FFFFFF;
}}
[data-testid="stExpander"] {{
    border:1px solid {C["border"]}; border-radius:4px; background:#FFFFFF;
}}
.stProgress > div > div > div {{
    background:{C["blue"]} !important;
}}
div[data-testid="stStatus"] {{
    border:1px solid {C["border"]}; border-radius:4px;
}}
.issue-card {{
    background:#FFFFFF; border:1px solid {C["border"]};
    border-radius:8px; padding:14px 18px; margin-bottom:8px;
}}
.issue-card.civil    {{ border-left:4px solid {C["blue"]}; }}
.issue-card.eee      {{ border-left:4px solid {C["orange"]}; }}
.issue-card.building {{ border-left:4px solid {C["purple"]}; background:#F8F5FC; }}
.issue-card.conflict {{ border-left:4px solid {C["red"]}; background:#FEF2F2; }}
.card-title {{ font-weight:700; font-size:16px; }}
.card-desc {{ font-size:15px; color:#6B7480; margin-top:4px; }}
.card-meta {{ font-size:14px; color:#9BA3AB; margin-top:4px; font-family:monospace; }}
.tag {{ display:inline-block; margin-left:8px; padding:1px 8px; border-radius:2px; font-size:12px; font-weight:600; }}
.tag-disc-civil {{ background:{C["blue"]}18; color:{C["blue"]}; }}
.tag-disc-eee {{ background:{C["orange"]}18; color:{C["orange"]}; }}
.tag-disc-building {{ background:{C["purple"]}18; color:{C["purple"]}; }}
.tag-disc-structural {{ background:{C["green"]}18; color:{C["green"]}; }}
.tag-disc-mep {{ background:{C["blue"]}22; color:#1f6f8b; }}
.tag-disc-accessibility {{ background:#B0804018; color:#8a6d00; }}
.tag-disc-conflict {{ background:{C["red"]}18; color:{C["red"]}; }}
.tag-sev-high {{ background:{C["red"]}18; color:{C["red"]}; }}
.tag-sev-medium {{ background:{C["orange"]}18; color:{C["orange"]}; }}
.tag-sev-low {{ background:{C["silver"]}18; color:{C["silver"]}; }}
.tag-sev-missing {{ background:{C["silver"]}18; color:{C["silver"]}; }}
.tag-sev-predictive {{ background:{C["purple"]}18; color:{C["purple"]}; }}
.sev-badge {{
    display:inline-block; margin-left:8px; padding:1px 8px; border-radius:2px;
    font-size:12px; font-weight:600;
}}
.floor-tag {{
    display:inline-block; padding:2px 8px; border-radius:2px; font-size:11px;
    font-weight:600; background:{C["text"]}0a; color:{C["muted"]};
    letter-spacing:0.06em; margin-left:8px;
}}
.metric-bar {{
    height:6px; border-radius:3px; background:{C["border"]}; overflow:hidden;
}}
.metric-bar .fill {{ height:100%; border-radius:3px; }}
div[data-testid="stTabs"] button {{
    font-weight:600;
}}
.agent-card {{
    background:#FFFFFF; border:1px solid {C["border"]}; border-radius:8px;
    padding:24px; transition: box-shadow 0.15s;
}}
.flow-node {{
    padding:12px 18px; border-radius:4px; text-align:center;
    font-weight:600; font-size:15px; white-space:nowrap;
}}
.flow-arrow {{
    color:{C["silver"]}; font-size:21px; display:flex; align-items:center;
}}
.tech-card {{
    background:#FFFFFF; border:1px solid {C["border"]}; border-radius:8px;
    padding:20px; text-align:center;
}}
.roadmap-card {{
    background:#FFFFFF; border:1px solid {C["border"]}; border-radius:8px;
    padding:16px;
}}
.std-pill {{
    display:inline-flex; align-items:center; gap:6px; padding:6px 14px;
    border-radius:4px; font-weight:700; font-size:14px; cursor:pointer;
    border:2px solid transparent; transition: all 0.15s;
}}
.std-pill.active {{
    border-color:{C["text"]}; background:{C["text"]}; color:#FFFFFF;
}}
.std-pill.inactive {{
    border-color:{C["border"]}; background:#FFFFFF; color:{C["text"]};
}}
/* Global typography scale (2026-11-24): everything one notch larger */
html, body {{ font-size:16px; }}
[data-testid="stMarkdownContainer"] p {{ font-size:14.5px; line-height:1.7; }}
[data-testid="stMarkdownContainer"] li {{ font-size:14.5px; }}
[data-testid="stCaptionContainer"] p, .stCaption {{ font-size:12.5px; }}
[data-testid="stSidebar"] p {{ font-size:14.5px; }}
[data-testid="stSidebar"] label {{ font-size:15px !important; }}
[data-testid="stSidebar"] [role="radiogroup"] label p {{ font-size:15.5px !important; font-weight:600; }}
[data-testid="stMetricValue"] {{ font-size:28px; }}
button[kind="primary"] p {{ font-size:16px !important; }}
button[kind="secondary"] p {{ font-size:15px !important; }}
/* Narrower sidebar (2026-11-24) — expanded state only, so collapse still reclaims space */
[data-testid="stSidebar"][aria-expanded="true"] {{ min-width: 240px !important; max-width: 240px !important; width: 240px !important; }}
[data-testid="stSidebar"][aria-expanded="true"] > div:first-child {{ width: 240px !important; }}
[data-testid="stSidebar"] [data-testid="stVerticalBlock"] {{ gap: 0.55rem; }}
[data-testid="stSidebar"] .block-container {{ padding-left: 1rem; padding-right: 1rem; }}
/* KB reader toolbar (章节导航 / 文档内检索) — tinted, clearly separated from bg */
[class*="st-key-kb_nav_"] {{
    background: #F2F7FC !important;
    border: 1px solid {C["blue"]}40 !important;
    border-radius: 8px !important;
    padding: 12px 14px !important;
}}
</style>""", unsafe_allow_html=True)

# INIT SESSION STATE
# ============================================================
defaults = {
    "page": "home",
    "uploaded_image": None,
    "civil_results": [],
    "eee_results": [],
    "building_results": [],
    "structural_results": [],
    "mep_results": [],
    "predictive_results": [],
    "predictive_ranking": [],
    "predictive_monitor": {},
    "discipline_checked": {},
    "conflicts": [],
    "all_issues": [],
    "building_data": None,
    "review_loading": False,
    "standard": "cn",
    "active_floor": 0,
}
for key, val in defaults.items():
    if key not in st.session_state:
        st.session_state[key] = val


def goto(page):
    """Programmatic navigation. `pending_page` is consumed at the top of the
    next run — before the sidebar nav radio is instantiated — so the radio's
    stored value is set in time and it won't bounce the page back."""
    st.session_state.page = page
    st.session_state.pending_page = page


PORTAL_URL = os.environ.get("ARCHCHECK_PORTAL_URL", "").rstrip("/")


@st.cache_data(ttl=30, show_spinner=False)
def portal_health(base_url):
    """Server-side probe: iframe load failures are invisible cross-origin."""
    if not base_url:
        return False
    try:
        with urllib.request.urlopen(base_url + "/api/health", timeout=2) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


_AGENT_TOOL_ZH = {
    "load_ifc_model": "加载 IFC 模型", "search_spec": "规范条文检索",
    "run_rule_check": "确定性规则审查", "self_review": "结构化自省",
    "highlight_component": "三维构件高亮", "analyse_domains": "多专业域分析",
    "consult_reviewer": "复核 Agent 咨询",
}
_AGENT_ZH = {
    "fire_analyst": "消防分析 Agent", "eee_analyst": "电气分析 Agent",
    "mep_analyst": "水暖通分析 Agent", "structural_analyst": "结构分析 Agent",
    "reviewer_agent": "复核 Agent",
}


def _trace_line(ev):
    """One monospace trace row for the live review status widget."""
    is_agent = bool(ev.get("agent"))
    label = (_AGENT_ZH.get(ev.get("agent")) if is_agent
             else _AGENT_TOOL_ZH.get(ev.get("tool"), ev.get("tool", "")))
    color = C["purple"] if is_agent else C["blue"]
    status = ev.get("status", "")
    lat = ev.get("latency_ms")
    lat_s = f" · {lat} ms" if isinstance(lat, int) else ""
    forced = " · 强制" if ev.get("forced") else ""
    digest = ev.get("result_digest", "") or ""
    return (f'<span style="font-family:monospace;font-size:14px;color:{color};">'
            f'{"🤖" if is_agent else "🔧"} {label} · {status}{lat_s}{forced} — {digest}</span>')


def _sec_head(label, color):
    """Section heading: thin colour bar + plain label (no legacy numbering)."""
    return (f'<div style="display:flex;align-items:center;gap:10px;margin:24px 0 12px;">'
            f'<span style="width:3px;height:20px;background:{color};border-radius:2px;"></span>'
            f'<span style="font-size:22px;font-weight:700;color:{C["text"]};">{label}</span></div>')


def _assign_results(aligned):
    st.session_state.civil_results = aligned["civil_results"]
    st.session_state.eee_results = aligned["eee_results"]
    st.session_state.building_results = aligned["building_results"]
    st.session_state.structural_results = aligned["structural_results"]
    st.session_state.mep_results = aligned["mep_results"]
    st.session_state.accessibility_results = aligned.get("accessibility_results", [])
    st.session_state.predictive_results = aligned.get("predictive_results", [])
    st.session_state.predictive_ranking = aligned.get("predictive_ranking", [])
    st.session_state.predictive_monitor = aligned.get("predictive_monitor", {})
    st.session_state.coverage_findings = aligned.get("coverage_findings", [])
    st.session_state.discipline_checked = aligned.get("discipline_checked", {})
    st.session_state.discipline_notes = aligned.get("discipline_notes", {})
    st.session_state.clash_candidates = aligned.get("clash_candidates", [])
    st.session_state.conflicts = aligned["conflicts"]
    st.session_state.all_issues = aligned["all_issues"]
    st.session_state.ai_report = None
    st.session_state.ai_coord = None
    st.session_state.ai_error = None


def _conduct_remote_review(bdata):
    """Drive the multi-agent runtime; map its verdict onto platform results.

    Returns True (and reruns to the results page) on success, False to let the
    caller fall back to the purely local deterministic review.
    """
    ifc_source = st.session_state.get("uploaded_ifc_path")
    healthy = portal_health(PORTAL_URL)
    if not portal_client.remote_eligible(ifc_source, healthy):
        return False

    trace_rows = []
    with st.status(T["agent_running"], expanded=True) as status:
        def _on_event(ev):
            if ev.get("event") == "trace":
                trace_rows.append(ev)
                st.markdown(_trace_line(ev), unsafe_allow_html=True)
            elif ev.get("event") == "stage":
                st.markdown(
                    f'<span style="font-family:monospace;font-size:14px;color:{C["muted"]};">'
                    f'▸ {ev.get("stage")}</span>', unsafe_allow_html=True)

        _rt_sid = (st.session_state.get("runtime_session_id")
                   or ("plat-" + uuid.uuid4().hex[:16]))
        st.session_state.runtime_session_id = _rt_sid
        try:
            runtime = portal_client.stream_agent_review(
                ifc_source, standard=st.session_state.standard,
                language=LANG, on_event=_on_event, session_id=_rt_sid)
        except Exception as exc:
            status.update(label=T["agent_runtime_failed"].format(err=str(exc)[:80]),
                          state="complete")
            st.session_state.review_backend = "local_fallback"
            time.sleep(1.2)
            return False

        st.markdown(
            f'<span style="font-family:monospace;font-size:14px;color:{C["green"]};">'
            f'CORE | {T["agent_geometry_local"]}</span>', unsafe_allow_html=True)
        with _ENGINE_LOCK:
            engine.set_standard(st.session_state.standard)
            local = run_full_review(bdata, record_judgments=True)
        aligned = portal_client.align_results(local, runtime)
        if aligned is None:
            aligned = local

    degraded = bool(runtime.get("degraded"))
    st.session_state.judgments = local.get("judgments") or []
    _assign_results(aligned)
    st.session_state.review_backend = "agentarts"
    st.session_state.agent_reply = runtime.get("reply") or ""
    st.session_state.agent_trace = runtime.get("trace") or trace_rows
    st.session_state.agent_review = runtime.get("review") or {}
    st.session_state.agent_degraded = degraded
    st.session_state.agent_stopped = runtime.get("stopped_reason") or ""
    st.session_state.review_loading = False
    goto("results")
    st.rerun()
    return True


def _point_in_poly(px, py, hull):
    """射线法：点 (px,py) 是否在 hull（[(x,y),...]，模型坐标）内。"""
    inside = False
    n = len(hull)
    j = n - 1
    for i in range(n):
        xi, yi = hull[i][0], hull[i][1]
        xj, yj = hull[j][0], hull[j][1]
        if ((yi > py) != (yj > py)) and \
           (px < (xj - xi) * (py - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _room_element_gids(data_version, bdata):
    """{房间名: {"gids": [...], "cam": (vx, vy, vz, radius)}}

    构件中心点落在房间轮廓内即归属该房间。
    用于「定位到 3D」：web-ifc 无法构建部分 Archicad 导出的 IfcSpace 几何，
    因此改为高亮房间内的真实构件（墙/门/窗），并由 Python 侧算好相机目标
    —— viewer 的 scene 是 Y-up，IFC 是 Z-up，换算：vx=x, vy=z, vz=-y。
    """
    out = {}
    for fl in bdata.get("floors", []):
        rooms = [r for r in fl.get("rooms", []) if r.get("hull")]
        if not rooms:
            continue
        # 墙/门天生坐在房间 hull 之间的缝隙里 → 把 hull 从质心向外放大，
        # 使边界构件也能归入相邻房间。
        scaled = []
        for r in rooms:
            h = r["hull"]
            cx = sum(p[0] for p in h) / len(h)
            cy = sum(p[1] for p in h) / len(h)
            f = 1.25
            scaled.append((str(r.get("name", "")),
                           [(cx + (p[0] - cx) * f, cy + (p[1] - cy) * f) for p in h]))
        for el in fl.get("plan_elements", []):
            bbox = el.get("bbox")
            gid = el.get("id") or el.get("global_id")
            if not bbox or not gid:
                continue
            # bbox = (x0,y0,x1,y1,z0,z1)
            cx = (bbox[0] + bbox[2]) / 2.0
            cy = (bbox[1] + bbox[3]) / 2.0
            for nm, hull in scaled:
                if _point_in_poly(cx, cy, hull):
                    rec = out.setdefault(nm, {"gids": [], "bb": [], "kinds": {}})
                    if gid not in rec["gids"]:
                        rec["gids"].append(gid)
                        rec["bb"].append(bbox)
                        rec["kinds"][gid] = el.get("kind", "")

    # 算相机目标 + 标记框（模型坐标 → viewer 坐标：vx=x, vy=z, vz=-y）
    # 注意 bbox 顺序是 (x0, y0, x1, y1, z0, z1)
    result = {}
    for nm, rec in out.items():
        bb = rec["bb"]
        if bb:
            xs = [b[0] for b in bb] + [b[2] for b in bb]
            ys = [b[1] for b in bb] + [b[3] for b in bb]
            zs = [b[4] for b in bb] + [b[5] for b in bb]
            # 模型坐标 bbox
            mx0, mx1 = min(xs), max(xs)
            my0, my1 = min(ys), max(ys)
            mz0, mz1 = min(zs), max(zs)
            # viewer 坐标（Y-up）
            vx0, vx1 = mx0, mx1
            vy0, vy1 = mz0, mz1
            vz0, vz1 = -my1, -my0
            span = max(vx1 - vx0, vy1 - vy0, vz1 - vz0)
            radius = span * 1.2 + 4.0
            cam = ((vx0 + vx1) / 2, (vy0 + vy1) / 2, (vz0 + vz1) / 2, radius)
            box = (vx0, vy0, vz0, vx1, vy1, vz1)
        else:
            cam = None
            box = None
        # 每个构件单独转 viewer 坐标，便于按类型收敛后重算 cam/box
        vboxes = {}
        for gid, b in zip(rec["gids"], rec["bb"]):
            vboxes[gid] = (b[0], b[4], -b[3], b[2], b[5], -b[1])
        result[nm] = {"gids": rec["gids"], "cam": cam, "box": box,
                      "kinds": rec["kinds"], "vboxes": vboxes}
    return result


def _build_gid_bbox_map(bdata):
    """全局 gid → viewer 坐标 bbox 映射。
    viewer 是 Y-up，IFC 是 Z-up：vx=x, vy=z, vz=-y。
    用于 3D viewer 批量绘制违规构件标记。
    """
    m = {}
    for fl in bdata.get("floors", []):
        for el in fl.get("plan_elements", []):
            gid = el.get("global_id") or el.get("id")
            bbox = el.get("bbox")
            if not gid or not bbox or len(bbox) < 6:
                continue
            # bbox 顺序 (x0, y0, x1, y1, z0, z1) → viewer 的 (vx0, vy0, vz0, vx1, vy1, vz1)
            x0, y0, x1, y1, z0, z1 = bbox[:6]
            m[gid] = (x0, z0, -y1, x1, z1, -y0)
    return m


def _build_gid_room_map(bdata):
    """gid → 房间名 的反向映射。"""
    room_gids = _room_element_gids(0, bdata)
    m = {}
    for room_name, rec in room_gids.items():
        for gid in rec.get("gids", []):
            m[gid] = room_name
    return m


def _collect_violation_markers(bdata, all_issues):
    """收集 3D viewer 用的违规构件标记列表。

    每条：{gid, severity, rule_id, title}；若 Python 侧有 bbox 则附带 bbox
    （viewer 有 bbox 时直接画，没有就按构件网格自己算——大模型没有 plan_elements
     也能着色）。
    """
    room_gids = _room_element_gids(0, bdata)
    gid_bbox = _build_gid_bbox_map(bdata)
    seen = set()
    markers = []

    def _add(gid, iss):
        if not gid or gid in seen:
            return
        seen.add(gid)
        _sev = iss.get("severity", "Medium")
        # the built viewer bundle only maps High/Medium/Low; render predictive
        # findings in the same orange as Medium (the app UI keeps its own label).
        _sev = {"Predictive": "Medium"}.get(_sev, _sev)
        m = {
            "gid": gid,
            "severity": _sev,
            "rule_id": iss.get("rule_id", ""),
            "title": iss.get("title", ""),
        }
        if gid in gid_bbox:
            m["bbox"] = list(gid_bbox[gid])
        markers.append(m)

    for iss in all_issues:
        eids = iss.get("element_global_ids") or []
        if eids:
            for gid in eids:
                _add(gid, iss)
            continue
        loc = (iss.get("location", "") or "").strip()
        rec = room_gids.get(loc)
        if not rec:
            continue
        rule = engine.find_rule(iss.get("rule_id", ""))
        want_kind = _RULE_FIELD_KIND.get((rule or {}).get("field", ""))
        for gid in rec.get("gids", []):
            if want_kind and rec.get("kinds", {}).get(gid) != want_kind:
                continue
            _add(gid, iss)
    return markers


# 房间级规则字段 → 对应物理构件类型：用于把定位从"整个房间"收敛到"该类型的构件"
# （如门宽不足 → 只高亮房间里的门，而不是整个房间的所有构件）。
_RULE_FIELD_KIND = {
    "door_width_m": "door",
    "window_width_m": "window",
    "window_height_m": "window",
    "wall_thickness_m": "wall",
    "railing_height_m": "railing",
}


def _collect_element_info(bdata, all_issues):
    """gid → {name, kind, floor, material, material_ai, issues:[...]}

    供 3D viewer 点击构件时展示完整信息（尺寸由前端从几何算，这里给材料/楼层/触发规则）。
    房间级规则按"字段→构件类型"收敛后挂到房间内对应构件上。
    """
    info = {}
    enrich_el = (bdata.get("_enrichment") or {}).get("elements", {}) or {}
    room_gids = _room_element_gids(0, bdata)

    for fl in bdata.get("floors", []):
        fname = _floor_label(fl.get("floor_name", ""))
        for pe in fl.get("plan_elements", []):
            gid = pe.get("id")
            if not gid:
                continue
            rec = info.setdefault(gid, {})
            rec["name"] = pe.get("name", "")
            rec["kind"] = pe.get("kind", "")
            rec["floor"] = fname
            bb = pe.get("bbox")
            if bb and len(bb) >= 6:
                # bbox = (x0,y0,x1,y1,z0,z1)
                rec["dims"] = [round(abs(bb[2] - bb[0]), 2),
                               round(abs(bb[3] - bb[1]), 2),
                               round(abs(bb[5] - bb[4]), 2)]
        for se in fl.get("structural_elements", []):
            gid = se.get("id")
            if not gid:
                continue
            rec = info.setdefault(gid, {})
            rec.setdefault("name", se.get("name", ""))
            rec.setdefault("kind", se.get("element_type", ""))
            rec.setdefault("floor", fname)
            mc = se.get("material_class")
            if mc and mc != "unknown":
                rec["material"] = mc
                tr = enrich_el.get(gid) or {}
                rec["material_ai"] = (tr.get("source") == "ai")

    def _add_issue(gid, iss):
        rec = info.setdefault(gid, {})
        rec.setdefault("issues", []).append({
            "rule_id": iss.get("rule_id", ""), "title": iss.get("title", ""),
            "severity": iss.get("severity", ""), "code_ref": iss.get("code_ref", ""),
        })

    for iss in all_issues:
        eids = iss.get("element_global_ids") or []
        if eids:
            for gid in eids:
                _add_issue(gid, iss)
            continue
        # 房间级规则：收敛到房间内对应类型的构件
        loc = (iss.get("location", "") or "").strip()
        rec = room_gids.get(loc)
        if not rec:
            continue
        rule = engine.find_rule(iss.get("rule_id", ""))
        want_kind = _RULE_FIELD_KIND.get((rule or {}).get("field", ""))
        for gid in rec.get("gids", []):
            if want_kind and rec.get("kinds", {}).get(gid) != want_kind:
                continue
            _add_issue(gid, iss)
    return info


def _viewer_cam_box(vboxes):
    """从一组 viewer 坐标 bbox 算相机目标与标记框。

    返回 (cam=(cx,cy,cz,radius), box=(x0,y0,z0,x1,y1,z1)) 或 (None, None)。
    """
    vboxes = [b for b in (vboxes or []) if b and len(b) >= 6]
    if not vboxes:
        return None, None
    xs = [b[0] for b in vboxes] + [b[3] for b in vboxes]
    ys = [b[1] for b in vboxes] + [b[4] for b in vboxes]
    zs = [b[2] for b in vboxes] + [b[5] for b in vboxes]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    z0, z1 = min(zs), max(zs)
    span = max(x1 - x0, y1 - y0, z1 - z0)
    radius = span * 1.2 + 4.0
    cam = ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2, radius)
    box = (x0, y0, z0, x1, y1, z1)
    return cam, box


def _room_hull_meta(bdata):
    """房间名 → {gid, cam, box}（viewer 坐标），由房间 hull 轮廓 + 该层 z 范围算出。

    用于房间内没有可高亮构件时的兜底定位（画房间框 + 相机聚焦到房间）。
    """
    out = {}
    for fl in bdata.get("floors", []):
        zs = []
        for pe in fl.get("plan_elements", []):
            b = pe.get("bbox")
            if b and len(b) >= 6:
                zs += [b[4], b[5]]  # bbox = (x0,y0,x1,y1,z0,z1)
        z0, z1 = (min(zs), max(zs)) if zs else (0.0, 3.0)
        for r in fl.get("rooms", []):
            hull = r.get("hull")
            if not hull:
                continue
            xs = [p[0] for p in hull]
            ys = [p[1] for p in hull]
            mx0, mx1 = min(xs), max(xs)
            my0, my1 = min(ys), max(ys)
            # 模型坐标 → viewer 坐标（Y-up）：vx=x, vy=z, vz=-y
            vbox = (mx0, z0, -my1, mx1, z1, -my0)
            cam, box = _viewer_cam_box([vbox])
            out[str(r.get("name", ""))] = {
                "gid": r.get("id") or r.get("global_id") or "",
                "cam": cam, "box": box,
            }
    return out


def _collect_room_manifest(bdata):
    """导出给 3D viewer 导航用的房间清单（viewer 坐标）。

    {floors: [{floor, elevation, rooms: [{gid, name, type, area, vbox}]}]}
    有 hull/plan_elements 的小模型附 viewer 坐标 vbox；大模型或 Archicad 无
    几何的空间只给名字，viewer 侧靠 IFC 空间树兜底取包围盒。
    """
    floors_out = []
    for fl in bdata.get("floors", []):
        fname = fl.get("floor_name", "")
        zs = []
        for pe in fl.get("plan_elements", []):
            b = pe.get("bbox")
            if b and len(b) >= 6:
                zs += [b[4], b[5]]  # bbox = (x0,y0,x1,y1,z0,z1)
        z0, z1 = (min(zs), max(zs)) if zs else (0.0, 3.0)
        rooms_out = []
        for r in fl.get("rooms", []):
            gid = r.get("id") or r.get("global_id") or ""
            rec = {
                "gid": gid,
                "name": str(r.get("name", "")),
                "type": r.get("type", ""),
                "area": r.get("room_area_sqm"),
            }
            hull = r.get("hull")
            if hull:
                xs = [p[0] for p in hull]
                ys = [p[1] for p in hull]
                mx0, mx1 = min(xs), max(xs)
                my0, my1 = min(ys), max(ys)
                # 模型坐标 → viewer 坐标（Y-up）：vx=x, vy=z, vz=-y
                rec["vbox"] = [round(mx0, 3), round(z0, 3), round(-my1, 3),
                               round(mx1, 3), round(z1, 3), round(-my0, 3)]
            rooms_out.append(rec)
        floors_out.append({"floor": fname, "elevation": fl.get("elevation"),
                           "rooms": rooms_out})
    return {"floors": floors_out}


def _goto_target_for_issue(iss, room_gids, gid_bbox, room_hull=None):
    """为一条审查问题计算 3D 定位目标。

    返回 (hash_str, cmd_dict)；两者都为空时返回 (None, None)。
    hash 用于 iframe 初始加载，cmd 用于 postMessage 实时推送。
    """
    import urllib.parse as _up
    room_hull = room_hull or {}
    room_name = (iss.get("location", "") or "").strip()
    floor_name = (iss.get("floor_name", "") or "").strip()
    is_building = (iss.get("type") == "building")
    ts = int(time.time() * 1000)

    def _mk_highlight(gids, cam, box):
        gids = list(gids or [])[:80]
        cmd = {"type": "highlight", "globalIds": gids, "_reqId": ts}
        h = f"cmd=highlight&ids={_up.quote(';'.join(gids))}" if gids else "cmd=highlight&ids="
        if cam:
            cmd["cam"] = f"{cam[0]:.2f},{cam[1]:.2f},{cam[2]:.2f},{cam[3]:.2f}"
            h += f"&cam={cmd['cam']}"
        if box:
            cmd["box"] = (f"{box[0]:.2f},{box[1]:.2f},{box[2]:.2f},"
                          f"{box[3]:.2f},{box[4]:.2f},{box[5]:.2f}")
            h += f"&box={cmd['box']}"
        return h + f"&ts={ts}", cmd

    # 全楼级问题：无具体位置 → 显示全楼 + 相机拉到全局
    if is_building:
        return "", {"type": "fitAll", "_reqId": ts}

    # ① 构件级精确：规则引擎给出的物理构件 GlobalId
    # （不要求 Python 侧有 bbox —— viewer 会按实际选中网格自己算相机）
    eids = [g for g in (iss.get("element_global_ids") or []) if g]
    if eids:
        bb = [gid_bbox[g] for g in eids if g in gid_bbox]
        cam, box = _viewer_cam_box(bb) if bb else (None, None)
        return _mk_highlight(eids, cam, box)

    # ② 房间级：优先房间内构件（按规则字段收敛到对应类型）
    rec = room_gids.get(room_name, {}) if room_name else {}
    gids = list(rec.get("gids", []))
    cam = rec.get("cam")
    box = rec.get("box")
    rule = engine.find_rule(iss.get("rule_id", ""))
    want_kind = _RULE_FIELD_KIND.get((rule or {}).get("field", ""))
    if want_kind and gids:
        kinds = rec.get("kinds", {})
        vbm = rec.get("vboxes", {})
        sub = [g for g in gids if kinds.get(g) == want_kind]
        if sub:
            gids = sub
            cam, box = _viewer_cam_box([vbm[g] for g in sub if g in vbm])
    if gids:
        return _mk_highlight(gids, cam, box)

    # ③ 房间内无构件 → 用房间自身 GlobalId + hull 轮廓框兜底
    hull_rec = room_hull.get(room_name) if room_name else None
    if hull_rec:
        return _mk_highlight([hull_rec.get("gid", "")], hull_rec.get("cam"), hull_rec.get("box"))

    # ④ 楼层级
    if floor_name and floor_name != "?":
        cmd = {"type": "gotoFloor", "floorName": floor_name, "_reqId": ts}
        h = f"cmd=gotoFloor&floor={_up.quote(floor_name)}&ts={ts}"
        return h, cmd

    # ⑤ 实在没有位置 → 全楼
    return "", {"type": "fitAll", "_reqId": ts}


def _clash_target_cmd(c):
    """冲突条目 → 双构件高亮指令（MEP 红 / 结构蓝），无 GID 时返回 None。"""
    mep_gid = c.get("mep_gid", "")
    vs_gid = c.get("vs_gid", "")
    if not mep_gid or not vs_gid:
        return None
    ts = int(time.time() * 1000)
    cmd = {"type": "highlight", "globalIds": [mep_gid, vs_gid],
           "colors": ["mep", "struct"], "_reqId": ts}
    ov = c.get("overlap")
    if ov and len(ov) >= 6:
        # overlap 是模型坐标 (x0,y0,x1,y1,z0,z1)
        x0, y0, x1, y1, z0, z1 = ov[:6]
        cam, box = _viewer_cam_box([(x0, z0, -y1, x1, z1, -y0)])
        if cam:
            cmd["cam"] = f"{cam[0]:.2f},{cam[1]:.2f},{cam[2]:.2f},{cam[3]:.2f}"
        if box:
            cmd["box"] = (f"{box[0]:.2f},{box[1]:.2f},{box[2]:.2f},"
                          f"{box[3]:.2f},{box[4]:.2f},{box[5]:.2f}")
    return cmd


_NL_SYS = (
    "你是建筑合规审查平台的查询解析器。把用户的自然语言问题解析成 JSON 过滤条件。\n"
    "可用字段（无则填 null）：\n"
    '- discipline: "civil"|"eee"|"structural"|"mep"|"building"|"accessibility"\n'
    '- keyword: 匹配规则标题/描述的关键词（如 "门宽"、"疏散"、"面积"、"墙厚"、"管道"）\n'
    '- severity: "High"|"Medium"|"Low"|"Missing"|"Predictive"\n'
    '- floor: 楼层名关键词\n'
    "只输出 JSON，不要任何解释。无法理解时输出 {\"error\": \"原因\"}。\n"
    "示例：\n"
    '问题：找出所有宽度不足的疏散门 → {"discipline": null, "keyword": "门宽", "severity": null, "floor": null}\n'
    '问题：二层有哪些结构问题 → {"discipline": "structural", "keyword": null, "severity": null, "floor": "二层"}'
)


def _nl_parse_query(q):
    """自然语言 → 结构化过滤条件。返回 (spec, err)。"""
    if not llm.available():
        return None, "AI 未配置，无法解析自然语言"
    txt = llm.chat(_NL_SYS, f"问题：{q}")
    if not txt:
        return None, "AI 无响应"
    import re as _re
    m = _re.search(r"\{.*\}", txt, _re.S)
    if not m:
        return None, "无法解析为查询条件"
    try:
        spec = json.loads(m.group(0))
    except Exception:
        return None, "无法解析为查询条件"
    if isinstance(spec, dict) and spec.get("error"):
        return None, str(spec["error"])
    return (spec if isinstance(spec, dict) else None), None


def _nl_filter_issues(all_issues, spec):
    """按解析出的过滤条件筛选问题。"""
    kw = (spec.get("keyword") or "").strip()
    disc = spec.get("discipline")
    sev = spec.get("severity")
    floor = (spec.get("floor") or "").strip()
    out = []
    for iss in all_issues:
        if disc and iss.get("type") != disc:
            continue
        if sev and iss.get("severity") != sev:
            continue
        if floor and floor not in str(iss.get("floor_name", "")):
            continue
        if kw:
            hay = " ".join(str(iss.get(k, "")) for k in
                           ("title", "description", "code_ref", "rule_id"))
            if kw not in hay:
                continue
        out.append(iss)
    return out


def _nl_highlight_cmd(issues, room_gids, gid_bbox):
    """把一批问题对应的构件汇总成一条高亮指令（无构件则返回 None）。"""
    gids, seen = [], set()

    def _push(g):
        if g and g not in seen:
            seen.add(g)
            gids.append(g)

    for iss in issues:
        eids = iss.get("element_global_ids") or []
        if eids:
            for g in eids:
                _push(g)
        else:
            loc = (iss.get("location", "") or "").strip()
            for g in (room_gids.get(loc, {}).get("gids") or []):
                _push(g)
    if not gids:
        return None
    ts = int(time.time() * 1000)
    cmd = {"type": "highlight", "globalIds": gids[:200], "_reqId": ts}
    bb = [gid_bbox[g] for g in gids if g in gid_bbox]
    if bb:
        cam, box = _viewer_cam_box(bb)
        if cam:
            cmd["cam"] = f"{cam[0]:.2f},{cam[1]:.2f},{cam[2]:.2f},{cam[3]:.2f}"
        if box:
            cmd["box"] = (f"{box[0]:.2f},{box[1]:.2f},{box[2]:.2f},"
                          f"{box[3]:.2f},{box[4]:.2f},{box[5]:.2f}")
    return cmd


@st.cache_data(show_spinner=False)
def _parse_uploaded(data_bytes):
    """Parse an uploaded IFC, cached by file content.

    Streamlit reruns the whole script on every widget interaction; without
    caching, a large model (HITOS 61MB) is re-parsed (~35s) on each rerun,
    which starves the post-parse render. Keyed on the file bytes so a new
    upload re-parses but any rerun in between is instant. The file is stored
    under a content hash so two sessions/models never overwrite each other.
    """
    digest = hashlib.md5(data_bytes).hexdigest()[:16]
    tmp = OUTPUT / f"uploaded_{digest}.ifc"
    if not tmp.exists():
        tmp.write_bytes(data_bytes)
    return parse_ifc(tmp), str(tmp)


def _render_params_editor(bdata, rooms_editable=True):
    """Editable building + room parameters for the loaded building data.

    ``rooms_editable=False`` renders only the whole-building block and keeps the
    model-read per-room values — large models (HITOS: 243 rooms) would otherwise
    emit ~1,000 number_inputs, which floods the Streamlit delta so that elements
    rendered *after* this editor (e.g. the 开始审查 button) never show up."""
    bp = bdata.get("building_params", {})
    with st.expander(T["bld_params_t"], expanded=True):
        st.caption(T["bld_params_caption"])
        st.markdown(
            f'<div style="font-size:12px;margin-bottom:8px;">'
            f'<span style="color:{C["green"]};">🟢 {T["src_model"]}</span> &nbsp;·&nbsp; '
            f'<span style="color:{C["orange"]};">🟠 {T["src_default"]}</span></div>',
            unsafe_allow_html=True)
        _dv = st.session_state.get("data_version", 0)
        bp1, bp2 = st.columns(2)
        bw = bp1.number_input(f"🟠 {T['p_ground_exit']}", value=float(bp.get("ground_floor_exit_width_m", 2.4)), step=0.1, key=f"bp_bw_{_dv}")
        fp = bp2.number_input(f"🟠 {T['p_fire_pool']}", value=float(bp.get("fire_pool_volume_m3", 160)), step=10.0, key=f"bp_fp_{_dv}")
        tc = bp1.number_input(f"🟠 {T['p_transformer']}", value=float(bp.get("transformer_capacity_kw", 650)), step=50.0, key=f"bp_tc_{_dv}")
        ep = bp2.number_input(f"🟠 {T['p_emergency']}", value=float(bp.get("emergency_power_duration_min", 60)), step=10.0, key=f"bp_ep_{_dv}")
        fl = bp1.number_input(f"🟢 {T['p_floors']}", value=int(bp.get("total_floors", 3)), min_value=1, max_value=20, step=1, key=f"bp_fl_{_dv}")
        # start from the model-derived params so fields we don't expose here
        # (accessibility counts, sprinkler/alarm flags, ramp slope …) survive
        # an editor save instead of being silently dropped.
        bp_updated = dict(bp)
        bp_updated.update({
            "total_floors": int(fl), "ground_floor_exit_width_m": bw,
            "fire_pool_volume_m3": fp, "transformer_capacity_kw": tc,
            "emergency_power_duration_min": ep,
            "occupancy_type": bp.get("occupancy_type", "office"),
            "fire_elevator_count": bp.get("fire_elevator_count", 1),
        })
    floors = bdata.get("floors", [])
    if not rooms_editable:
        st.info(T["bld_params_compact"])
        if st.button(T["save_btn"], width="stretch"):
            _saved = dict(bdata)
            _saved.update({"project_name": bdata.get("project_name", "Building"),
                           "building_params": bp_updated})
            st.session_state.building_data = _saved
            st.success(T["save_ok"])
        return
    floor_tabs = st.tabs([_floor_label(f.get("floor_name", f.get("floor_id", f"F{i}"))) for i, f in enumerate(floors)])
    updated_floors = []
    for ti, (tab, floor) in enumerate(zip(floor_tabs, floors)):
        with tab:
            updated_rooms = []
            for room in floor.get("rooms", []):
                rid = room["id"]
                _esrc = "🟢" if room.get("eee_src") == "model" else "🟠"
                st.markdown(
                    f'<span style="font-weight:700;font-size:14px;">{room["name"]}</span> '
                    f'<span style="color:{C["silver"]};font-size:12px;">({_room_type_label(room["type"])})</span>',
                    unsafe_allow_html=True,
                )
                a1, a2, a3, a4 = st.columns(4)
                area = a1.number_input(f"🟢 {T['p_area']}", value=float(room.get("room_area_sqm") or 0), key=f"{rid}_a", step=5.0)
                exits = a2.number_input(f"🟢 {T['p_exits']}", value=int(room.get("exit_count") or 1), key=f"{rid}_x", min_value=0, max_value=500)
                corr = a3.number_input(f"🟢 {T['p_corridor']}", value=float(room.get("corridor_length_m") or 0), key=f"{rid}_c", step=1.0)
                light = a4.checkbox(f"{_esrc} {T['p_light']}", value=bool(room.get("has_emergency_light", False)), key=f"{rid}_l")
                b1, b2, b3, b4 = st.columns(4)
                water = b1.number_input(f"{_esrc} {T['p_water']}", value=float(room.get("dist_to_water_m") or 5.0), key=f"{rid}_w", step=0.1)
                circuit = b2.number_input(f"{_esrc} {T['p_load']}", value=float(room.get("circuit_load_a", 10)), key=f"{rid}_ld", step=1.0)
                outlet = b3.number_input(f"{_esrc} {T['p_outlet']}", value=float(room.get("outlet_spacing_m", 5.0)), key=f"{rid}_o", step=0.5)
                door = b4.number_input(f"🟢 {T['p_door']}", value=float(room.get("door_width_m") or 1.0), key=f"{rid}_d", step=0.1)
                # carry the room's other extracted fields (accessible corridor
                # width, sprinkler/exit-sign flags …) through the edit so they
                # aren't dropped on save.
                _nr = dict(room)
                _nr.update({
                    "id": rid, "name": room["name"], "type": room["type"],
                    "room_area_sqm": area, "exit_count": exits, "corridor_length_m": corr,
                    "door_width_m": door, "has_emergency_light": light,
                    "dist_to_water_m": water, "circuit_load_a": circuit, "outlet_spacing_m": outlet,
                    "hull": room.get("hull"),
                    "eee_src": room.get("eee_src", "default"),
                })
                updated_rooms.append(_nr)
                st.markdown(f'<div style="height:8px;"></div>', unsafe_allow_html=True)
            updated_zones = []
            for zone in floor.get("fire_zones", []):
                za = st.number_input(
                    f"{zone['name']} {T['p_fz_area']}",
                    value=float(zone.get("fire_zone_area_sqm", 0)),
                    key=f"{zone['id']}_z",
                    step=50.0,
                )
                updated_zones.append({
                    "id": zone["id"], "name": zone["name"],
                    "fire_zone_area_sqm": za, "rooms": zone["rooms"],
                })
            updated_floors.append({
                "floor_id": floor.get("floor_id", f"F{ti+1}"),
                "floor_name": floor.get("floor_name", f"Floor {ti+1}"),
                "rooms": updated_rooms,
                "fire_zones": updated_zones,
                "structure": floor.get("structure"),
                "structural_elements": floor.get("structural_elements", []),
                "plan_elements": floor.get("plan_elements", []),
                "pipes": floor.get("pipes", []),
                "electrical_equipment": floor.get("electrical_equipment", []),
            })
    if st.button(T["save_btn"], width="stretch"):
        saved = dict(bdata)
        saved.update({
            "project_name": bdata.get("project_name", "Building"),
            "building_params": bp_updated,
            "floors": updated_floors,
        })
        st.session_state.building_data = saved
        st.success(T["save_ok"])
def _render_maint_uploaders(bdata):
    """Optional maintenance/monitoring CSV upload. Parsed records land in
    session_state; the start-review block merges them into bdata."""
    with st.expander(T["maint_csv_title"], expanded=False):
        st.caption(T["maint_csv_hint"])

        # 每个 uploader 的 key 带一个世代号：移除后 +1，令 file_uploader 换用
        # 全新 key（否则被移除的文件仍留在控件里，rerun 时又被重新读入）。
        _gen = st.session_state.setdefault("maint_upcsv_gen", {})
        specs = [
            ("service", T["maint_service_t"], T["maint_service_hint"],
             risk_csv.service_template()),
            ("log", T["maint_log_t"], T["maint_log_hint"],
             risk_csv.log_template()),
            ("monitoring", T["maint_monitor_t"], T["maint_monitor_hint"],
             risk_csv.monitoring_template()),
        ]
        for kind, title, hint, template in specs:
            state_key = f"uploaded_{kind}"
            st.markdown(
                f'<div style="font-weight:700;font-size:14px;margin-top:10px;">{title}</div>',
                unsafe_allow_html=True)
            st.caption(hint)
            tc1, tc2 = st.columns([3, 2])
            with tc2:
                st.download_button(
                    T["maint_download_template"], data=template,
                    file_name=f"{kind}_template.csv", mime="text/csv",
                    key=f"tpl_{kind}", width="stretch")
            with tc1:
                up = st.file_uploader(T["maint_upload"], type=["csv"],
                                      key=f"upcsv_{kind}_{_gen.get(kind, 0)}",
                                      label_visibility="collapsed")
                if up is not None:
                    try:
                        df = risk_csv.read_csv_bytes(up.getvalue())
                        if kind == "service":
                            records, problems = risk_csv.parse_service_csv(df)
                            bad_regime = False
                        elif kind == "log":
                            records, problems = risk_csv.parse_log_csv(df)
                            bad_regime = False
                        else:
                            records, problems, status = risk_csv.parse_monitoring_csv(df)
                            bad_regime = status == "invalid"
                    except Exception as e:
                        st.error(T["maint_parse_failed"].format(detail=str(e)[:120]))
                    else:
                        if not records or bad_regime:
                            detail = "；".join(problems[:3])
                            if bad_regime:
                                detail = T["maint_bad_regime"]
                            st.error(T["maint_parse_failed"].format(detail=detail))
                        else:
                            v = risk_csv.validate_ids(records, bdata)
                            st.session_state[state_key] = records
                            summary = T["maint_parse_summary"].format(
                                n=len(records),
                                matched=len(v["matched"]),
                                unmatched=len(v["unmatched"]),
                                dupes=len(v["dupes"]))
                            st.success(summary)
                            if problems:
                                st.caption(T["maint_parse_problems"].format(
                                    problems="；".join(problems[:3])))
                elif st.session_state.get(state_key):
                    st.caption(T["maint_loaded"].format(
                        n=len(st.session_state[state_key])))
                else:
                    st.caption(T["maint_none"])
            with tc2:
                # 读取置于上传块之后：上传当次运行已写入 session_state，
                # 移除按钮才会立即出现（此前要等下一次 rerun）。
                if st.session_state.get(state_key) and st.button(
                        T["maint_remove"], key=f"rm_{kind}", width="stretch"):
                    st.session_state[state_key] = None
                    _gen[kind] = _gen.get(kind, 0) + 1
                    st.rerun()


# ============================================================
# ENGINE SETUP — load the current standard's rules + language
# ============================================================
engine.set_standard(st.session_state.standard)
T = i18n.T
LANG = i18n.LANG
STD_META = engine.STD_META

# CONSUME PENDING NAVIGATION (before any sidebar widget exists)
# ============================================================
if st.session_state.get("pending_page"):
    _pending = st.session_state.pop("pending_page")
    st.session_state.page = _pending
    st.session_state["nav_radio"] = _pending
# The "agent" tab was folded into the results page (2026-11-24); stale sessions
# stored page="agent" must not render a blank screen.
if st.session_state.get("page") not in ("home", "upload", "results", "architecture", "kb"):
    st.session_state.page = "home"

# ============================================================
# SIDEBAR BRANDING + NAVIGATION + STANDARD SELECTOR
# ============================================================
with st.sidebar:
    st.markdown("## ArchCheck")
    st.markdown(
        f'<div class="aicher-band">'
        f'<div class="band-civil"></div><div class="band-eee"></div><div class="band-bld"></div>'
        f'<div class="band-risk"></div><div class="band-pass"></div></div>',
        unsafe_allow_html=True,
    )
    st.markdown(
        f'<p style="font-size:15px;color:{C["muted"]};line-height:1.55;">'
        f'{T["platform_desc"]}</p>',
        unsafe_allow_html=True,
    )
    st.markdown("---")

    # Standard selector
    st.markdown(
        f'<div class="aicher-label" style="margin-bottom:8px;">{T["std_label"]}</div>',
        unsafe_allow_html=True,
    )
    std_list = engine.list_standards()
    std_ids = [s[0] for s in std_list]
    std_metas = {s[0]: s[1] for s in std_list}
    std_idx = std_ids.index(st.session_state.standard) if st.session_state.standard in std_ids else 0
    _std_names = {"cn": T["std_cn"], "sg": T["std_sg"]}
    new_std = st.radio(
        "Standard",
        options=std_ids,
        format_func=lambda x: _std_names.get(
            x, f'{std_metas.get(x, {}).get("flag","")} {std_metas.get(x, {}).get("category", x)}'),
        index=std_idx,
        label_visibility="collapsed",
        key="std_radio",
    )
    if new_std != st.session_state.standard:
        st.session_state.standard = new_std
        # Re-run the review under the newly selected standard so the report
        # always reflects the current standard instead of stale results.
        if st.session_state.get("all_issues") and st.session_state.get("uploaded_image") is not None:
            st.session_state.review_loading = True
        st.rerun()
    st.caption(f'{T["active_std"]}: {STD_META.get("flag","")} {STD_META.get("civil_codes","")}')

    st.markdown("---")
    page_labels = {"home": T["nav_home"], "upload": T["nav_upload"],
                   "results": T["nav_results"], "architecture": T["nav_arch"],
                   "kb": T["nav_kb"]}
    nav = st.radio(
        "Navigation",
        options=["home", "upload", "results", "architecture", "kb"],
        format_func=lambda x: page_labels[x],
        key="nav_radio",
        label_visibility="collapsed",
    )
    if nav != st.session_state.page:
        st.session_state.page = nav
        st.rerun()
    st.markdown("---")
    st.markdown(
        f'<span class="aicher-label">{T["version"]}</span>',
        unsafe_allow_html=True,
    )

# ============================================================
# MAIN PAGE RENDERING
# ============================================================

# ---- LOADING STATE ----
if st.session_state.review_loading:
    uimg = st.session_state.get("uploaded_image")
    bdata = st.session_state.get("building_data", DEMO_DATA)
    if bdata is None:
        bdata = DEMO_DATA

    if uimg is None:
        st.warning(T["no_results"])
        st.session_state.review_loading = False
        if st.button(T["back_upload"], width="stretch"):
            st.rerun()
        st.stop()

    # Phase 2: drive the AgentArts multi-agent runtime; fall back locally.
    if _conduct_remote_review(bdata):
        st.stop()
    st.session_state.review_backend = "local"

    n_floors = len(bdata.get("floors", []))
    total_rooms = sum(len(f.get("rooms", [])) for f in bdata.get("floors", []))
    total_zones = sum(len(f.get("fire_zones", [])) for f in bdata.get("floors", []))

    st.markdown(f'<div class="aicher-label" style="margin-bottom:8px;">{T["sec_analysis"]}</div>', unsafe_allow_html=True)

    ca, cb = st.columns([1, 2])
    with ca:
        with st.container(border=True):
            st.image(uimg)
    with cb:
        st.markdown(
            f'<div style="font-size:36px;font-weight:800;color:{C["text"]};margin-bottom:20px;">'
            f'{T["reviewing_title"]}</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            f'<div style="font-size:14px;color:{C["muted"]};margin-bottom:16px;">'
            f'{T["std_label_running"]}: {STD_META.get("flag","")} <b>{STD_META.get("civil_codes","")}</b> + {STD_META.get("eee_codes","")}<br>'
            f'{T["floors_label"]}: {n_floors} · {T["rooms_label"]}: {total_rooms} · {T["zones_label"]}: {total_zones}</div>',
            unsafe_allow_html=True,
        )

        with st.status(T["status_init"], expanded=True) as status:
            time.sleep(0.4)
            floors_label = T["floors_label"]
            rooms_label = T["rooms_label"]
            zones_label = T["zones_label"]
            st.markdown(
                f'<span style="font-family:monospace;font-size:14px;color:{C["silver"]};">'
                f'{T["sys_prefix"]}{T["status_parsing"]} ({n_floors} {floors_label})</span>',
                unsafe_allow_html=True,
            )
            time.sleep(0.4)
            status.update(label=f'{T["status_loaded"]} — {n_floors} {floors_label}, {total_rooms} {rooms_label}, {total_zones} {zones_label}')

            with _ENGINE_LOCK:
                engine.set_standard(st.session_state.standard)
                results = run_full_review(bdata, record_judgments=True)

            # Per-floor agent logs
            for floor in bdata.get("floors", []):
                fname = _floor_label(floor.get("floor_name", floor.get("floor_id", "")))
                n_rooms = len(floor.get("rooms", []))
                time.sleep(0.4)
                status.update(label=f'{T["status_floor"]} {fname}...')
                st.markdown(
                    f'<span style="font-family:monospace;font-size:14px;color:{C["blue"]};">'
                    f'CIVIL [{fname}] | {T["log_civil"].format(n=n_rooms)} → {STD_META.get("civil_codes","")}</span>',
                    unsafe_allow_html=True,
                )
                time.sleep(0.3)
                st.markdown(
                    f'<span style="font-family:monospace;font-size:14px;color:{C["orange"]};">'
                    f'EEE   [{fname}] | {T["log_eee"]} → {STD_META.get("eee_codes","")}</span>',
                    unsafe_allow_html=True,
                )

            # Building-level check
            time.sleep(0.5)
            status.update(label=T["status_bld"])
            st.markdown(
                f'<span style="font-family:monospace;font-size:14px;color:{C["purple"]};">'
                f'BLD   | {T["log_bld"].format(n=n_floors)}</span>',
                unsafe_allow_html=True,
            )

            # Coordinator
            time.sleep(0.5)
            status.update(label=T["status_coord"])
            st.markdown(
                f'<span style="font-family:monospace;font-size:14px;color:{C["green"]};">'
                f'COORD | {T["log_coord"]}</span>',
                unsafe_allow_html=True,
            )
            time.sleep(0.6)

            total = len(results["all_issues"])
            n_conflicts = len(results["conflicts"])
            n_bld = len(results["building_results"])
            civ_n = len(results["civil_results"])
            eee_n = len(results["eee_results"])
            detail = T["status_done_detail"].format(total=total, civ_n=civ_n, eee_n=eee_n, n_bld=n_bld, n_conflicts=n_conflicts)
            status.update(
                label=f'{T["status_done"]} — {detail}',
                state="complete",
            )
            st.markdown(
                f'<span style="font-family:monospace;font-size:14px;color:{C["green"]};">'
                f'COORD | {T["log_done"].format(total=total, n_conflicts=n_conflicts, n_bld=n_bld)}</span>',
                unsafe_allow_html=True,
            )

        time.sleep(0.6)

    st.session_state.civil_results = results["civil_results"]
    st.session_state.eee_results = results["eee_results"]
    st.session_state.building_results = results["building_results"]
    st.session_state.structural_results = results["structural_results"]
    st.session_state.mep_results = results["mep_results"]
    st.session_state.accessibility_results = results.get("accessibility_results", [])
    st.session_state.predictive_results = results.get("predictive_results", [])
    st.session_state.predictive_ranking = results.get("predictive_ranking", [])
    st.session_state.predictive_monitor = results.get("predictive_monitor", {})
    st.session_state.coverage_findings = results.get("coverage_findings", [])
    st.session_state.discipline_checked = results.get("discipline_checked", {})
    st.session_state.discipline_notes = results.get("discipline_notes", {})
    st.session_state.clash_candidates = results.get("clash_candidates", [])
    st.session_state.conflicts = results["conflicts"]
    st.session_state.all_issues = results["all_issues"]
    st.session_state.judgments = results.get("judgments") or []
    st.session_state.ai_report = None
    st.session_state.ai_coord = None
    st.session_state.ai_error = None
    st.session_state.review_loading = False
    goto("results")
    st.rerun()

# ---- HOME / LANDING PAGE ----
elif st.session_state.page == "home":
    def _home_card(icon, color, title, desc):
        return (
            f'<div style="background:#fff;border:1px solid {C["border"]};border-radius:8px;'
            f'padding:20px;height:100%;">'
            f'<div style="width:36px;height:36px;border-radius:8px;background:{color}10;'
            f'display:flex;align-items:center;justify-content:center;font-size:19px;margin-bottom:10px;">{icon}</div>'
            f'<div style="font-size:16px;font-weight:700;color:{C["text"]};margin-bottom:4px;">{title}</div>'
            f'<div style="font-size:13.5px;color:{C["muted"]};line-height:1.6;">{desc}</div></div>'
        )

    # ---- hero ----
    st.markdown(
        f'<div style="text-align:center;padding:26px 0 8px;">'
        f'<div class="aicher-label" style="margin-bottom:14px;">{T["home_eyebrow"]}</div>'
        f'<div style="font-size:clamp(44px,9vw,82px);font-weight:800;letter-spacing:-1.5px;color:{C["text"]};line-height:1.05;">'
        f'ArchCheck</div>'
        f'<div style="font-size:clamp(26px,5vw,50px);font-weight:800;color:{C["blue"]};margin-top:12px;line-height:1.22;">'
        f'{T["home_title"]}</div>'
        f'<div style="max-width:880px;margin:20px auto 0;font-size:17.5px;color:{C["muted"]};'
        f'line-height:1.85;">{T["home_sub"]}</div></div>',
        unsafe_allow_html=True)

    # ---- CTA ----
    _h1, _h2, _h3, _h4 = st.columns([1.35, 1.05, 1.05, 1.35])
    if _h2.button(T["home_cta_primary"], type="primary", width="stretch", key="home_cta"):
        goto("upload")
        st.rerun()
    if _h3.button(T["home_cta_secondary"], width="stretch", key="home_arch"):
        goto("architecture")
        st.rerun()

    # ---- 3-step flow ----
    st.markdown(_sec_head(T["home_flow_t"], C["blue"]), unsafe_allow_html=True)
    _sf1, _sa1, _sf2, _sa2, _sf3 = st.columns([2, 0.35, 2, 0.35, 2])
    with _sf1:
        st.markdown(f'<div class="flow-node" style="background:{C["blue"]}12;color:{C["blue"]};'
                    f'border:1px solid {C["blue"]}30;min-height:86px;">{T["home_flow_1"]}'
                    f'<br><span style="font-weight:400;font-size:13px;color:{C["muted"]};">'
                    f'{T["home_flow_1s"]}</span></div>', unsafe_allow_html=True)
    with _sa1:
        st.markdown(f'<div style="font-size:24px;color:{C["silver"]};text-align:center;padding-top:24px;">→</div>',
                    unsafe_allow_html=True)
    with _sf2:
        st.markdown(f'<div class="flow-node" style="background:{C["purple"]}12;color:{C["purple"]};'
                    f'border:1px solid {C["purple"]}30;min-height:86px;">{T["home_flow_2"]}'
                    f'<br><span style="font-weight:400;font-size:13px;color:{C["muted"]};">'
                    f'{T["home_flow_2s"]}</span></div>', unsafe_allow_html=True)
    with _sa2:
        st.markdown(f'<div style="font-size:24px;color:{C["silver"]};text-align:center;padding-top:24px;">→</div>',
                    unsafe_allow_html=True)
    with _sf3:
        st.markdown(f'<div class="flow-node" style="background:{C["green"]}12;color:{C["green"]};'
                    f'border:1px solid {C["green"]}30;min-height:86px;">{T["home_flow_3"]}'
                    f'<br><span style="font-weight:400;font-size:13px;color:{C["muted"]};">'
                    f'{T["home_flow_3s"]}</span></div>', unsafe_allow_html=True)

    # ---- feature grid ----
    st.markdown(_sec_head(T["home_feat_t"], C["orange"]), unsafe_allow_html=True)
    _feats = [
        ("🧱", C["blue"], T["home_feat_1_t"], T["home_feat_1_d"]),
        ("🤖", C["purple"], T["home_feat_2_t"], T["home_feat_2_d"]),
        ("⚖️", C["text"], T["home_feat_3_t"], T["home_feat_3_d"]),
        ("🧊", C["blue"], T["home_feat_4_t"], T["home_feat_4_d"]),
        ("🔗", C["orange"], T["home_feat_5_t"], T["home_feat_5_d"]),
        ("📤", C["green"], T["home_feat_6_t"], T["home_feat_6_d"]),
    ]
    for _r in range(0, 6, 3):
        _fc = st.columns(3)
        for _col, (_ic, _co, _tt, _dd) in zip(_fc, _feats[_r:_r + 3]):
            with _col:
                st.markdown(_home_card(_ic, _co, _tt, _dd), unsafe_allow_html=True)

    st.markdown(
        f'<div style="text-align:center;font-size:13.5px;color:{C["silver"]};margin-top:22px;">'
        f'{T["home_footer"]}</div>', unsafe_allow_html=True)

# ---- UPLOAD PAGE ----
elif st.session_state.page == "upload":
    st.markdown(
        f'<div class="aicher-label" style="margin-bottom:6px;">{T["nav_upload"]}</div>',
        unsafe_allow_html=True)
    st.markdown(
        f'<div style="font-size:30px;font-weight:800;color:{C["text"]};line-height:1.25;">'
        f'{T["work_hero_title"]}</div>', unsafe_allow_html=True)
    st.markdown(
        f'<div style="font-size:14.5px;color:{C["muted"]};margin:6px 0 4px;max-width:980px;'
        f'line-height:1.65;">{T["hero_sub"]}</div>', unsafe_allow_html=True)
    st.markdown(
        f'<div class="aicher-band" style="margin-top:10px;">'
        f'<div class="band-civil"></div><div class="band-eee"></div><div class="band-bld"></div>'
        f'<div class="band-risk"></div><div class="band-pass"></div></div>',
        unsafe_allow_html=True)

    # 首屏行动：解析完成后「开始审查」直接出现在顶部，无需滚动
    _bdata_top = st.session_state.get("building_data")
    if _bdata_top and _bdata_top.get("floors"):
        if portal_client.backend_mode(portal_health(PORTAL_URL)) == "remote":
            st.caption(T["agent_remote_param_note"])
        _sb1, _sb2, _sb3 = st.columns([1, 2, 1])
        with _sb2:
            if st.button(T["start_btn"], type="primary", width="stretch",
                         key="start_review_top"):
                for state_key, bdata_key in (
                        ("uploaded_service", "pipe_service"),
                        ("uploaded_log", "maintenance_log"),
                        ("uploaded_monitoring", "pipe_monitoring")):
                    recs = st.session_state.get(state_key)
                    if recs:
                        _bdata_top[bdata_key] = recs
                    else:
                        _bdata_top.pop(bdata_key, None)
                st.session_state.review_loading = True
                st.rerun()

    c1, c2 = st.columns([1, 1])

    with c1:
        st.markdown(
            f'<div style="font-weight:700;font-size:17px;color:{C["text"]};margin-bottom:8px;">'
            f'{T["ifc_upload_t"]}</div>',
            unsafe_allow_html=True,
        )
        ifc_file = st.file_uploader(T["ifc_upload_hint"], type=["ifc"], key="ifc_up")
        if ifc_file is not None:
            _size_mb = len(ifc_file.getvalue()) / 1048576
            _est_s = 3 if _size_mb < 5 else int(max(20, min(90, _size_mb * 1.4)))
            _pstat = st.status(
                T["parse_running"].format(mb=f"{_size_mb:.1f}", s=_est_s),
                expanded=True)
            _pstat.write(T["parse_step_read"])
            try:
                # 全楼层 / 全房间：解析耗时与楼层上限无关（瓶颈在几何提取），
                # 之前 max_floors=3 只保留"房间最多的 3 层"，会让多层建筑漏审。
                # 按内容缓存：rerun 不再重复解析大模型。
                struct, _ifc_src = _parse_uploaded(ifc_file.getvalue())
                st.session_state.uploaded_ifc_path = _ifc_src
            except Exception as ex:
                _pstat.update(label=T["ifc_parse_fail"], state="error")
                st.error(f'{T["ifc_parse_fail"]}: {ex}')
            else:
                _pstat.write(T["parse_step_done"])
                _pstat.update(
                    label=T["parse_done_label"].format(
                        n=struct["storey_count"], r=struct["total_rooms"]),
                    state="complete")
                # Model usability QA: health dashboard + fatal gate (BIM Reader agent)
                qa = struct.get("qa") or {}
                if qa:
                    st.markdown(
                        f'<div style="font-weight:700;font-size:17px;color:{C["text"]};margin:6px 0 8px;">'
                        f'{T["model_health"]}</div>', unsafe_allow_html=True)
                    hm1, hm2 = st.columns([1, 3])
                    hm1.metric(T["qa_score"], f"{qa.get('score', 0)}/100")
                    hm2.progress(max(0, min(100, qa.get('score', 0))) / 100)
                    _qa_infos = []
                    for ch in qa.get("checks", []):
                        lvl = ch["level"]
                        msg = ch["message_en"] if LANG == "en" and ch.get("message_en") else ch["message"]
                        if lvl == "error":
                            st.error(msg)
                        elif lvl == "warn":
                            st.warning(msg)
                        else:
                            _qa_infos.append(msg)
                    if _qa_infos:
                        with st.expander(T["qa_details"], expanded=False):
                            for _qm in _qa_infos:
                                st.markdown(
                                    f'<div style="font-size:13.5px;color:{C["muted"]};padding:2px 0;">'
                                    f'• {_qm}</div>', unsafe_allow_html=True)
                    if qa.get("fatal"):
                        st.error(T["qa_blocked"])
                        st.stop()
                # rooms come from the IFC when present; otherwise empty (no fabrication)
                bdata = build_review_data(struct)
                # Invisible AI pre-judgment: normalise ambiguous room type /
                # material / pipe-system semantics before the engine judges.
                if bdata.get("source") == "ifc":
                    enrich_review_data(bdata)
                st.session_state.building_data = bdata
                st.session_state.data_version = st.session_state.get("data_version", 0) + 1
                st.session_state.model_qa = struct.get("qa") or {}
                if struct["total_rooms"] == 0:
                    st.warning(T["ifc_no_rooms"])
                first_rooms = bdata["floors"][0]["rooms"] if bdata.get("floors") else []
                if first_rooms:
                    st.session_state.uploaded_image, _ = render_room_plan(
                        first_rooms, bdata["floors"][0]["floor_name"],
                        bdata["floors"][0].get("plan_elements"))
                else:
                    st.session_state.uploaded_image = generate_sample_image(struct.get("file_name", "BIM"), variant=0)
                st.session_state.civil_results = []
                st.session_state.eee_results = []
                st.session_state.building_results = []
                st.session_state.structural_results = []
                st.session_state.mep_results = []
                st.session_state.predictive_results = []
                st.session_state.predictive_ranking = []
                st.session_state.predictive_monitor = {}
                st.session_state.uploaded_service = None
                st.session_state.uploaded_log = None
                st.session_state.uploaded_monitoring = None
                st.session_state.conflicts = []
                st.session_state.all_issues = []
                st.session_state.runtime_session_id = None
                st.session_state.chat_messages = []
                total_doors = sum(f["structure"]["doors"] for f in struct["floors"])
                st.success(
                    f'{T["ifc_parsed"]} {struct["storey_count"]} {T["ifc_storey_lbl"]} · '
                    f'{T["ifc_footprint_lbl"]} {struct["building_footprint_area_sqm"]} m² · '
                    f'{T["ifc_rooms_lbl"]} {struct["total_rooms"]} · '
                    f'{T["ifc_doors_lbl"]} {total_doors}')
                try:
                    _pv_sess = st.session_state.get("viewer_session") or uuid.uuid4().hex[:10]
                    st.session_state.viewer_session = _pv_sess
                    _pv_bytes = ifc_file.getvalue()
                    _pv_url = VIEWER_SERVER.serve_ifc(_pv_sess, _pv_bytes, ifc_file.name)
                    _pv_ver = hashlib.md5(_pv_bytes).hexdigest()[:12]
                    st.link_button(
                        T["preview_3d"],
                        f"{VIEWER_BASE}/?ifc={_pv_url}&session={_pv_sess}&lang={LANG}&v={_pv_ver}")
                except Exception:
                    pass
                for f in struct["floors"]:
                    s = f["structure"]
                    line = (f'<b>{_floor_label(f["name"])}</b> — {T["ifc_footprint_lbl"]} {f["footprint_area_sqm"]}m² · '
                            f'{T["ifc_rooms_lbl"]} {len(f["rooms"])} · {T["ifc_walls_lbl"]} {s["walls"]} · '
                            f'{T["ifc_doors_lbl"]} {s["doors"]} · {T["ifc_windows_lbl"]} {s["windows"]} · '
                            f'{T["ifc_door_w_lbl"]} {s["door_widths_m"]}m')
                    st.markdown(f'<div style="font-size:13px;color:{C["muted"]};padding:2px 0;">{line}</div>',
                                unsafe_allow_html=True)
                # 解析完成后立即 rerun 一次：让顶部「开始审查」按钮当屏出现
                # （_parse_uploaded 有内容缓存，rerun 仅做秒级重放）
                if st.session_state.get("_start_bar_for") != _ifc_src:
                    st.session_state["_start_bar_for"] = _ifc_src
                    st.rerun()

    with c2:
        st.markdown(
            f'<div style="font-size:17px;font-weight:700;color:{C["text"]};margin-bottom:10px;">'
            f'{T["data_t"]}</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            f'<p style="font-size:15px;color:{C["muted"]};margin-bottom:8px;">'
            f'{T["data_hint"]}</p>',
            unsafe_allow_html=True,
        )

        bdata = st.session_state.get("building_data")
        if bdata is None:
            st.info(T["need_upload"])
        else:
            _n_rooms = sum(len(f.get("rooms", [])) for f in bdata.get("floors", []))
            _render_params_editor(bdata, rooms_editable=(_n_rooms <= 150))
            _render_maint_uploaders(bdata)

    _bdata = st.session_state.get("building_data")

    # 审查覆盖范围（四专业）收进折叠区，避免挤占首屏
    _chips = [
        (C["blue"], T["chip_supervisor"]),
        (C["text"], T["chip_parse"]),
        (C["orange"], T["agent_judge"]),
        (C["purple"], T["chip_search"]),
        (C["green"], T["chip_analysts"]),
        (C["red"], T["agent_reviewer"]),
    ]
    _features = [
        ("🏗️", C["blue"], T["feat1_t"], T["feat1_d"]),
        ("⚖️", C["orange"], T["feat2_t"], T["feat2_d"]),
        ("🔍", C["red"], T["feat3_t"], T["feat3_d"]),
        ("🌐", C["purple"], T["feat4_t"], T["feat4_d"]),
    ]
    with st.expander(T["coverage_scope_t"], expanded=False):
        _chip_html = "".join(
            f'<div style="display:flex;align-items:center;gap:8px;">'
            f'<div style="width:12px;height:12px;background:{col};border-radius:2px;"></div>'
            f'<span style="font-size:14px;font-weight:600;">{lbl}</span></div>'
            for col, lbl in _chips)
        st.markdown(f'<div style="display:flex;gap:22px;margin:2px 0 12px;flex-wrap:wrap;">'
                    f'{_chip_html}</div>', unsafe_allow_html=True)
        _fc = st.columns(4)
        for _col, (_icon, _color, _title, _desc) in zip(_fc, _features):
            with _col:
                st.markdown(f"""<div class="aicher-card">
            <div class="aicher-feature-icon" style="background:{_color}15;">{_icon}</div>
            <div style="font-weight:700;font-size:16px;color:{C["text"]};margin-bottom:6px;">{_title}</div>
            <div style="font-size:13px;color:{C["muted"]};line-height:1.6;white-space:pre-line;">{_desc}</div>
            </div>""", unsafe_allow_html=True)

    if _bdata is None:
        st.markdown(
            f'<div style="text-align:center;margin-top:32px;padding:24px;color:{C["silver"]};font-size:14px;">'
            f'{T["need_upload"]}</div>',
            unsafe_allow_html=True,
        )

# ---- RESULTS PAGE ----
elif st.session_state.page == "results":
    uimg = st.session_state.get("uploaded_image")
    civil_r = st.session_state.get("civil_results", [])
    eee_r = st.session_state.get("eee_results", [])
    building_r = st.session_state.get("building_results", [])
    structural_r = st.session_state.get("structural_results", [])
    mep_r = st.session_state.get("mep_results", [])
    acc_r = st.session_state.get("accessibility_results", [])
    predictive_r = st.session_state.get("predictive_results", [])
    predictive_ranking = st.session_state.get("predictive_ranking", [])
    predictive_monitor = st.session_state.get("predictive_monitor", {})
    conflicts = st.session_state.get("conflicts", [])
    all_issues = st.session_state.get("all_issues", [])
    bdata = st.session_state.get("building_data") or DEMO_DATA

    if uimg is None:
        st.warning(T["no_results"])
        if st.button(T["back_upload"], width="stretch"):
            goto("upload")
            st.rerun()
        st.stop()

    # Generate per-floor annotated and correction images
    floors = bdata.get("floors", [])
    _plan_floors = [f for f in floors if f.get("rooms")]
    if _plan_floors:
        floors = _plan_floors
    annotated_by_floor = {}
    correction_by_floor = {}
    floor_by_name = {}  # floor_label -> floor dict (for interactive viewer)
    for fi, floor in enumerate(floors):
        fid = floor.get("floor_id", "")
        fname = _floor_label(floor.get("floor_name", fid))
        floor_by_name[fname] = floor  # 存起来给交互查看用
        floor_civ = [i for i in civil_r if i.get("floor_id") == fid]
        floor_eee = [i for i in eee_r if i.get("floor_id") == fid]
        floor_issues = floor_civ + floor_eee
        rooms = floor.get("rooms", [])

        if rooms:
            # data-driven plan — real rooms packed by area, markers on room centroids
            base_img, room_map = render_room_plan(rooms, fname, floor.get("plan_elements"))
            annotated_by_floor[fname] = annotate_room_plan(base_img, floor_issues, room_map)
            correction_by_floor[fname] = generate_correction_image(
                base_img, floor_civ, floor_eee, conflicts, bdata, fname,
                variant=fi, base_plan=base_img, room_map=room_map)
        else:
            base_img = generate_sample_image(fname, variant=fi)
            annotated_by_floor[fname] = annotate_image(base_img, floor_issues)
            correction_by_floor[fname] = generate_correction_image(
                base_img, floor_civ, floor_eee, conflicts, bdata, fname, variant=fi
            )

    OUTPUT.mkdir(parents=True, exist_ok=True)
    for fname, img in annotated_by_floor.items():
        safe = _safe_filename(fname).replace(" ", "_")
        img.save(OUTPUT / f"review_{safe}.png")
    for fname, img in correction_by_floor.items():
        safe = _safe_filename(fname).replace(" ", "_")
        img.save(OUTPUT / f"correction_{safe}.png")

    _tb1, _tb2, _tb3, _tb4 = st.tabs(
        [T["rtab_overview"], T["rtab_locate"], T["rtab_data"], T["rtab_report"]])

    with _tb1:
        _issues_n = len(all_issues)
        _high_n = sum(1 for i in all_issues if i.get("severity") == "High")
        _missing_n = sum(1 for i in all_issues if i.get("severity") == "Missing")
        _conf_n = len(conflicts)
        _disc_n = sum(1 for r in (civil_r, eee_r, building_r, structural_r, mep_r) if r)

        st.markdown(f'<div class="aicher-label" style="margin-bottom:8px;">{T["sec_results"]}</div>', unsafe_allow_html=True)
        st.markdown(
            f'<div style="font-size:32px;font-weight:800;color:{C["text"]};display:flex;align-items:center;gap:12px;flex-wrap:wrap;">'
            f'{T["results_title"]} <span style="font-size:16px;font-weight:600;background:{C["purple"]}18;color:{C["purple"]};padding:4px 14px;border-radius:4px;">{STD_META.get("flag","")} {STD_META.get("short_name","")}</span></div>',
            unsafe_allow_html=True,
        )
        st.markdown(f'<div style="font-size:15px;color:{C["muted"]};margin-bottom:14px;">{T["results_sub"]}</div>', unsafe_allow_html=True)

        # Overview strip: verdict-source badge + key numbers in one row
        _backend = st.session_state.get("review_backend")
        _badge = ""
        if _backend == "agentarts":
            _badge = (f'<span style="font-size:13px;font-weight:600;background:{C["purple"]}18;color:{C["purple"]};'
                      f'padding:4px 12px;border-radius:4px;">● {T["agent_backend_badge"]}</span>')
        elif _backend == "local_fallback":
            _badge = (f'<span style="font-size:13px;font-weight:600;background:{C["orange"]}18;color:{C["orange"]};'
                      f'padding:4px 12px;border-radius:4px;">● {T["agent_backend_local"]}</span>')

        def _kpi(value, label, color):
            return (f'<div style="display:flex;flex-direction:column;gap:2px;padding:0 20px;'
                    f'border-left:1px solid {C["border"]};">'
                    f'<span style="font-size:28px;font-weight:800;color:{color};line-height:1.1;">{value}</span>'
                    f'<span style="font-size:13px;color:{C["muted"]};">{label}</span></div>')

        st.markdown(
            f'<div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin:4px 0 6px 0;">'
            f'{_badge}'
            + _kpi(_issues_n, T["s_total"], C["text"])
            + _kpi(_high_n, T["s_high"], C["red"])
            + _kpi(_missing_n, T["s_missing"], C["silver"])
            + _kpi(_conf_n, T["s_conf"], C["orange"])
            + _kpi(_disc_n, T["s_disc"], C["purple"])
            + '</div>', unsafe_allow_html=True)

        if _backend == "agentarts":
            _agent_reply = st.session_state.get("agent_reply") or ""
            _agent_trace = st.session_state.get("agent_trace") or []
            _agent_deg = st.session_state.get("agent_degraded")
            _summary = T["agent_summary_fmt"].format(n=_issues_n, h=_high_n)
            with st.expander(f'{T["agent_panel_title"]} · {_summary}', expanded=False):
                st.caption(T["agent_panel_meta"])
                if _agent_deg:
                    st.warning(T["agent_degraded"])
                if st.session_state.get("agent_stopped") == "budget_exhausted":
                    st.info(T["agent_stopped_budget"])
                if _agent_reply:
                    st.markdown(_agent_reply)
                if _agent_trace:
                    st.markdown(f'**{T["agent_trace_title"]}**')
                    for _ev in _agent_trace:
                        st.markdown(_trace_line(_ev), unsafe_allow_html=True)

        if bdata.get("source") == "ifc" and sum(len(f.get("rooms", [])) for f in floors) == 0:
            st.warning(T["ifc_no_rooms"])

        # ① BIM Reader — model usability QA
        _qa = st.session_state.get("model_qa") or {}
        if _qa:
            st.markdown(_sec_head(f'{T["model_health"]} · QA', C["blue"]), unsafe_allow_html=True)
            _q1, _q2 = st.columns([1, 3])
            _q1.metric(T["qa_score"], f"{_qa.get('score', 0)}/100")
            _q2.progress(max(0, min(100, _qa.get('score', 0))) / 100)
            _qa_infos = []
            for _ch in _qa.get("checks", []):
                _lv = _ch["level"]
                _msg = _ch["message_en"] if LANG == "en" and _ch.get("message_en") else _ch["message"]
                if _lv == "error":
                    st.error(_msg)
                elif _lv == "warn":
                    st.warning(_msg)
                else:
                    _qa_infos.append(_msg)
            if _qa_infos:
                with st.expander(T["qa_details"], expanded=False):
                    for _qm in _qa_infos:
                        st.markdown(
                            f'<div style="font-size:13.5px;color:{C["muted"]};padding:2px 0;">'
                            f'• {_qm}</div>', unsafe_allow_html=True)

        # Deterministic verdict section (numbers already shown in the overview strip)
        st.markdown(_sec_head(T["agent_judge"], C["orange"]), unsafe_allow_html=True)

        # Honest per-discipline check status: 0 findings could mean "checked, clean"
        # or "not checked (no elements to judge)" — make the difference visible.
        _chk = st.session_state.get("discipline_checked", {})
        _notes = st.session_state.get("discipline_notes", {})
        _discs = [("civil", civil_r, T["disc_civil"]), ("eee", eee_r, T["disc_eee"]),
                  ("structural", structural_r, T["disc_str"]), ("mep", mep_r, T["disc_mep"]),
                  ("building", building_r, T["disc_bld"])]
        _cells = []
        for _k, _r, _lbl in _discs:
            _n = len(_r)
            _c = _chk.get(_k, 0)
            if _n > 0:
                _st = f'<b style="color:{C["orange"]};">{T["disc_n_found"].format(n=_n)}</b>'
            elif _c > 0:
                _st = T["disc_clean"]
            elif _k == "structural" and _notes.get("structural_unit_suspicious", 0) > 0:
                _st = T["disc_unit_susp"].format(n=_notes["structural_unit_suspicious"])
            else:
                _st = T["disc_unchecked"]
            _cells.append(f'<span>{_lbl}: {_st}</span>')
        st.markdown(f'<div style="font-size:13px;color:{C["muted"]};margin:10px 0 4px;">'
                    f'{T["s_disc_check"]}：{"　".join(_cells)}</div>', unsafe_allow_html=True)




    # ---- reusable renderers (split/full layout chosen in Tab 2)
    # ---- ③ 三维模型 + ④⑤ 审查结果（左右分栏；右栏固定高度可滚动）----
    def _render_viewer():
        # ---- ③ 3D Viewer ----
        st.markdown(
            f'<div style="font-size:18px;font-weight:700;color:{C["blue"]};'
            f'margin:22px 0 10px;">{T["view3d_sec"]}</div>',
            unsafe_allow_html=True)
        # ---- 🔎 自然语言定位（AI 只做语义→规则映射，判定仍由确定性规则给出）----
        _nl_q = st.text_input(
            T["nl_label"],
            placeholder=T["nl_placeholder"],
            key="nl_query_input", label_visibility="visible")
        if st.button(T["nl_button"], key="nl_query_go") and _nl_q.strip():
            _spec, _err = _nl_parse_query(_nl_q.strip())
            if _err:
                st.warning(f"⚠️ {_err}")
            else:
                _matched = _nl_filter_issues(all_issues, _spec)
                if not _matched:
                    st.info(T["nl_no_match"])
                else:
                    _ncmd = _nl_highlight_cmd(
                        _matched, _room_element_gids(0, bdata), _build_gid_bbox_map(bdata))
                    if _ncmd:
                        st.session_state["3d_cmd"] = json.dumps(_ncmd, ensure_ascii=False)
                        st.success(T["nl_matched"].format(n=len(_matched)))
                    else:
                        st.info(T["nl_no_geometry"].format(n=len(_matched)))
        try:
            _ifc_path = Path(st.session_state.get("uploaded_ifc_path")
                             or (OUTPUT / "uploaded_building.ifc"))
            if _ifc_path.exists():
                _session = st.session_state.get("viewer_session")
                if not _session:
                    _session = uuid.uuid4().hex[:10]
                    st.session_state.viewer_session = _session
                _ifc_bytes = _ifc_path.read_bytes()
                _ver = hashlib.md5(_ifc_bytes).hexdigest()[:12]
                _ifc_url = VIEWER_SERVER.serve_ifc(_session, _ifc_bytes,
                                                   _ifc_path.name)
                # 固定路径 + 浏览器缓存会让新上传继续显示旧模型；内容哈希强制刷新。
                _ifc_url = f"{_ifc_url}?v={_ver}"
                # 写入违规构件标记（3D viewer fetch 读取）
                _vmarkers = _collect_violation_markers(bdata, all_issues)
                _vdir = OUTPUT / "viewer_tmp" / _session
                _vdir.mkdir(parents=True, exist_ok=True)
                (_vdir / "violations.json").write_text(
                    json.dumps(_vmarkers, ensure_ascii=False), encoding="utf-8")
                # 写入构件信息（材料/楼层/触发规则），供 3D 点击详情面板展示
                _einfo = _collect_element_info(bdata, all_issues)
                (_vdir / "elements.json").write_text(
                    json.dumps(_einfo, ensure_ascii=False), encoding="utf-8")
                # 写入房间清单，供 3D viewer 楼层/房间导航
                (_vdir / "rooms.json").write_text(
                    json.dumps(_collect_room_manifest(bdata), ensure_ascii=False),
                    encoding="utf-8")
                _viewer_base = f"{VIEWER_BASE}/?ifc={_ifc_url}&session={_session}&lang={LANG}&v={_ver}&embed=1"
                # 定位通过自定义组件参数直接转发给内层 viewer；
                # 组件带稳定 key，重跑时不会重建 iframe。
                _viewer_cmd = st.session_state.get("3d_cmd", "")
                _vr_manifest = OUTPUT / "vr_assets" / _ver / "manifest.json"
                if _vr_manifest.is_file():
                    _tab_review, _tab_vr = st.tabs(
                        [T["tab_3d_review"], T["tab_indoor"]])
                    with _tab_review:
                        _viewer_embed(url=_viewer_base, height=860, command=_viewer_cmd,
                                      key=f"viewer_embed_{_session}")
                    with _tab_vr:
                        _vr_url = (f"{VIEWER_SERVER.base_url}/vr/?model={_ver}"
                                   f"&session={_session}&embed=1&lang={LANG}")
                        _vr_top = (f"{VIEWER_SERVER.base_url}/vr/?model={_ver}"
                                   f"&session={_session}&lang={LANG}")
                        _vr_embed(url=_vr_url, height=800,
                                  key=f"vr_embed_{_session}")
                        st.markdown(
                            f'<div style="font-size:12px;color:#8fa1bb;margin:4px 0 8px;">'
                            f'{T["vr_hint"].format(url=_vr_top)}'
                            f'</div>',
                            unsafe_allow_html=True,
                        )
                else:
                    _viewer_embed(url=_viewer_base, height=860, command=_viewer_cmd,
                                  key=f"viewer_embed_{_session}")
                    st.caption(T["vr_no_asset"])
                # 违规统计
                _n_hi = sum(1 for m in _vmarkers if m["severity"] == "High")
                _n_med = sum(1 for m in _vmarkers if m["severity"] == "Medium")
                _n_low = sum(1 for m in _vmarkers if m["severity"] == "Low")
                st.caption(T["violation_stats"].format(
                    hi=_n_hi, med=_n_med, low=_n_low, n=len(_vmarkers)))
            else:
                st.info(T["view3d_no_ifc"])
        except Exception as _e3:
            st.error(T["view3d_load_fail"].format(err=_e3))


    def render_issue_cards(issues, css_class, show_floor=True):
        if not issues:
            st.success(T["no_issue"])
            return
        for i, iss in enumerate(issues, 1):
            sev = iss.get("severity", "Medium")
            floor_tag = ""
            if show_floor and iss.get("floor_name"):
                floor_tag = f'<span class="floor-tag">{_floor_label(iss["floor_name"])}</span>'
            loc_label = T["loc"]
            ref_label = T["ref"]
            _tl = {"civil": T["disc_civil"], "eee": T["disc_eee"], "building": T["disc_bld"],
                   "structural": T["disc_str"], "mep": T["disc_mep"], "accessibility": T["disc_acc"],
                   "conflict": T["disc_conf"]}
            _itype = iss.get("type", "")
            _sev_cls = {"High": "high", "Medium": "medium", "Low": "low", "Missing": "missing",
                        "Predictive": "predictive"}.get(sev, "low")
            _disc_cls = {"civil": "civil", "eee": "eee", "building": "building",
                         "structural": "structural", "mep": "mep", "accessibility": "accessibility",
                         "conflict": "conflict"}.get(_itype, "low")
            evid = ""
            if iss.get("review_status") == "verified" and iss.get("review_evidence"):
                evid = (f'<div class="card-meta" style="color:{C["green"]};">'
                        f'🔍 {T["review_evid"]}: {iss["review_evidence"][:150]}</div>')
            st.markdown(f'''<div class="issue-card {css_class}">
            <div class="card-title">{i}. {iss["title"]}
            <span class="tag tag-disc-{_disc_cls}">{_tl.get(_itype, _itype)}</span>
            <span class="tag tag-sev-{_sev_cls}">{sev}</span>
            {floor_tag}</div>
            <div class="card-desc">{iss.get("description","")}</div>
            <div class="card-meta">{loc_label}: {iss.get("location","-")} | {ref_label}: {iss.get("code_ref","-")}</div>
            {evid}
            </div>''', unsafe_allow_html=True)

    def _render_folded_issue_cards(issues, room_gids=None, highlight_room=None,
                                   gid_bbox=None, room_hull=None):
        """可折叠问题卡片（Streamlit 原生 expander），支持 3D 定位按钮。

        highlight_room: 3D 中点击构件所在的房间名，对应问题自动展开高亮。
        gid_bbox: 全局 GlobalId → viewer 坐标 bbox，用于构件级精确定位。
        room_hull: 房间名 → hull 轮廓框，用于房间内无构件时的兜底定位。
        """
        room_gids = room_gids or {}
        gid_bbox = gid_bbox or {}
        room_hull = room_hull or {}
        if not issues:
            return
        _tl = {"civil": T["disc_civil"], "eee": T["disc_eee"],
               "building": T["disc_bld"], "structural": T["disc_str"],
               "mep": T["disc_mep"], "accessibility": T["disc_acc"],
               "conflict": T["disc_conf"]}
        _tc = {"civil": C["blue"], "eee": C["orange"], "building": C["purple"],
               "structural": C["green"], "mep": "#1f6f8b",
               "accessibility": "#8a6d00", "conflict": C["red"]}
        _sc = {"High": C["red"], "Medium": C["orange"], "Low": C["silver"],
               "Missing": C["silver"], "Predictive": C["purple"]}
        for i, iss in enumerate(issues, 1):
            sev = iss.get("severity", "Medium")
            itype = iss.get("type", "")
            dot_color = _tc.get(itype, C["muted"])
            sev_color = _sc.get(sev, C["silver"])
            disc_label = _tl.get(itype, itype)
            floor_s = _floor_label(iss["floor_name"]) if iss.get("floor_name") else ""
            loc = iss.get("location", "-")
            ref = iss.get("code_ref", "-")
            desc = iss.get("description", "")
            bg = "#ffffff"
            if sev == "High":
                bg = "#FEF2F2"
            elif sev == "Medium" and itype == "building":
                bg = "#F8F5FC"

            # 3D 中点击的构件所在房间 → 该问题高亮展开
            is_highlight = bool(highlight_room) and str(iss.get("location", "")).strip() == str(highlight_room).strip()
            sev_dot = {"High": "🔴", "Medium": "🟠", "Predictive": "🟣"}.get(sev, "⚪")
            _prefix = "🎯 " if is_highlight else ""
            with st.expander(f"{_prefix}{sev_dot} {i}. {iss['title']}", expanded=is_highlight,
                             key=f"issue_exp_{css_class}_{i}_{iss.get('rule_id','')}"):
                # 标签行：严重度 + 学科
                st.markdown(
                    f'<span style="display:inline-block;font-size:11px;padding:2px 9px;'
                    f'border-radius:10px;background:{sev_color}20;color:{sev_color};'
                    f'font-weight:700;">{sev}</span>'
                    f'<span style="display:inline-block;font-size:11px;padding:2px 9px;'
                    f'border-radius:10px;background:{dot_color}15;color:{dot_color};'
                    f'font-weight:600;margin-left:6px;">{disc_label}</span>',
                    unsafe_allow_html=True)
                # 描述
                if desc:
                    st.markdown(
                        f'<div style="font-size:13px;color:#4B5563;line-height:1.75;'
                        f'margin-top:8px;">{desc}</div>',
                        unsafe_allow_html=True)
                # 位置 / 规范
                _meta = []
                if floor_s or loc and loc != "-":
                    _meta.append(f"📍 {floor_s}{'｜' if floor_s and loc else ''}{loc if loc != '-' else ''}")
                if ref and ref != "-":
                    _meta.append(f"📜 {ref}")
                if _meta:
                    st.caption("　　".join(_meta))

                # 定位到 3D 按钮（回调形式：在 rerun 前设好状态，避免"点两次"）
                btn_key = f"goto3d_{iss.get('rule_id','')}_{i}_{iss.get('location','')}"
                _h_pre, _cmd_pre = _goto_target_for_issue(iss, room_gids, gid_bbox, room_hull)

                def _go(_h=_h_pre, _c=_cmd_pre):
                    st.session_state["3d_cmd"] = json.dumps(_c, ensure_ascii=False) if _c else ""

                st.button(T["btn_locate_3d_model"], key=btn_key, on_click=_go,
                          use_container_width=True)

    _judg_idx = {}
    for _jr in (st.session_state.get("judgments") or []):
        _judg_idx.setdefault(_jr.get("rule_id"), []).append(_jr)
    _AGENT_OF_TYPE = {"civil": "fire_analyst", "building": "fire_analyst",
                      "eee": "eee_analyst", "mep": "mep_analyst",
                      "structural": "structural_analyst"}

    def _render_trace(iss, key):
        """决策追溯：规则 → 条文 → 判定输入 → 复核 → 解释者。"""
        _rid = iss.get("rule_id", "")
        _rule = engine.find_rule(_rid) or {}
        _rows = _judg_idx.get(_rid) or []
        _loc = [r for r in _rows if r.get("floor_id") == iss.get("floor_id")] or _rows
        _j = _loc[0] if _loc else {}
        with st.expander(f"🔗 {T['trace_t']}", expanded=False, key=f"trace_{key}"):
            st.markdown(f"**{T['trace_rule']}**：`{_rid}` · "
                        f"{_rule.get('name') or iss.get('title', '')} · {iss.get('severity', '')}")
            st.markdown(f"**{T['trace_code']}**："
                        f"{iss.get('code_ref') or _rule.get('code_ref', '-')}")
            if _j.get("field"):
                st.markdown(f"**{T['trace_input']}**：`{_j.get('field')}` = "
                            f"{_j.get('value')} {_j.get('operator', '')} {_j.get('threshold')}")
                _reason = str(_j.get("reason") or "")
                if _reason and any(ord(ch) > 127 for ch in _reason):
                    st.caption(_reason)
            else:
                st.caption(T["trace_no_input"].format(field=_rule.get("field") or "?"))
            try:
                _ev = _retrieve_evidence(
                    f"{_rule.get('name', '')} {iss.get('code_ref', '')}", 2)
            except Exception as _exc:
                _ev = []
                st.caption(f"evidence unavailable: {type(_exc).__name__}")
            for _e in (_ev or [])[:2]:
                st.markdown(
                    f'<div style="font-size:13px;color:{C["muted"]};'
                    f'border-left:3px solid {C["border"]};padding:2px 10px;margin:4px 0;">'
                    f'{_e.get("doc", "")} · {float(_e.get("score", 0)):.2f}<br>'
                    f'{str(_e.get("text", ""))[:180]}</div>', unsafe_allow_html=True)
            try:
                st.markdown(f"**{T['trace_review']}**：{iss.get('review_status') or '-'}"
                            + (f" · {iss.get('review_evidence')}" if iss.get("review_evidence") else ""))
            except Exception as _exc:
                st.caption(f"review line failed: {type(_exc).__name__}: {_exc}")
            _ag = _AGENT_OF_TYPE.get(iss.get("type", ""))
            _trace_rows = st.session_state.get("agent_trace") or []
            _hits = [t for t in _trace_rows
                     if t.get("agent") == _ag or t.get("tool") == _ag]
            if _hits:
                _t0 = _hits[-1]
                st.markdown(f"**{T['trace_agent']}**：🤖 {_ag} · "
                            f"{_t0.get('status', 'ok')} · {_t0.get('latency_ms', '-')} ms")
            else:
                st.markdown(f"**{T['trace_agent']}**：{T['trace_agent_local']}")

    def _render_aggregated_cards(cards, room_gids=None, gid_bbox=None, room_hull=None,
                                 key_prefix="agg"):
        """渲染聚合后的问题卡片：每张卡片 = 一条规则 × N 个实例，展开看明细。

        key_prefix 用于隔离不同分区（真实违规 / 数据缺失）的 widget key ——
        同一 rule_id 可能同时出现在两区（部分构件违规、部分构件缺字段），
        若共用命名空间会触发 StreamlitDuplicateElementKey。
        """
        room_gids = room_gids or {}
        gid_bbox = gid_bbox or {}
        room_hull = room_hull or {}
        _tl = {"civil": T["disc_civil"], "eee": T["disc_eee"],
               "building": T["disc_bld"], "structural": T["disc_str"],
               "mep": T["disc_mep"], "accessibility": T["disc_acc"],
               "conflict": T["disc_conf"]}
        _tc = {"civil": C["blue"], "eee": C["orange"], "building": C["purple"],
               "structural": C["green"], "mep": "#1f6f8b",
               "accessibility": "#8a6d00", "conflict": C["red"]}
        _sc = {"High": C["red"], "Medium": C["orange"], "Low": C["silver"],
               "Missing": C["silver"], "Predictive": C["purple"], "NotChecked": C["silver"]}
        _sev_dot = {"High": "🔴", "Medium": "🟠", "Low": "🟢",
                    "Missing": "⚪", "Predictive": "🟣", "NotChecked": "⚪"}

        for idx, card in enumerate(cards):
            sev = card.get("severity", "Low")
            itype = card.get("type", "")
            sev_color = _sc.get(sev, C["silver"])
            dot_color = _tc.get(itype, C["muted"])
            disc_label = _tl.get(itype, itype)
            sev_dot = _sev_dot.get(sev, "⚪")
            count = card.get("count", 0)
            title = card.get("title", "")
            rule_id = card.get("rule_id", "")
            by_floor = card.get("by_floor", {})
            items = card.get("items", [])

            floor_summary = ""
            if by_floor and len(by_floor) <= 4:
                parts = [f"{fl}:{cnt}" for fl, cnt in list(by_floor.items())[:4]]
                floor_summary = " · " + "  ".join(parts)
            elif by_floor:
                total_fl = len(by_floor)
                top3 = list(by_floor.items())[:3]
                parts = [f"{fl}:{cnt}" for fl, cnt in top3]
                floor_summary = f" · {total_fl} 层（{' '.join(parts)} …）"

            label = f"{sev_dot} {idx+1}. {title}"
            sub_info = f"[{rule_id}] {count} 处 · {disc_label}{floor_summary}"

            with st.expander(label, expanded=False,
                             key=f"{key_prefix}_exp_{rule_id}_{idx}"):
                st.markdown(
                    f'<span style="display:inline-block;font-size:11px;padding:2px 9px;'
                    f'border-radius:10px;background:{sev_color}20;color:{sev_color};'
                    f'font-weight:700;">{sev}</span>'
                    f'<span style="display:inline-block;font-size:11px;padding:2px 9px;'
                    f'border-radius:10px;background:{dot_color}15;color:{dot_color};'
                    f'font-weight:600;margin-left:6px;">{disc_label}</span>'
                    f'<span style="display:inline-block;font-size:11px;padding:2px 9px;'
                    f'border-radius:10px;background:#f3f4f6;color:#6b7280;'
                    f'margin-left:6px;">{count} 处</span>',
                    unsafe_allow_html=True)

                if by_floor:
                    st.caption(f"📊 楼层分布：{', '.join(f'{fl} {cnt}处' for fl, cnt in by_floor.items())}")

                st.markdown(f"---\n**{T.get('detail_list', '明细')}（{count} 条）**")
                for j, iss in enumerate(items, 1):
                    floor_s = _floor_label(iss["floor_name"]) if iss.get("floor_name") else ""
                    loc = iss.get("location", "-")
                    ref = iss.get("code_ref", "-")
                    desc = iss.get("description", "")
                    _bg = "#f9fafb"
                    if sev == "High":
                        _bg = "#fef2f2"
                    st.markdown(
                        f'<div style="background:{_bg};border-radius:6px;padding:8px 12px;'
                        f'margin-bottom:6px;font-size:13px;line-height:1.6;">'
                        f'<div style="font-weight:600;">{j}. {loc}</div>'
                        f'<div style="color:#4b5563;margin-top:2px;">{desc}</div>'
                        f'<div style="font-size:11px;color:#9ca3af;margin-top:4px;">'
                        f'{floor_s}{"｜" if floor_s and ref and ref != "-" else ""}'
                        f'{"📜 " + ref if ref and ref != "-" else ""}</div>'
                        f'</div>',
                        unsafe_allow_html=True)

                    # 展开明细里逐条定位：有构件 GlobalId 精确定位，
                    # 没有则按房间/楼层兜底（本地引擎的结果不带 gid）。
                    def _go_issue(_i=iss, _rg=room_gids, _gb=gid_bbox, _rh=room_hull):
                        _h, _c = _goto_target_for_issue(_i, _rg, _gb, _rh)
                        st.session_state["3d_cmd"] = json.dumps(_c, ensure_ascii=False) if _c else ""
                    st.button(T["btn_locate_3d"], key=f"{key_prefix}3d_{rule_id}_{idx}_{j}",
                              on_click=_go_issue)
                    _render_trace(iss, f"{key_prefix}_{rule_id}_{idx}_{j}")

    def _render_summary_bar(summary):
        """渲染顶部审查总览：KPI 卡片行（无装饰，数字为主）。"""
        high = summary["high_count"]
        med = summary["medium_count"]
        low = summary["low_count"]
        missing_rules = summary["missing_rule_count"]
        nc_rules = summary["not_checked_rule_count"]
        real_rules = summary["real_rule_count"]
        real_count = summary["real_violations"]

        _kpis = [
            (high, "高危", C["red"]),
            (med, "中等", C["orange"]),
            (low, "轻微", C["silver"]),
            (missing_rules, "数据缺失（类）", "#8a6d00"),
            (real_rules, "判定规则（类）", C["blue"]),
        ]
        _cards = "".join(
            f'<div style="background:#fff;border:1px solid {C["border"]};border-radius:8px;'
            f'padding:12px 16px;">'
            f'<div style="font-size:30px;font-weight:800;color:{_col};line-height:1.1;">{_val}</div>'
            f'<div style="font-size:12.5px;color:{C["silver"]};margin-top:2px;">{_lab}</div></div>'
            for _val, _lab, _col in _kpis)
        st.markdown(
            f'<div style="display:grid;grid-template-columns:repeat(5,1fr);gap:12px;'
            f'margin-bottom:6px;">{_cards}</div>'
            f'<div style="font-size:12.5px;color:{C["silver"]};margin-bottom:10px;">'
            f'共 {real_count} 处问题 · 未检查 {nc_rules} 类规则</div>',
            unsafe_allow_html=True)

    def _render_conflict_section(conflicts, compact=False):
        """冲突问题区块：⚠️ 红色标题条 + 可折叠卡片，与普通问题卡片视觉一致。"""
        if not conflicts:
            return
        st.markdown(
            f'<div style="background:#FEF2F2;border:1px solid #FECACA;'
            f'border-radius:8px;padding:10px 16px;margin:14px 0 10px;">'
            f'<span style="font-weight:700;font-size:15px;color:{C["red"]};">'
            f'⚠️ {T["tab_conf"]}（{len(conflicts)}）</span>'
            f'<span style="font-size:11.5px;color:{C["red"]};opacity:.75;'
            f'margin-left:10px;">构件之间存在冲突，需人工复核</span></div>',
            unsafe_allow_html=True)
        for i, iss in enumerate(conflicts, 1):
            sev = iss.get("severity", "High")
            floor_s = _floor_label(iss["floor_name"]) if iss.get("floor_name") else ""
            loc = iss.get("location", "") or ""
            ref = iss.get("code_ref", "") or ""
            with st.expander(f"🔴 {i}. {iss['title']}", expanded=False,
                             key=f"conflict_exp_{i}"):
                st.markdown(
                    f'<span style="display:inline-block;font-size:11px;'
                    f'padding:2px 9px;border-radius:10px;background:{C["red"]}20;'
                    f'color:{C["red"]};font-weight:700;">{sev}</span>'
                    f'<span style="display:inline-block;font-size:11px;'
                    f'padding:2px 9px;border-radius:10px;background:{C["red"]}12;'
                    f'color:{C["red"]};font-weight:600;margin-left:6px;">{T["disc_conf"]}</span>',
                    unsafe_allow_html=True)
                _d = iss.get("description", "")
                if _d:
                    st.markdown(
                        f'<div style="font-size:13px;color:#4B5563;line-height:1.75;'
                        f'margin-top:8px;">{_d}</div>', unsafe_allow_html=True)
                _m = []
                if floor_s or loc:
                    _m.append(f"📍 {floor_s}{'｜' if floor_s and loc else ''}{loc}")
                if ref:
                    _m.append(f"📜 {ref}")
                if _m:
                    st.caption("　　".join(_m))


    def _render_element_detail(el_id, floor_data, all_issues, bdata):
        """Render detail panel for a clicked plan element."""
        if not floor_data:
            return
        # 找这个构件（从 plan_elements 里）
        el = None
        for pe in floor_data.get("plan_elements", []):
            if pe.get("id") == el_id or pe.get("global_id") == el_id:
                el = pe
                break
        if not el:
            # 可能是房间
            for r in floor_data.get("rooms", []):
                if r.get("room_id") == el_id or r.get("id") == el_id or str(r.get("name", "")) == str(el_id):
                    el = {"kind": "room", **r}
                    break
        if not el:
            st.caption(f"构件 ID: {el_id[:30]}...")
            return

        kind = el.get("kind", "unknown")
        name = el.get("name", "—")
        with st.container(border=True):
            st.markdown(f'<div style="font-weight:700;font-size:14px;color:{C["orange"]};margin-bottom:4px;">'
                        f'📌 {name}</div>', unsafe_allow_html=True)
            st.caption(f"类型: {kind} · 楼层: {_floor_label(floor_data.get('floor_name', ''))}")

            # 几何字段
            bbox = el.get("bbox")
            if bbox and len(bbox) >= 6:
                dx = round(bbox[2] - bbox[0], 3)
                dy = round(bbox[3] - bbox[1], 3)
                dz = round(bbox[5] - bbox[4], 3)
                cols = st.columns(3)
                cols[0].metric("X (m)", dx)
                cols[1].metric("Y (m)", dy)
                cols[2].metric("Z (m)", dz)

            # 房间面积
            if kind == "room" and el.get("room_area_sqm"):
                st.metric("面积 (m²)", el["room_area_sqm"])

            # 关联的审查问题
            el_issues = []
            for iss in all_issues:
                loc = iss.get("location", "") or ""
                # 房间名匹配
                if kind == "room" and name and str(name) in str(loc):
                    el_issues.append(iss)
                # 构件级匹配（按 element_id，如果问题里带的话）
                elif iss.get("element_id") == el_id:
                    el_issues.append(iss)
            if el_issues:
                st.markdown(f'<div style="font-weight:600;font-size:12px;color:{C["red"]};margin:8px 0 4px;">'
                            f'⚠️ 关联问题 ({len(el_issues)})</div>', unsafe_allow_html=True)
                for iss in el_issues[:3]:
                    sev = iss.get("severity", "Low")
                    st.markdown(f'<div style="font-size:12px;padding:4px 6px;background:{C["red"]}10;'
                                f'border-radius:3px;margin-bottom:3px;">'
                                f'<span style="font-weight:600;">{iss.get("rule_id","")}</span> '
                                f'{iss.get("title","")} '
                                f'<span style="color:{C["red"]};float:right;">{sev}</span></div>',
                                unsafe_allow_html=True)
                if len(el_issues) > 3:
                    st.caption(f"……还有 {len(el_issues) - 3} 条")
            else:
                st.markdown(f'<div style="font-size:12px;color:{C["green"]};padding:4px;'
                            f'background:{C["green"]}10;border-radius:3px;text-align:center;">'
                            f'✅ 该构件无关联违规</div>', unsafe_allow_html=True)

            # ID
            if el_id:
                with st.expander("ID / 技术信息"):
                    st.code(f"GlobalId: {el_id}\nType: {el.get('ifc_type', kind)}", language=None)


    # 桥接组件：双向通道
    #   viewer → Python：点击构件回传 globalId
    #   Python → viewer：把定位指令 postMessage 推给 viewer（不依赖 iframe 重载，实时生效）
    _cmd = st.session_state.get("3d_cmd", "")
    _clicked = _click_bridge(command=_cmd, key="viewer_click_bridge")
    if _clicked and isinstance(_clicked, dict):
        if _clicked.get("type") == "elementClicked":
            st.session_state["3d_clicked_gid"] = _clicked.get("globalId", "")
            st.session_state["3d_clicked_name"] = _clicked.get("name", "")
            st.session_state["3d_clicked_ifcType"] = _clicked.get("ifcType", "")
        elif _clicked.get("type") == "elementUnclicked":
            st.session_state["3d_clicked_gid"] = ""


    def _render_issues():
        _rtab_iss, _rtab_plan = st.tabs([T["tab_issues"], T["tab_plans"]])
        with _rtab_iss:
            with st.container(height=1008, border=False):
                    _all_issues = civil_r + eee_r + building_r + structural_r + mep_r + acc_r + predictive_r
                    _cov_findings = st.session_state.get("coverage_findings", [])
                    _full_result = {"all_issues": _all_issues,
                                    "coverage_findings": _cov_findings,
                                    "conflicts": conflicts}
                    _summary = engine.build_review_summary(_full_result)

                    # 总览条
                    _render_summary_bar(_summary)

                    _filter_all_label = T["filter_all"] + "（不含冲突）"
                    _fopt = {_filter_all_label: "all",
                             T["disc_civil"]: "civil",
                             T["disc_eee"]: "eee",
                             T["disc_bld"]: "building",
                             T["disc_str"]: "structural",
                             T["disc_mep"]: "mep",
                             T["disc_acc"]: "accessibility",
                             T["disc_conf"]: "conflict"}
                    _opts_f = list(_fopt.keys())
                    _flt_label = st.pills(
                        "filter", options=_opts_f, selection_mode="single",
                        default=_opts_f[0], label_visibility="collapsed",
                        key="find_flt_pills") or _opts_f[0]
                    _fid = _fopt[_flt_label]

                    _is_conflict_tab = (_fid == "conflict")
                    _findings = []
                    _missing_findings = []
                    if not _is_conflict_tab:
                        if _fid == "all":
                            _raw_findings = _all_issues
                        else:
                            _raw_findings = [i for i in _all_issues if i.get("type") == _fid]
                        # 拆分真实违规和 Missing
                        _findings = [i for i in _raw_findings
                                     if i.get("severity") in ("High", "Medium", "Low", "Critical", "Predictive")]
                        _missing_findings = [i for i in _raw_findings if i.get("severity") == "Missing"]

                    # 视角切换（仅非冲突 tab）
                    _view_mode = "rule"
                    if not _is_conflict_tab and _findings:
                        _vopt = {
                            T.get("view_by_rule", "按规则聚合"): "rule",
                            T.get("view_by_floor", "按楼层聚合"): "floor",
                            T.get("view_by_location", "按位置聚合"): "location",
                            T.get("view_list", "原始逐条"): "list",
                        }
                        _opts_v = list(_vopt.keys())
                        _vlabel = st.pills(
                            "view", options=_opts_v, selection_mode="single",
                            default=_opts_v[0], label_visibility="collapsed",
                            key="iss_view_pills") or _opts_v[0]
                        _view_mode = _vopt[_vlabel]

                    # 3D 反向联动：点击构件 → 高亮对应房间的问题
                    _room_gids = _room_element_gids(st.session_state.get("data_version", 0), bdata)
                    _clicked_gid = st.session_state.get("3d_clicked_gid", "")
                    _highlight_room = None
                    if _clicked_gid:
                        _gid_room = _build_gid_room_map(bdata)
                        _highlight_room = _gid_room.get(_clicked_gid)
                        if _highlight_room:
                            st.caption(f"🎯 3D 选中：{_highlight_room}（点击空白处取消）")

                    # 问题列表
                    if not _is_conflict_tab:
                        if _findings:
                            if _view_mode == "list":
                                _render_folded_issue_cards(
                                    _findings, _room_gids, _highlight_room,
                                    _build_gid_bbox_map(bdata), _room_hull_meta(bdata))
                            else:
                                _gb = "room" if _view_mode == "location" else _view_mode
                                _cards = engine.aggregate_issues(_findings, group_by=_gb)
                                _render_aggregated_cards(
                                    _cards, _room_gids,
                                    _build_gid_bbox_map(bdata), _room_hull_meta(bdata),
                                    key_prefix="real")
                        else:
                            st.info("当前筛选条件下无审查问题")

                        # 数据缺失（Missing）独立区域
                        if _missing_findings:
                            _m_cards = engine.aggregate_issues(_missing_findings, group_by="rule")
                            st.markdown(
                                f'<div style="margin:18px 0 6px;font-weight:700;font-size:13.5px;'
                                f'color:#64748b;">⚪ {T.get("missing_section", "数据缺失（无法判定）")}'
                                f' · {len(_m_cards)} 类规则 · 影响 {len(_missing_findings)} 处</div>',
                                unsafe_allow_html=True)
                            st.caption(T.get("missing_hint",
                                             "这些规则因模型缺少对应字段无法判定，不是违规。补齐字段后将自动启用。"))
                            _render_aggregated_cards(
                                _m_cards, _room_gids,
                                _build_gid_bbox_map(bdata), _room_hull_meta(bdata),
                                key_prefix="miss")

                    # 冲突子区（非冲突 tab 下显示在底部；冲突 tab 下作为主内容）
                    if conflicts and _is_conflict_tab:
                        _render_conflict_section(conflicts)
                    elif conflicts and not _is_conflict_tab:
                        _render_conflict_section(conflicts, compact=True)
                    elif not conflicts and _is_conflict_tab:
                        st.info("当前无冲突问题")


        with _rtab_plan:
            with st.container(height=1008, border=False):
                    floor_names = list(annotated_by_floor.keys())
                    if floor_names:
                        _sidx = st.radio(
                            T["floor_sel"], options=range(len(floor_names)),
                            format_func=lambda i: floor_names[i], index=0, horizontal=True,
                            label_visibility="collapsed", key="rs_floor")
                        _fn = floor_names[_sidx]
                        _floor_data = floors[_sidx] if _sidx < len(floors) else None

                        _vtab1, _vtab2 = st.tabs([
                            T.get("view_tab_static", "📐 标注图"),
                            T.get("view_tab_interactive", "🖱️ 交互查看"),
                        ])
                        with _vtab1:
                            st.markdown(f'<div style="font-weight:700;font-size:13px;color:{C["blue"]};margin-bottom:6px;">{_fn} — {T["view_top_t"]}</div>', unsafe_allow_html=True)
                            with st.container(border=True):
                                st.image(annotated_by_floor[_fn], width="stretch")
                            st.caption(T["before_cap"])
                            _ba = io.BytesIO()
                            annotated_by_floor[_fn].save(_ba, format="PNG")
                            st.download_button(T["dl_annotated"], data=_ba.getvalue(),
                                               file_name=f"review_{_safe_filename(_fn)}.png",
                                               mime="image/png", width="stretch")
                            _bc = io.BytesIO()
                            correction_by_floor[_fn].save(_bc, format="PNG")
                            st.download_button(T["dl_correction"], data=_bc.getvalue(),
                                               file_name=f"correction_{_safe_filename(_fn)}.png",
                                               mime="image/png", width="stretch")

                        with _vtab2:
                            _floor_data = floor_by_name.get(_fn)
                            _rooms = _floor_data.get("rooms", []) if _floor_data else []
                            _plan_els = _floor_data.get("plan_elements", []) if _floor_data else []
                            if _rooms or _plan_els:
                                _floor_issues = [i for i in (civil_r + eee_r + mep_r + structural_r + acc_r)
                                                 if i.get("floor_id") == (_floor_data.get("floor_id") if _floor_data else "")
                                                 or i.get("floor_name") == _fn]
                                try:
                                    _fig = build_image_overlay_plan(_rooms, _plan_els, _fn, issues=_floor_issues)
                                    _sel = st.plotly_chart(
                                        _fig, width="stretch",
                                        on_select="rerun", key=f"plan_{_sidx}",
                                        selection_mode=["points"],
                                    )
                                    _sel_id = None
                                    if _sel and hasattr(_sel, "selection"):
                                        for _pt in getattr(_sel.selection, "points", []) or []:
                                            _cd = getattr(_pt, "customdata", None)
                                            if _cd:
                                                _sel_id = _cd if isinstance(_cd, str) else str(_cd)
                                                break
                                    if _sel_id:
                                        _render_element_detail(_sel_id, _floor_data, all_issues, bdata)
                                    else:
                                        st.caption(T.get("viewer_hint", "💡 悬停查看信息，点击构件查看详情"))
                                except Exception as _e:
                                    st.error(f"交互图加载失败：{_e}")
                                    st.image(annotated_by_floor[_fn], width="stretch", caption="(已降级为静态图)")
                            else:
                                st.info(T.get("viewer_no_data", "无平面图数据"))

    with _tb2:
        _layout = st.radio(T["view_layout"], [T["layout_split"], T["layout_full"]],
                           horizontal=True, key="view_layout",
                           label_visibility="collapsed")
        if _layout == T["layout_full"]:
            _render_viewer()
            _render_issues()
        else:
            _c1, _c2 = st.columns([2, 1], gap="medium")
            with _c1:
                _render_viewer()
            with _c2:
                _render_issues()

    with _tb3:
        # Structural quantities by material (台阶3 · 工程量)
        _has_qty = any((f.get("structure") or {}).get("qty_by_type") for f in bdata.get("floors", []))
        if _has_qty:
            with st.expander(f"🏗️ {T['qty_title']}", expanded=True):
                _vol_total = 0.0
                for _f in bdata.get("floors", []):
                    _st = _f.get("structure") or {}
                    _qt = _st.get("qty_by_type") or {}
                    _mv = _st.get("material_volumes") or {}
                    if not _qt:
                        continue
                    _by_type = "　·　".join(
                        f'{_t} {v["count"]}{T["qty_pcs"]}/{v["volume_m3"]}m³' for _t, v in _qt.items())
                    _by_mat = "　·　".join(
                        f'{T["mat_unknown"] if k == "unknown" else k}: {v} m³' for k, v in _mv.items()) or "—"
                    _vol_total += _st.get("structural_volume_m3", 0) or 0
                    st.markdown(f'<div style="font-size:13px;color:{C["muted"]};margin:6px 0;">'
                                f'<b>{_floor_label(_f.get("floor_name", _f.get("floor_id", "")))}</b> '
                                f'（{T["qty_vol"]} {_st.get("structural_volume_m3", 0)} m³）<br>'
                                f'　{T["qty_by_type"]}：{_by_type}<br>　{T["qty_by_mat"]}：{_by_mat}</div>',
                                unsafe_allow_html=True)
                st.markdown(f'<div style="font-size:13px;font-weight:600;color:{C["text"]};margin-top:6px;">'
                            f'{T["qty_total"]}：{round(_vol_total, 1)} m³</div>', unsafe_allow_html=True)

        # Coarse MEP-vs-structure clash candidates (bbox pre-check, 台阶③)
        _clashes = st.session_state.get("clash_candidates", [])
        if _clashes:
            with st.expander(f"🧱 {T['clash_title']}（{len(_clashes)}）", expanded=False):
                st.markdown(f'<div style="font-size:12px;color:{C["muted"]};margin-bottom:6px;">{T["clash_h"]}</div>',
                            unsafe_allow_html=True)
                for _ci, _c in enumerate(_clashes):
                    _fl = _floor_label(_c.get("floor_name", ""))
                    _mark = T["clash_confirmed"] if _c.get("confirmed") else T["clash_candidate"]
                    _col = C["red"] if _c.get("confirmed") else C["muted"]
                    st.markdown(f'<div style="font-size:13px;color:{_col};margin:3px 0;">'
                                f'{_mark} <b>{_c["mep"]}</b> {T["clash_penetrates"]} <b>{_c["vs"]}</b>'
                                f'（{_c["type"]} · {T["clash_depth"]} {_c["depth"]}m · {_fl}）</div>',
                                unsafe_allow_html=True)
                    _ccmd = _clash_target_cmd(_c)
                    if _ccmd:
                        def _gc(_c2=_ccmd):
                            st.session_state["3d_cmd"] = json.dumps(_c2, ensure_ascii=False)
                        st.button(T["btn_locate_pipe_struct"],
                                  key=f"clash3d_{_ci}", on_click=_gc)

        # Rules that exist but could not run because the model lacks their field
        _cov = st.session_state.get("coverage_findings", [])
        if _cov:
            with st.expander(f"📋 {T['coverage_title']}（{len(_cov)}）", expanded=True):
                st.markdown(f'<div style="font-size:12px;color:{C["muted"]};margin-bottom:8px;">{T["coverage_hint"]}</div>',
                            unsafe_allow_html=True)
                _cov_tl = {"civil": T["disc_civil"], "eee": T["disc_eee"], "building": T["disc_bld"],
                           "structural": T["disc_str"], "mep": T["disc_mep"], "accessibility": T["disc_acc"]}
                for _c in _cov:
                    _d = _cov_tl.get(_c.get("type", ""), _c.get("type", ""))
                    st.markdown(
                        f'<div style="font-size:12.5px;color:{C["muted"]};padding:3px 0;border-bottom:1px dashed #eee;">'
                        f'<span style="color:{C["text"]};font-weight:600;">{_c["title"]}</span>'
                        f' <span class="tag tag-disc-civil">{_d}</span>'
                        f' <span style="font-family:monospace;font-size:12px;color:{C["silver"]};">{_c.get("code_ref","")}</span><br>'
                        f'{_c["description"]}</div>',
                        unsafe_allow_html=True,
                    )

        if predictive_ranking:
            st.markdown(_sec_head(T["predictive_ranking_title"], C["purple"]), unsafe_allow_html=True)
            st.caption(T["predictive_hint"])
            st.caption(T["predictive_local_note"])
            _regime = (predictive_monitor or {}).get("regime")
            if _regime == "inspection":
                st.caption(f'🟣 {T["predictive_regime_inspection"]}')
            elif _regime == "sensor":
                st.caption(f'🟣 {T["predictive_regime_sensor"]}')
            _top = predictive_ranking[:20]
            st.dataframe(
                pd.DataFrame({
                    T["predictive_col_rank"]: [r["rank"] for r in _top],
                    T["predictive_col_location"]: [r["location"] for r in _top],
                    T["predictive_col_floor"]: [r.get("floor_name") for r in _top],
                    T["predictive_col_prob"]: [r["p_fail_cycle"] for r in _top],
                    T["predictive_col_median"]: [r.get("median_failure_year") for r in _top],
                }), hide_index=True, height=260, use_container_width=True)

    with _tb4:
        st.markdown(_sec_head(T["export_t"], C["text"]), unsafe_allow_html=True)

        dc3, dc4 = st.columns(2)
        with dc3:
            report_html = generate_report(annotated_by_floor, all_issues, civil_r, eee_r, building_r, structural_r, mep_r, conflicts, STD_META,
                                          predictive_r=predictive_r, predictive_ranking=predictive_ranking,
                                          predictive_monitor=predictive_monitor,
                                          accessibility_r=acc_r)
            st.download_button(T["dl_report"], data=report_html, file_name="archcheck_report.html", mime="text/html", width="stretch")
            import openpyxl
            _tlm = {"civil": T["disc_civil"], "eee": T["disc_eee"], "building": T["disc_bld"],
                    "structural": T["disc_str"], "mep": T["disc_mep"], "conflict": T["disc_conf"]}
            _wb = openpyxl.Workbook()
            _ws = _wb.active
            _ws.title = "Review"
            _ws.append([T["col_rule"], T["col_title"], T["s_disc"], T["col_sev"],
                        T["col_floor"], T["loc"], T["ref"], T["col_status"], T["review_evid"]])
            for _iss in all_issues:
                _ws.append([_xlsx_safe(_iss.get("rule_id", "")),
                            _xlsx_safe(_iss.get("title", "")),
                            _tlm.get(_iss.get("type", ""), _iss.get("type", "")),
                            _xlsx_safe(_iss.get("severity", "")),
                            _xlsx_safe(_iss.get("floor_name", "")),
                            _xlsx_safe(_iss.get("location", "")),
                            _xlsx_safe(_iss.get("code_ref", "")),
                            _xlsx_safe(_iss.get("review_status", "")),
                            _xlsx_safe((_iss.get("review_evidence", "") or "")[:120])])
            _ssheet = _wb.create_sheet(T["excel_summary_sheet"], 0)
            _ssheet.append([T["col_rule"], T["col_title"], T["col_sev"],
                            T["col_count"], T["report_distribution"]])
            for _c in engine.aggregate_issues(all_issues, group_by="rule"):
                _ssheet.append([_xlsx_safe(_c["rule_id"]), _xlsx_safe(_c["title"]),
                                _xlsx_safe(_c["severity"]), _c["count"],
                                _xlsx_safe(" · ".join(f"{fl}×{n}"
                                                      for fl, n in _c["by_floor"].items()))])
            _xb = io.BytesIO()
            _wb.save(_xb)
            st.download_button(T["dl_excel"], data=_xb.getvalue(), file_name="archcheck_results.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch")
        with dc4:
            if st.button(T["new_review"], width="stretch"):
                goto("upload")
                st.session_state.uploaded_image = None
                st.session_state.civil_results = []
                st.session_state.eee_results = []
                st.session_state.building_results = []
                st.session_state.structural_results = []
                st.session_state.mep_results = []
                st.session_state.conflicts = []
                st.session_state.all_issues = []
                st.rerun()
        # ---- ⑥ Reasoner — LLM narrative / coordination ----
        st.markdown(_sec_head(T["sec_narrative"], C["green"]), unsafe_allow_html=True)
        ai_exp = st.expander(f"🤖 {T['ai_report_t']}")
        with ai_exp:
            if not llm.available():
                st.info(T["ai_unavailable"])
            else:
                if st.button(T["ai_generate_btn"], key="ai_gen"):
                    with st.spinner("DeepSeek..."):
                        try:
                            st.session_state.ai_report = llm.generate_review_narrative(
                                civil_r, eee_r, building_r, conflicts, STD_META, LANG)
                            st.session_state.ai_coord = llm.coordinate_conflicts(
                                conflicts, STD_META, LANG)
                            st.session_state.ai_error = None
                        except Exception as ex:
                            st.session_state.ai_report = None
                            st.session_state.ai_coord = None
                            st.session_state.ai_error = str(ex)
                if st.session_state.get("ai_report"):
                    st.markdown(st.session_state["ai_report"])
                    if st.session_state.get("ai_coord"):
                        st.markdown("---")
                        st.markdown(
                            f'<div style="font-size:15px;font-weight:700;color:{C["purple"]};margin-bottom:6px;">'
                            f'{T["ai_coord_t"]}</div>', unsafe_allow_html=True)
                        st.markdown(st.session_state["ai_coord"])
                elif st.session_state.get("ai_error"):
                    st.warning(f'{T["ai_fail_t"]}: {st.session_state["ai_error"]}')
                else:
                    st.caption(T["ai_report_hint"])

        # 直接对话：沿用本次审查的运行时会话（无需重新上传/贴链接）
        if PORTAL_URL and portal_health(PORTAL_URL):
            st.markdown('<hr class="aicher-divider">', unsafe_allow_html=True)
            _chat_sid = st.session_state.get("runtime_session_id")
            _msgs = st.session_state.setdefault("chat_messages", [])
            with st.container(border=True):
                st.markdown(
                    f'<div style="display:flex;align-items:center;gap:10px;margin:2px 0 10px;">'
                    f'<span style="font-size:20px;">💬</span>'
                    f'<span style="font-size:17px;font-weight:800;color:{C["text"]};">'
                    f'{T["chat_t"]}</span></div>',
                    unsafe_allow_html=True)
                for _m in _msgs:
                    with st.chat_message(_m["role"]):
                        st.markdown(_m["content"])
            if not _chat_sid:
                st.caption(T["chat_need_review"])
            else:
                _q = st.chat_input(T["chat_placeholder"], key="agent_chat_input")
                if _q:
                    _msgs.append({"role": "user", "content": _q})
                    with st.chat_message("user"):
                        st.markdown(_q)
                    with st.chat_message("assistant"):
                        with st.spinner(T["chat_thinking"]):
                            try:
                                _rt = portal_client.stream_agent_chat(
                                    _q, _chat_sid, language=LANG)
                                _ans = _rt.get("reply") or ""
                                if _rt.get("degraded"):
                                    _ans = T["chat_degraded"] + chr(10) + chr(10) + _ans
                            except Exception as _exc:
                                _ans = f'{T["chat_failed"]}: {_exc}'
                        st.markdown(_ans)
                    _msgs.append({"role": "assistant", "content": _ans})

# ---- REGULATION KNOWLEDGE BASE ----
elif st.session_state.page == "kb":
    _KB_ROOT = Path(__file__).resolve().parent / "data" / "rag_kb"

    @st.cache_data(show_spinner=False)
    def _kb_read(p: str) -> str:
        return Path(p).read_text(encoding="utf-8", errors="ignore")

    @st.cache_data(show_spinner=False, max_entries=4)
    def _kb_pdf(p: str) -> bytes:
        return Path(p).read_bytes()

    # 两套随平台分发的规范（只含免费全文；付费/仅索引的文档不上架）
    _KB_DOCS = [
        {"key": "gb55037", "std": "cn", "title": "建筑防火通用规范",
         "no": "GB 55037-2022", "auth": "住房和城乡建设部",
         "scope": "建筑防火设计要求：总平面布局、平面布置、防火分隔、安全疏散、消防设施等强制性通用条款",
         "rel": "CN_Mandatory/01_fire_protection/GB_55037-2022_建筑防火通用规范.txt",
         "pdf": "CN_Mandatory/01_fire_protection/GB_55037-2022_建筑防火通用规范.pdf"},
        {"key": "gb55036", "std": "cn", "title": "消防设施通用规范",
         "no": "GB 55036-2022", "auth": "住房和城乡建设部",
         "scope": "消防给水与灭火设施、防烟排烟、火灾自动报警等消防设施的系统性强制要求",
         "rel": None,
         "pdf": "CN_Mandatory/01_fire_protection/GB_55036-2022_消防设施通用规范.pdf"},
        {"key": "fc2023", "std": "sg", "title": "Fire Code 2023（消防规范）",
         "no": "SCDF Fire Code 2023", "auth": "Singapore Civil Defence Force",
         "scope": "Means of escape, structural fire precautions, site planning, electrical supplies, firefighting systems, smoke control, emergency lighting (11 chapters)",
         "rel": "SG_Free/02_fire_safety/Fire_Code_2023.txt"},
        {"key": "fca1993", "std": "sg", "title": "Fire Safety Act 1993",
         "no": "Fire Safety Act 1993", "auth": "SCDF / MHA",
         "scope": "Statutory framework for fire-safety duties, submissions and enforcement",
         "rel": "SG_Free/02_fire_safety/Fire_Safety_Act_1993.txt"},
        {"key": "bca1989", "std": "sg", "title": "Building Control Act 1989",
         "no": "Building Control Act 1989", "auth": "BCA",
         "scope": "Statutory framework for building plan submissions, permits and enforcement",
         "rel": "SG_Free/01_building_control/Building_Control_Act_1989.txt"},
        {"key": "sust2008", "std": "sg", "title": "Environmental Sustainability Regs 2008",
         "no": "BCA Reg. S199-2008", "auth": "BCA",
         "scope": "Building energy-efficiency requirements",
         "rel": "SG_Free/04_sustainability/Building_Control_Environmental_Sustainability_Regs_2008.txt"},
        {"key": "build2011", "std": "sg", "title": "Buildability & Productivity Regs 2011",
         "no": "BCA Reg. S199-2011", "auth": "BCA",
         "scope": "Buildability and productivity requirements",
         "rel": "SG_Free/05_buildability/Building_Control_Buildability_Productivity_Regs_2011.txt"},
    ]
    for _d in _KB_DOCS:
        _d["path"] = _KB_ROOT / _d["rel"] if _d.get("rel") else None
        _d["pdf_path"] = _KB_ROOT / _d["pdf"] if _d.get("pdf") else None
    _DOC_BY_FILE = {d["path"].name: d["title"] for d in _KB_DOCS if d["path"]}

    @st.cache_data(show_spinner=False)
    def _kb_rule_counts():
        return {sid: sum(len(v) for k, v in engine.load_standard(sid).items()
                         if k != "meta" and isinstance(v, list))
                for sid in ("cn", "sg")}

    @st.cache_data(show_spinner=False)
    def _kb_refs(sid):
        """规则库 code_ref 统计：{规范编号: 引用次数}（降序）。"""
        cnt = {}
        for f in (_KB_ROOT.parent / "standards" / sid).glob("*_rules.json"):
            data = json.loads(f.read_text(encoding="utf-8"))
            rules = data.get("rules", data) if isinstance(data, dict) else data
            for r in rules:
                ref = (r.get("code_ref") or "").strip()
                if ref:
                    cnt[ref] = cnt.get(ref, 0) + 1
        return dict(sorted(cnt.items(), key=lambda kv: -kv[1]))

    _PAGE_RE = re.compile(r"(?m)^\s*=+\s*第\s*(\d+)\s*页.*=+\s*$")
    _HEAD_RE = re.compile(r"^(Clause\s+\d|Chapter\s+\d|第[一二三四五六七八九十百\d]+[章节条款]|附表|附录)")

    def _kb_sections(text):
        """把规范全文切成可导航章节。

        SG Fire Code：按 `CLAUSE X.Y TITLE` 小节切分（65 节，按章分组）；
        OCR 文档：按页；其余小法规/文书法案：按固定段落。
        统一返回 [{label, chapter, ch_title, text}]。
        """
        text = re.sub(r"(?m)^# OCR of .*$\n?", "", text.replace("\r\n", "\n"))
        cl = list(re.finditer(r"(?m)^CLAUSE\s+(\d+)\.(\d+)\s+([^\n]{2,90})$", text))
        if len(cl) >= 8:
            titles = {}
            for m in re.finditer(r"(?m)^Chapter\s+(\d+)\s*-\s*(.+?)\s*$", text):
                titles.setdefault(int(m.group(1)), m.group(2))
            out = []
            for i, m in enumerate(cl):
                out.append({
                    "label": f'CLAUSE {m.group(1)}.{m.group(2)} · {m.group(3).strip()}',
                    "chapter": int(m.group(1)),
                    "ch_title": titles.get(int(m.group(1)), f"Chapter {m.group(1)}"),
                    "text": text[m.end(): cl[i + 1].start() if i + 1 < len(cl) else len(text)],
                })
            return out
        marks = list(_PAGE_RE.finditer(text))
        if len(marks) >= 3:
            return [{"label": f"第 {m.group(1)} 页", "chapter": None, "ch_title": None,
                     "text": text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)]}
                    for i, m in enumerate(marks)]
        clean = " ".join(text.split())
        return [{"label": f"第 {i // 1800 + 1} 段", "chapter": None, "ch_title": None,
                 "text": clean[i:i + 1800]}
                for i in range(0, len(clean), 1800)]

    def _kb_paragraphs(block):
        paras, buf = [], ""
        for ln in block.split("\n"):
            s = ln.strip()
            if not s:
                if buf:
                    paras.append(buf)
                    buf = ""
                continue
            if _HEAD_RE.match(s) and buf:
                paras.append(buf)
                buf = ""
            buf += s
            if s.endswith(("。", "；", "！", "？", ".")):
                paras.append(buf)
                buf = ""
        if buf:
            paras.append(buf)
        return paras

    def _kb_html(paras, tokens=()):
        out = []
        for p in paras:
            esc = html.escape(p)
            for tk in tokens:
                if tk:
                    esc = esc.replace(html.escape(tk),
                                      f'<mark style="background:{C["orange"]}30;padding:0 2px;">'
                                      f'{html.escape(tk)}</mark>')
            head = _HEAD_RE.match(p) and len(p) < 60
            if head:
                out.append(f'<div style="font-size:15.5px;font-weight:700;color:{C["blue"]};'
                           f'margin:16px 0 6px;">{esc}</div>')
            else:
                out.append(f'<p style="font-size:15px;line-height:1.95;color:#333a41;'
                           f'margin:0 0 10px;">{esc}</p>')
        return (f'<div style="background:#fff;border:1px solid {C["border"]};border-radius:8px;'
                f'padding:20px 26px;max-height:620px;overflow-y:auto;">'
                + "".join(out) + "</div>")

    # ---- header ----------------------------------------------------------
    st.markdown(f'<div class="aicher-label" style="margin-bottom:8px;">{T["kb_label"]}</div>',
                unsafe_allow_html=True)
    st.markdown(f'<div style="font-size:42px;font-weight:800;color:{C["text"]};line-height:1.2;">'
                f'{T["kb_title"]}</div>', unsafe_allow_html=True)

    _rc = _kb_rule_counts()

    # ---- 两套规范 · 收录构成 ---------------------------------------------
    st.markdown(_sec_head(T["kb_sys_t"], C["purple"]), unsafe_allow_html=True)
    _sc1, _sc2 = st.columns(2)
    with _sc1:
        _cn_docs = [d for d in _KB_DOCS if d["std"] == "cn"]
        _cn_refs = _kb_refs("cn")
        st.markdown(
            f'<div style="background:#fff;border:1px solid {C["border"]};border-radius:8px;'
            f'padding:16px 20px;border-top:3px solid {C["red"]};">'
            f'<div style="font-size:18px;font-weight:800;color:{C["text"]};">'
            f'🇨🇳 {T["kb_std_cn"]}</div>'
            f'<div style="display:flex;gap:18px;flex-wrap:wrap;margin-top:10px;font-size:13.5px;'
            f'color:{C["text"]};font-weight:600;">'
            f'<span>规则 {_rc.get("cn", 0)} 条</span>'
            f'<span>{T["kb_cover_dom"]} 6 类</span>'
            f'<span>{T["kb_rule_refs"]} {len(_cn_refs)} 部</span></div>'
            f'<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:10px;">'
            + "".join(f'<span style="font-size:12px;font-weight:600;background:{C["red"]}10;'
                      f'color:{C["red"]};padding:2px 8px;border-radius:8px;">{r}</span>'
                      for r in list(_cn_refs)[:6])
            + (f'<span style="font-size:12px;color:{C["silver"]};">…</span>' if len(_cn_refs) > 6 else "")
            + f'</div></div>',
            unsafe_allow_html=True)
    with _sc2:
        _sg_docs = [d for d in _KB_DOCS if d["std"] == "sg"]
        _sg_refs = _kb_refs("sg")
        st.markdown(
            f'<div style="background:#fff;border:1px solid {C["border"]};border-radius:8px;'
            f'padding:16px 20px;border-top:3px solid {C["blue"]};">'
            f'<div style="font-size:18px;font-weight:800;color:{C["text"]};">'
            f'🇸🇬 {T["kb_std_sg"]}</div>'
            f'<div style="display:flex;gap:18px;flex-wrap:wrap;margin-top:10px;font-size:13.5px;'
            f'color:{C["text"]};font-weight:600;">'
            f'<span>规则 {_rc.get("sg", 0)} 条</span>'
            f'<span>{T["kb_cover_dom"]} 6 类</span>'
            f'<span>{T["kb_rule_refs"]} {len(_sg_refs)} 部</span></div>'
            f'<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:10px;">'
            + "".join(f'<span style="font-size:12px;font-weight:600;background:{C["blue"]}10;'
                      f'color:{C["blue"]};padding:2px 8px;border-radius:8px;">{r}</span>'
                      for r in list(_sg_refs)[:6])
            + (f'<span style="font-size:12px;color:{C["silver"]};">…</span>' if len(_sg_refs) > 6 else "")
            + f'</div></div>',
            unsafe_allow_html=True)

    # ---- RAG retrieval demo ---------------------------------------------
    st.markdown(_sec_head(T["kb_rag_t"], C["blue"]), unsafe_allow_html=True)
    st.caption(T["kb_rag_pipe"])
    _q1, _q2 = st.columns([5, 1])
    with _q1:
        _kb_q = st.text_input(T["kb_rag_t"], placeholder=T["kb_rag_ph"],
                              label_visibility="collapsed", key="kb_rag_q")
    with _q2:
        _kb_go = st.button(T["kb_rag_btn"], type="primary", width="stretch",
                           key="kb_rag_go")
    if _kb_go and _kb_q.strip():
        st.session_state["kb_rag_res"] = _retrieve_evidence(_kb_q.strip(), 5)
        st.session_state["kb_rag_last"] = _kb_q.strip()
    _kb_res = st.session_state.get("kb_rag_res")
    if _kb_res:
        _toks = [t for t in st.session_state.get("kb_rag_last", "").split() if len(t) >= 2]
        st.markdown(f'<div style="font-size:13.5px;color:{C["silver"]};margin:2px 0 8px;">'
                    f'{T["kb_rag_hit"].format(n=len(_kb_res))}</div>', unsafe_allow_html=True)
        for _ev in _kb_res:
            _doc_title = _DOC_BY_FILE.get(_ev.get("doc", ""), _ev.get("doc", "?"))
            _snip = html.escape(str(_ev.get("text", "")))
            for _t in _toks:
                _snip = _snip.replace(html.escape(_t),
                                      f'<mark style="background:{C["orange"]}30;padding:0 2px;">'
                                      f'{html.escape(_t)}</mark>')
            st.markdown(
                f'<div style="background:#fff;border:1px solid {C["border"]};'
                f'border-left:3px solid {C["blue"]};border-radius:6px;padding:12px 16px;margin-bottom:8px;">'
                f'<div style="display:flex;justify-content:space-between;gap:10px;">'
                f'<span style="font-size:14px;font-weight:700;color:{C["blue"]};">📜 {_doc_title}</span>'
                f'<span style="font-family:monospace;font-size:12px;color:{C["silver"]};">'
                f'score {float(_ev.get("score", 0)):.2f}</span></div>'
                f'<div style="font-size:14px;color:#3d454d;line-height:1.75;margin-top:6px;">{_snip}</div>'
                f'</div>', unsafe_allow_html=True)
    elif _kb_res is not None:
        st.info(T["kb_rag_none"])

    # ---- knowledge-base categories --------------------------------------
    st.markdown(_sec_head(T["kb_cat_t"], C["orange"]), unsafe_allow_html=True)
    st.caption(T["kb_cat_hint"])

    _fc_doc = next(d for d in _KB_DOCS if d["key"] == "fc2023")
    _fc_secs = _kb_sections(_kb_read(str(_fc_doc["path"])))
    _fc_chs = {}
    for _srec in _fc_secs:
        if _srec.get("chapter") is not None:
            _fc_chs.setdefault(_srec["chapter"], {"title": _srec["ch_title"],
                                                 "clauses": []})["clauses"].append(_srec)

    _cn_rules = []
    for _rf in sorted((_KB_ROOT.parent / "standards" / "cn").glob("*_rules.json")):
        _disc = _rf.name.split("_")[0]
        _data = json.loads(_rf.read_text(encoding="utf-8"))
        for _r in (_data.get("rules", _data) if isinstance(_data, dict) else _data):
            _r["_disc"] = _disc
            _cn_rules.append(_r)

    @st.cache_data(show_spinner=False)
    def _rule_evid(q: str):
        return _retrieve_evidence(q, 1)

    _cats = [
        (T["kb_dom_1"], "civil", [2, 3, 6]),
        (T["kb_dom_2"], "building", [1, 10]),
        (T["kb_dom_3"], "eee", [5, 8]),
        (T["kb_dom_4"], "structural", [3]),
        (T["kb_dom_5"], "mep", [6, 7]),
        (T["kb_dom_6"], "accessibility", [2, 9]),
    ]
    _SEV_COL = {"High": C["red"], "Medium": C["orange"], "Low": C["silver"]}
    for _name, _disc, _chs in _cats:
        _rs = [r for r in _cn_rules if r["_disc"] == _disc]
        if not _rs:
            continue
        _cl_n = sum(len(_fc_chs.get(c, {}).get("clauses", [])) for c in _chs)
        _ch_txt = " + ".join(f"Ch{c}" for c in _chs)
        with st.expander(f'{_name} · 🇨🇳 {T["kb_rules_n"].format(n=len(_rs))}'
                         f' ｜ 🇸🇬 {_ch_txt}（{T["kb_clause_n"].format(n=_cl_n)}）'):
            _lc, _rc2 = st.columns([3, 1])
            with _lc:
                for _r in _rs:
                    _cond = (f'{_r.get("field", "")} {_r.get("operator", "")} '
                             f'{_r.get("threshold", "")}{_r.get("unit", "")}')
                    _sev = _r.get("severity", "")
                    _sev_col = _SEV_COL.get(_sev, C["silver"])
                    _ev = _rule_evid(f'{_r.get("name", "")} {_r.get("code_ref", "")}')
                    _ev_html = ""
                    if _ev:
                        _e0 = _ev[0]
                        _doc_t = _DOC_BY_FILE.get(_e0.get("doc", ""), _e0.get("doc", ""))
                        _ev_html = (
                            f'<div style="font-size:12px;color:{C["silver"]};margin-top:4px;'
                            f'line-height:1.6;">📜 {T["kb_rule_evid"]}：'
                            f'{html.escape(str(_e0.get("text", ""))[:84])}… '
                            f'<span style="font-family:monospace;">[{html.escape(_doc_t)}]</span></div>')
                    st.markdown(
                        f'<div style="background:#fff;border:1px solid {C["border"]};'
                        f'border-radius:6px;padding:10px 14px;margin-bottom:6px;">'
                        f'<div style="display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;">'
                        f'<span style="font-weight:700;font-size:14px;color:{C["text"]};">'
                        f'{_r.get("name", "")}</span>'
                        f'<span style="font-family:monospace;font-size:12px;color:{C["blue"]};'
                        f'background:{C["blue"]}0F;padding:1px 8px;border-radius:4px;">'
                        f'{html.escape(_cond)}</span>'
                        f'<span style="font-size:11.5px;font-weight:700;color:{_sev_col};'
                        f'background:{_sev_col}14;padding:1px 8px;border-radius:8px;">{_sev}</span>'
                        f'<span style="font-size:11.5px;color:{C["silver"]};margin-left:auto;">'
                        f'📋 {_r.get("code_ref", "")}</span></div>{_ev_html}</div>',
                        unsafe_allow_html=True)
            with _rc2:
                st.markdown(
                    f'<div style="font-size:12.5px;color:{C["silver"]};margin-bottom:6px;">'
                    f'{T["kb_sg_chapter_side"]}</div>', unsafe_allow_html=True)
                for _c in _chs:
                    _rec = _fc_chs.get(_c)
                    if _rec:
                        st.markdown(
                            f'<div style="font-size:12.5px;color:{C["muted"]};'
                            f'background:{C["blue"]}08;border-left:2px solid {C["blue"]}60;'
                            f'padding:4px 8px;margin-bottom:4px;line-height:1.5;">'
                            f'<b>Ch{_c}</b> {html.escape(_rec["title"])}'
                            f'<span style="color:{C["silver"]};"> · '
                            f'{T["kb_clause_n"].format(n=len(_rec["clauses"]))}</span></div>',
                            unsafe_allow_html=True)

    # ---- documents: full text on demand + PDF ---------------------------
    st.markdown(_sec_head(T["kb_docs_sec"], C["blue"]), unsafe_allow_html=True)

    def _kb_doc_card(_doc):
        _has_txt = bool(_doc["path"] and _doc["path"].exists())
        st.markdown(
            f'<div style="background:#fff;border:1px solid {C["border"]};border-radius:8px;'
            f'padding:12px 16px;margin:8px 0 6px;">'
            f'<div style="display:flex;gap:16px;flex-wrap:wrap;align-items:baseline;">'
            f'<span style="font-size:15.5px;font-weight:700;color:{C["text"]};">{_doc["title"]}</span>'
            f'<span style="font-family:monospace;font-size:12.5px;color:{C["blue"]};">{_doc["no"]}</span>'
            + (f'<span style="font-size:12px;font-weight:700;color:{C["green"]};">'
               f'✓ {T["kb_full_avail"]}</span>' if _has_txt else "")
            + f'</div>'
            f'<div style="font-size:12.5px;color:{C["silver"]};margin-top:4px;">'
            f'{_doc["auth"]}</div></div>',
            unsafe_allow_html=True)

    def _kb_doc_pdf(_doc):
        _pdf = _doc["pdf_path"]
        if _pdf and _pdf.exists():
            _sz = _pdf.stat().st_size / 1048576
            if _sz <= 30:
                st.download_button(T["kb_dl_pdf"], data=_kb_pdf(str(_pdf)),
                                   file_name=_pdf.name, mime="application/pdf",
                                   key=f"kbdl_{_doc['key']}")
            else:
                st.caption(T["kb_dl_big"].format(mb=int(_sz)))

    def _kb_reader(_doc):
        _text = _kb_read(str(_doc["path"]))
        _sections = _kb_sections(_text)
        _has_ch = bool(_sections) and _sections[0].get("chapter")
        with st.container(border=True, key=f"kb_nav_{_doc['key']}"):
            _c1, _c2 = st.columns([3, 2])
            with _c1:
                st.markdown(
                    f'<div style="font-size:13.5px;font-weight:700;color:{C["blue"]};'
                    f'margin:0 0 4px;">{T["kb_nav_t"]}</div>', unsafe_allow_html=True)
                if _has_ch:
                    _chs = sorted({s["chapter"] for s in _sections})
                    _ch = st.selectbox(
                        T["kb_ch_t"], options=_chs,
                        format_func=lambda c, _s=_sections: f'Chapter {c} · ' + next(
                            (_x["ch_title"] for _x in _s if _x["chapter"] == c), ""),
                        key=f"kb_ch_{_doc['key']}", label_visibility="collapsed")
                    _subs = [i for i, s in enumerate(_sections) if s["chapter"] == _ch]
                    _sec = st.selectbox(
                        T["kb_jump_t"], options=_subs,
                        format_func=lambda i, _s=_sections: _s[i]["label"],
                        key=f"kb_sec_{_doc['key']}", label_visibility="collapsed")
                else:
                    _sec = st.selectbox(
                        T["kb_jump_t"], options=list(range(len(_sections))),
                        format_func=lambda i, _s=_sections: _s[i]["label"],
                        key=f"kb_sec_{_doc['key']}", label_visibility="collapsed")
            with _c2:
                st.markdown(
                    f'<div style="font-size:13.5px;font-weight:700;color:{C["orange"]};'
                    f'margin:0 0 4px;">{T["kb_find_t"]}</div>', unsafe_allow_html=True)
                _f1, _f2 = st.columns([3, 1])
                with _f1:
                    _find_q = st.text_input(T["kb_find_ph"], placeholder=T["kb_find_ph"],
                                            label_visibility="collapsed",
                                            key=f"kb_find_{_doc['key']}")
                with _f2:
                    _find_go = st.button(T["kb_find_btn"], type="primary", width="stretch",
                                         key=f"kb_find_go_{_doc['key']}")
        if _find_go and _find_q.strip():
            _toks2 = [t for t in _find_q.replace("，", " ").split() if len(t) >= 2]
            _hits = []
            for _rec in _sections:
                for _pp in _kb_paragraphs(_rec["text"]):
                    if any(t in _pp for t in _toks2):
                        _hits.append((_rec["label"], _pp))
            if _hits:
                st.markdown(
                    f'<div style="font-size:13.5px;color:{C["silver"]};margin:2px 0 8px;">'
                    f'{T["kb_find_hits"].format(n=len(_hits))} · '
                    f'{" / ".join(sorted({h[0] for h in _hits})[:3])}</div>',
                    unsafe_allow_html=True)
                st.markdown(_kb_html([p for _, p in _hits[:40]], tokens=_toks2),
                            unsafe_allow_html=True)
            else:
                st.info(T["kb_find_none"])
        else:
            _body = _sections[_sec]["text"] if _sections else ""
            _paras = _kb_paragraphs(_body)
            _shown = _paras[:80]
            st.markdown(_kb_html(_shown), unsafe_allow_html=True)
            if len(_paras) > len(_shown):
                st.caption(T["kb_paras_more"].format(n=len(_shown)))

    # 左右两个页签：中国文档直接展示；新加坡 5 部收成一个大类
    _doc_tabs = st.tabs([T["kb_std_cn"], T["kb_std_sg"]])
    with _doc_tabs[0]:
        for _doc in [d for d in _KB_DOCS if d["std"] == "cn"]:
            _kb_doc_card(_doc)
            _kb_doc_pdf(_doc)
            if _doc["path"] and _doc["path"].exists():
                with st.expander(T["kb_open_full"], expanded=False):
                    _kb_reader(_doc)
            else:
                st.caption(T["kb_pdf_only"])
    with _doc_tabs[1]:
        _sg_all = [d for d in _KB_DOCS if d["std"] == "sg"]
        with st.expander(f'🇸🇬 Fire Code 2023 及配套法规 · {len(_sg_all)} 部文档',
                         expanded=False):
            _pick = st.selectbox(
                T["kb_doc_t"], options=[d["key"] for d in _sg_all],
                format_func=lambda k, _d=_sg_all: next(
                    f'{d["title"]} · {d["no"]}' for d in _d if d["key"] == k),
                key="kb_sg_pick")
            _doc = next(d for d in _sg_all if d["key"] == _pick)
            _kb_doc_card(_doc)
            _kb_doc_pdf(_doc)
            if _doc["path"] and _doc["path"].exists():
                _kb_reader(_doc)
            else:
                st.caption(T["kb_pdf_only"])

# ---- ARCHITECTURE PAGE ----
elif st.session_state.page == "architecture":
    arch_header = "ARCHCHECK · 架构" if LANG == "zh" else "ARCHCHECK · ARCHITECTURE"
    st.markdown(f'<div class="aicher-label" style="margin-bottom:8px;">{arch_header}</div>', unsafe_allow_html=True)
    st.markdown(f'<div style="font-size:42px;font-weight:800;color:{C["text"]};line-height:1.2;">{T["arch_title"]}</div>', unsafe_allow_html=True)
    st.markdown(f'<div style="font-size:15.5px;color:{C["muted"]};margin:8px 0 4px;">{T["arch_sub"]}</div>', unsafe_allow_html=True)

    # ---- runtime topology -------------------------------------------------
    st.markdown(_sec_head(T["arch_topology_t"], C["blue"]), unsafe_allow_html=True)
    _t_node = ('display:flex;flex-direction:column;align-items:center;justify-content:center;'
               'padding:20px 34px;border-radius:10px;font-size:17px;font-weight:700;gap:4px;'
               'min-width:230px;')
    st.markdown(
        f'<div style="display:flex;align-items:center;justify-content:center;gap:26px;'
        f'flex-wrap:wrap;margin:8px 0 10px;">'
        f'<div style="{_t_node}background:{C["blue"]}12;color:{C["blue"]};border:1px solid {C["blue"]}30;">'
        f'{T["role_supervisor"]}<span style="font-weight:400;font-size:14px;">ReAct · 7 工具</span></div>'
        f'<span style="color:{C["silver"]};font-size:26px;">→</span>'
        f'<div style="{_t_node}background:{C["text"]}06;color:{C["text"]};border:1px solid {C["text"]}18;'
        f'min-width:490px;">'
        f'{T["role_fire"]} · {T["role_eee"]} · {T["role_mep"]} · {T["role_struct"]}'
        f'<span style="font-weight:400;font-size:14px;">并行 · 无工具 · 白名单过滤</span></div>'
        f'<span style="color:{C["silver"]};font-size:24px;">→</span>'
        f'<div style="{_t_node}background:{C["purple"]}12;color:{C["purple"]};border:1px solid {C["purple"]}30;">'
        f'{T["role_reviewer"]}<span style="font-weight:400;font-size:14px;">冲突 · 人工复核 · 证据缺口</span></div>'
        f'</div>'
        f'<div style="display:flex;flex-direction:column;align-items:center;gap:6px;margin:0 0 10px;">'
        f'<span style="color:{C["silver"]};font-size:16px;">▼</span>'
        f'<div style="{_t_node}background:{C["orange"]}12;color:{C["orange"]};'
        f'border:1px solid {C["orange"]}30;font-size:16px;min-width:430px;">'
        f'{T["role_engine"]}<span style="font-weight:400;font-size:14px;">'
        f'102 条规则 · 8 类算子 · 唯一判定源</span></div></div>',
        unsafe_allow_html=True)

    # ---- Huawei Cloud deployment -------------------------------------------
    st.markdown(_sec_head(T["arch_deploy_t"], C["red"]), unsafe_allow_html=True)
    st.markdown(f'<div style="font-size:14px;color:{C["muted"]};margin:-4px 0 12px;">'
                f'{T["arch_deploy_sub"]}</div>', unsafe_allow_html=True)

    _res = [
        (T["arch_res_1_t"], T["arch_res_1_d"]),
        (T["arch_res_2_t"], T["arch_res_2_d"]),
        (T["arch_res_3_t"], T["arch_res_3_d"]),
        (T["arch_res_4_t"], T["arch_res_4_d"]),
    ]
    _res_html = "".join(
        f'<div style="background:#fff;border:1px solid {C["border"]};border-radius:8px;'
        f'padding:14px 16px;">'
        f'<div style="font-size:15px;font-weight:700;color:{C["text"]};">{_t}</div>'
        f'<div style="font-size:12.5px;color:{C["muted"]};margin-top:4px;line-height:1.55;">'
        f'{_d}</div></div>'
        for _t, _d in _res)
    st.markdown(f'<div style="font-size:13px;font-weight:700;color:{C["silver"]};margin:2px 0 6px;">'
                f'{T["arch_res_t"]}</div>', unsafe_allow_html=True)
    st.markdown(f'<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:12px;'
                f'margin-bottom:14px;">{_res_html}</div>', unsafe_allow_html=True)

    _steps = [T["arch_step_1"], T["arch_step_2"], T["arch_step_3"],
              T["arch_step_4"], T["arch_step_5"]]
    _rows = []
    for _i, _s in enumerate(_steps):
        _bt = "none" if _i == 0 else f'1px solid {C["border"]}'
        _rows.append(
            f'<div style="display:flex;gap:12px;align-items:flex-start;padding:10px 0;'
            f'border-top:{_bt};">'
            f'<span style="flex:none;width:22px;height:22px;border-radius:50%;'
            f'background:{C["text"]};color:#fff;font-size:12px;font-weight:700;'
            f'display:flex;align-items:center;justify-content:center;">{_i + 1}</span>'
            f'<span style="font-size:14px;color:{C["text"]};line-height:1.6;">{_s}</span></div>')
    st.markdown(f'<div style="font-size:13px;font-weight:700;color:{C["silver"]};margin:2px 0 2px;">'
                f'{T["arch_step_t"]}</div>', unsafe_allow_html=True)
    st.markdown(f'<div style="background:#fff;border:1px solid {C["border"]};border-radius:8px;'
                f'padding:8px 18px;">{"".join(_rows)}</div>', unsafe_allow_html=True)
    st.markdown(f'<div style="margin:10px 0 4px;background:{C["blue"]}08;'
                f'border:1px solid {C["blue"]}25;border-radius:8px;padding:10px 14px;'
                f'font-size:13px;color:{C["muted"]};">{T["arch_deploy_verify"]}</div>',
                unsafe_allow_html=True)

    # ---- role roster (matches the deployed multi-agent wiring) ------------
    st.markdown(_sec_head(T["roster_t"], C["orange"]), unsafe_allow_html=True)
    st.markdown(
        f'<div style="display:flex;align-items:flex-start;gap:10px;background:{C["blue"]}0D;'
        f'border:1px solid {C["blue"]}30;border-radius:8px;padding:10px 14px;margin:-2px 0 12px;">'
        f'<span style="flex:none;font-size:12px;font-weight:700;color:#fff;background:{C["blue"]};'
        f'padding:2px 8px;border-radius:4px;margin-top:1px;">{"实际部署" if LANG == "zh" else "LIVE"}</span>'
        f'<span style="font-size:14px;color:{C["muted"]};line-height:1.6;">{T["roster_note"]}</span></div>',
        unsafe_allow_html=True)
    _roster = [
        (C["blue"], T["role_supervisor"], T["roster_sup_d"], "ReAct · function calling"),
        (C["red"], T["role_fire"], T["roster_fire_d"], "analyse_domains"),
        (C["orange"], T["role_eee"], T["roster_eee_d"], "analyse_domains"),
        (C["purple"], T["role_mep"], T["roster_mep_d"], "analyse_domains"),
        (C["green"], T["role_struct"], T["roster_struct_d"], "analyse_domains"),
        (C["silver"], T["role_reviewer"], T["roster_review_d"], "consult_reviewer"),
        (C["text"], T["role_engine"], T["roster_engine_d"], "core/engine.py · 102"),
    ]
    _rows = []
    for _color, _name, _duty, _tool in _roster:
        _rows.append(
            f'<div style="display:grid;grid-template-columns:190px 1fr 230px;gap:16px;align-items:center;'
            f'padding:12px 18px;border-top:1px solid {C["border"]};">'
            f'<div style="display:flex;align-items:center;gap:10px;font-size:16px;font-weight:700;'
            f'color:{C["text"]};">'
            f'<span style="width:10px;height:10px;border-radius:50%;background:{_color};"></span>'
            f'{_name}</div>'
            f'<div style="font-size:14.5px;color:{C["muted"]};line-height:1.5;">{_duty}</div>'
            f'<div style="text-align:right;font-family:monospace;font-size:12.5px;color:{_color};">'
            f'{_tool}</div></div>')
    st.markdown(
        f'<div style="background:#fff;border:1px solid {C["border"]};border-radius:8px;'
        f'overflow:hidden;margin-top:4px;">' + "".join(_rows) + '</div>',
        unsafe_allow_html=True)

    # ---- review pipeline ---------------------------------------------------
    st.markdown(_sec_head(T["pipeline_t"], C["blue"]), unsafe_allow_html=True)
    f1, f2, f3, f4, f5 = st.columns([2, 0.3, 2, 0.3, 2])
    with f1:
        st.markdown(f'<div class="flow-node" style="background:{C["blue"]}12;color:{C["blue"]};border:1px solid {C["blue"]}30;">{T["arch_p1"]}<br><span style="font-weight:400;font-size:13px;">{T["arch_p1s"]}</span></div>', unsafe_allow_html=True)
    with f2:
        st.markdown(f'<div style="font-size:28px;color:{C["silver"]};text-align:center;padding-top:8px;">→</div>', unsafe_allow_html=True)
    with f3:
        st.markdown(f'<div class="flow-node" style="background:{C["text"]}08;color:{C["text"]};border:1px solid {C["text"]}20;">{T["arch_p2"]}<br><span style="font-weight:400;font-size:13px;">{T["arch_p2s"]}</span></div>', unsafe_allow_html=True)
    with f4:
        st.markdown(f'<div style="font-size:28px;color:{C["silver"]};text-align:center;padding-top:8px;">→</div>', unsafe_allow_html=True)
    with f5:
        st.markdown(f'<div class="flow-node" style="background:{C["green"]}12;color:{C["green"]};border:1px solid {C["green"]}30;">{T["arch_p3"]}<br><span style="font-weight:400;font-size:13px;">{T["arch_p3s"]}</span></div>', unsafe_allow_html=True)

    # ---- standards coverage ------------------------------------------------
    st.markdown(_sec_head(T["std_t"], C["text"]), unsafe_allow_html=True)
    sc1, sc2 = st.columns(2)
    with sc1:
        st.markdown(f'<div class="aicher-card">'
                    f'<div style="font-weight:700;font-size:18px;">🇨🇳 {T["arch_std_cn_t"]}</div>'
                    f'<div style="font-size:14.5px;color:{C["muted"]};margin-top:8px;line-height:1.7;'
                    f'white-space:pre-line;">{T["arch_std_cn_d"]}</div></div>',
                    unsafe_allow_html=True)
    with sc2:
        st.markdown(f'<div class="aicher-card">'
                    f'<div style="font-weight:700;font-size:18px;">🇸🇬 {T["arch_std_sg_t"]}</div>'
                    f'<div style="font-size:14.5px;color:{C["muted"]};margin-top:8px;line-height:1.7;'
                    f'white-space:pre-line;">{T["arch_std_sg_d"]}</div></div>',
                    unsafe_allow_html=True)

    # ---- technology base (compact chips) -----------------------------------
    st.markdown(_sec_head(T["techbase_t"], C["silver"]), unsafe_allow_html=True)
    _techs = [
        ("🐍", "Python 3.10", "运行时基础" if LANG == "zh" else "Runtime"),
        ("📊", "Streamlit", "平台前端" if LANG == "zh" else "Platform UI"),
        ("🏗", "ifcopenshell", "IFC 解析" if LANG == "zh" else "IFC parsing"),
        ("📋", "JSON 规则引擎", "102 条规则" if LANG == "zh" else "102 rules"),
        ("🧠", "DeepSeek API", "LLM 推理" if LANG == "zh" else "LLM inference"),
        ("🤖", "AgentArts Runtime", "智能体运行时" if LANG == "zh" else "Agent runtime"),
        ("🗄", "OBS", "模型与产物存储" if LANG == "zh" else "Model & artifacts"),
        ("📦", "SWR", "镜像仓库" if LANG == "zh" else "Image registry"),
    ]
    _tcards = "".join(
        f'<div class="tech-card" style="text-align:left;">'
        f'<div style="font-size:30px;margin-bottom:8px;">{icon}</div>'
        f'<div style="font-weight:700;font-size:16px;color:{C["text"]};">{name}</div>'
        f'<div style="font-size:13.5px;color:{C["silver"]};margin-top:4px;">{sub}</div></div>'
        for icon, name, sub in _techs)
    st.markdown(
        f'<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:6px 0 6px;">'
        f'{_tcards}</div>', unsafe_allow_html=True)

    st.markdown('<hr class="aicher-divider">', unsafe_allow_html=True)
    if st.button(T["back_upload_arch"], width="stretch"):
        goto("upload")
        st.rerun()
