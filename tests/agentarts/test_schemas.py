from agent_runtime.schemas import AgentRequest


def test_extracts_url_from_message():
    req = AgentRequest.from_payload({
        "message": "请审查 https://bucket.obs.cn-southwest-2.myhuaweicloud.com/a.ifc?x=1 。",
        "standard": "CN",
        "language": "EN",
    })
    assert req.ifc_url == "https://bucket.obs.cn-southwest-2.myhuaweicloud.com/a.ifc?x=1"
    assert req.standard == "cn"
    assert req.language == "en"


def test_rejects_invalid_standard_and_language():
    req = AgentRequest.from_payload({"standard": "us", "language": "fr"})
    assert req.standard == "sg"
    assert req.language is None


def test_direct_ifc_url_wins():
    req = AgentRequest.from_payload({
        "message": "审查 https://a.example/x.ifc",
        "ifc_url": "https://bucket.obs.cn-southwest-2.myhuaweicloud.com/b.ifc",
    })
    assert req.ifc_url.endswith("b.ifc")


def test_action_fallback():
    assert AgentRequest.from_payload({"action": "bogus"}).action == "auto"
    assert AgentRequest.from_payload({"action": "status"}).action == "status"
