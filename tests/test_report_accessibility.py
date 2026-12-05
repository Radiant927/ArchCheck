"""HTML report must include accessibility findings and count them in totals."""
from core import i18n
from core.report import generate_report

STD = {"flag": "CN", "name": "GB"}

ACC = [{"severity": "Medium", "title": "无障碍坡道检查",
        "description": "入口缺少无障碍坡道", "location": "Lobby",
        "code_ref": "GB 50763", "floor_name": "F1"}]


def _make(acc):
    return generate_report({}, acc, [], [], [], [], [], [], STD,
                           accessibility_r=acc)


def test_accessibility_section_present():
    i18n.set_language("zh")
    html = _make(ACC)
    assert "无障碍问题" in html
    assert "无障碍坡道检查" in html


def test_accessibility_total_included():
    i18n.set_language("zh")
    html = _make(ACC)
    # headline total (first stat card) must count the accessibility finding
    assert '<div class="val">1</div><div class="lbl">' in html


def test_no_accessibility_message_when_empty():
    i18n.set_language("zh")
    html = _make([])
    assert "未发现无障碍问题" in html
