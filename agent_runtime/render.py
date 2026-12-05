"""Per-floor annotated plans and the HTML report, reusing core.drawing/report."""
from pathlib import Path
from typing import Dict, Tuple

from core import i18n
from core.drawing import (annotate_image, annotate_room_plan, generate_sample_image,
                          render_room_plan)
from core.report import generate_report

from . import config


def annotate_floors(bdata: dict, results: dict) -> Tuple[Dict[str, object], bool]:
    """Mirror app.py's per-floor image generation.

    Returns ``(images_by_floor, truncated)``; floors without rooms fall back to
    the sample plan, exactly like the Streamlit results page.
    """
    floors = bdata.get("floors", []) or []
    plan_floors = [f for f in floors if f.get("rooms")]
    if plan_floors:
        floors = plan_floors
    truncated = len(floors) > config.MAX_RENDER_FLOORS
    floors = floors[: config.MAX_RENDER_FLOORS]

    images: Dict[str, object] = {}
    for index, floor in enumerate(floors):
        fid = floor.get("floor_id", "")
        fname = i18n._floor_label(floor.get("floor_name", fid))
        if fname in images:
            fname = f"{fname} ({index + 1})"
        issues = [i for i in results.get("civil_results", []) if i.get("floor_id") == fid]
        issues += [i for i in results.get("eee_results", []) if i.get("floor_id") == fid]
        rooms = floor.get("rooms", []) or []
        if rooms:
            base, room_map = render_room_plan(rooms, fname, floor.get("plan_elements"))
            images[fname] = annotate_room_plan(base, issues, room_map)
        else:
            base = generate_sample_image(fname, variant=index)
            images[fname] = annotate_image(base, issues)
    return images, truncated


def build_report(bdata: dict, results: dict, std_meta: dict,
                 images: Dict[str, object]) -> str:
    return generate_report(
        images,
        results.get("all_issues", []),
        results.get("civil_results", []),
        results.get("eee_results", []),
        results.get("building_results", []),
        results.get("structural_results", []),
        results.get("mep_results", []),
        results.get("conflicts", []),
        std_meta,
        predictive_r=results.get("predictive_results"),
        predictive_ranking=results.get("predictive_ranking"),
        predictive_monitor=results.get("predictive_monitor"),
        accessibility_r=results.get("accessibility_results"),
    )


def save_artifacts(workdir: Path, images: Dict[str, object], report_html: str) -> None:
    out = workdir / "artifacts"
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.html").write_text(report_html, encoding="utf-8")
    for name, img in images.items():
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
        img.save(out / f"plan_{safe}.png", format="PNG")
