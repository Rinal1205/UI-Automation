from uiauto.core.config import load_config
from uiauto.core.models import ComponentType as T
from uiauto.explorer.detection.detectors import classify
from uiauto.explorer.session import url_pattern


def node(tag, **kw):
    n = {"tag": tag, "attrs": kw.pop("attrs", {}), "type": kw.pop("type", None), "role": kw.pop("role", None),
         "implicit_role": kw.pop("implicit_role", None), "interactive_reason": kw.pop("reason", "native")}
    n.update(kw)
    return n


def test_native_controls():
    assert classify(node("input", type="email")).type == T.TEXT_INPUT
    assert classify(node("input", type="checkbox")).type == T.CHECKBOX
    assert classify(node("select")).type == T.DROPDOWN
    assert classify(node("a", attrs={"href": "/x"}, implicit_role="link")).type == T.LINK
    assert classify(node("button")).type == T.BUTTON
    assert classify(node("input", type="date")).type == T.DATE_PICKER


def test_aria_overrides_tag():
    assert classify(node("a", attrs={"href": "#"}, role="button")).type == T.BUTTON
    assert classify(node("button", role="switch")).type == T.SWITCH
    assert classify(node("button", role="tab")).type == T.TAB
    assert classify(node("div", role="combobox", reason="aria-role")).type == T.DROPDOWN


def test_disclosure_button_is_accordion():
    n = node("button", implicit_role="button", expanded=False, attrs={"aria-controls": "x"})
    assert classify(n).type == T.ACCORDION


def test_clickable_fallback_is_low_confidence():
    c = classify(node("div", reason="pointer-cursor", attrs={"class": "card"}))
    assert c.type == T.CLICKABLE and c.confidence < 0.7
    c = classify(node("div", reason="pointer-cursor", attrs={"class": "btn primary"}))
    assert c.type == T.BUTTON and c.confidence < 0.7


def test_url_pattern():
    assert url_pattern("https://a.com/orders/12345/items") == "/orders/{id}/items"


def test_config_override(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("browser:\n  headless: false\nauth:\n  idp_domains: [sso.example.com]\n")
    cfg = load_config(p)
    assert cfg.browser.headless is False and cfg.auth.idp_domains == ["sso.example.com"]
    assert cfg.browser.channel == "chrome"
