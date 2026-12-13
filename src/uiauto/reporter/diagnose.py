"""Why did a test fail? Plain-language reasons and what to try, from the error text. Pure and rule-based.

The reasons are suggestions read from the error (Playwright's own "call log" says a lot: whether the element was
found, whether it was disabled, hidden or covered by something). They are ranked by how well the evidence supports
them and never claim certainty. Nothing here talks to a network or a model.

    diagnose(cause, message, detail) -> {headline, category, failed_at, facts, reasons: [{likelihood, reason, tries}]}
    error_type(text)                 -> the type string a recorded run stores (locator:..., assertion, navigation, ...)
    redact(text)                     -> text with secret values removed
"""
from __future__ import annotations

import os
import re

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SECRET_NAME = re.compile(r"(pass(word|wd)?|secret|token|api[_-]?key|credential|private[_-]?key)", re.I)
_ENVIRON_DUMP = re.compile(r"^\s*(?:E\s+)?\w*\s*=?\s*environ\(\{.*$", re.M)
MAX_LOG = 12_000


# ---------------------------------------------------------------------------------------------------------------
def redact(text: str, env: dict[str, str] | None = None) -> str:
    """Remove ANSI codes, process-environment dumps and the value of any secret-looking environment variable."""
    out = _ANSI.sub("", text or "")
    out = _ENVIRON_DUMP.sub("(environment variables hidden)", out)
    for name, value in (os.environ if env is None else env).items():
        if value and len(value) >= 6 and _SECRET_NAME.search(name):
            out = out.replace(value, "••••")
    return out


def _clip(s: str, n: int = 140) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------------------------------------------------------
# reading a locator the way a person would say it
_ROLE = re.compile(r'get_by_role\("([^"]+)"(?:,\s*name=(?:re\.compile\()?[\'"](.*?)[\'"])?')
_ONE = re.compile(r'get_by_(label|placeholder|text|alt_text|title|test_id)\((?:re\.compile\()?[\'"](.*?)[\'"]')
_CSS = re.compile(r'locator\("(.*?)"\)')


def describe(expr: str | None) -> str:
    """get_by_role("button", name="Save") -> the "Save" button. For a chain, the last call is the one described."""
    if not expr:
        return "the element"
    e = expr.strip()
    found = [(m.start(), "role", m.group(1), m.group(2)) for m in _ROLE.finditer(e)]
    found += [(m.start(), m.group(1), m.group(2), None) for m in _ONE.finditer(e)]
    if not found:
        c = _CSS.findall(e)
        return f"the element {_clip(c[-1], 60)!r}" if c else _clip(e, 70)
    _, kind, a, b = max(found)
    if kind == "role":
        return f'the "{_clip(b, 60)}" {a}' if b else f"a {a}"
    return {"label": f'the "{_clip(a, 60)}" field', "placeholder": f'the field with placeholder "{_clip(a, 60)}"',
            "text": f'the text "{_clip(a, 60)}"', "alt_text": f'the image "{_clip(a, 60)}"', "title": f'the element titled "{_clip(a, 60)}"',
            "test_id": f"the element with test id {_clip(a, 40)!r}"}[kind]


def _plain_pattern(x: str | None) -> str | None:
    """re.compile('^http://a\\.b/x') -> http://a.b/x : the pattern as a person would read it."""
    if not x:
        return x
    m = re.match(r"re\.compile\((['\"])(.*)\1\)$", x)
    inner = m.group(2) if m else x
    inner = re.sub(r"\\+(\W)", r"\1", inner)                               # drop the escaping backslashes
    return inner.lstrip("^")


# ---------------------------------------------------------------------------------------------------------------
NET = {
    "ERR_NAME_NOT_RESOLVED": ("The address could not be found (the host name did not resolve)", [
        ("most likely", "The host name is misspelled, or it belongs to a different environment than the one you are running against.",
         ["Check BASE_URL (or the address in the recording) for typos.", "Open the same address in your own browser."]),
        ("possible", "The machine running the test is not on the network or VPN that can see this name.", ["Connect to the VPN or office network and run again."]),
        ("possible", "A DNS or internet outage.", ["Try again in a few minutes."])]),
    "ERR_CONNECTION_REFUSED": ("Nothing is listening at that address", [
        ("most likely", "The application is not running, or is on a different port or environment.", ["Start the application, or fix the port or address."]),
        ("possible", "The server is restarting or deploying.", ["Wait a minute and run again."])]),
    "ERR_CONNECTION_TIMED_OUT": ("The server did not answer in time", [
        ("most likely", "The address is unreachable from this machine: a firewall, VPN or network block.", ["Check you can open the address in a browser from this machine."]),
        ("possible", "The server is overloaded or down.", ["Try again later, or check the server's health."])]),
    "ERR_CONNECTION_RESET": ("The connection was dropped by the server", [
        ("most likely", "The server or a proxy/firewall closed the connection.", ["Check server logs, proxy and firewall rules."]),
        ("possible", "The server crashed or restarted while the page was loading.", ["Run again."])]),
    "ERR_INTERNET_DISCONNECTED": ("There is no internet connection", [
        ("most likely", "The machine running the test is offline.", ["Reconnect and run again."])]),
    "ERR_TOO_MANY_REDIRECTS": ("The page keeps redirecting and never loads", [
        ("most likely", "A redirect loop, often caused by a login or cookie/session problem or a wrong HTTP/HTTPS address.", ["Try the address by hand and watch where it goes.", "Check whether a sign-in is required."])]),
    "ERR_UNSAFE_PORT": ("The browser refuses to use that port", [
        ("most likely", "Browsers block a list of ports for safety, and the address uses one of them.", ["Use a different port."])]),
    "ERR_ABORTED": ("The navigation was interrupted", [
        ("most likely", "Another navigation or redirect started before the page finished loading.", ["Add a wait or check for the final page address."]),
        ("possible", "The address is a file download rather than a page.", [])]),
}
_CERT = ("The browser does not trust the site's security certificate", [
    ("most likely", "The certificate is self-signed, expired, or issued for a different name (common on test environments).", ["Fix the certificate, or use a trusted one on the test environment."]),
    ("possible", "The machine's clock is wrong.", ["Check the date and time on this machine."])])


def _build(headline: str, category: str, reasons: list, facts: list | None = None) -> dict:
    return {"headline": headline, "category": category, "failed_at": None, "facts": facts or [],
            "reasons": [{"likelihood": l, "reason": r, "tries": t} for l, r, t in reasons][:5]}


def _signals(text: str) -> dict:
    s: dict = {}
    m = re.search(r"Timeout (\d+)ms exceeded", text)
    s["timeout_ms"] = int(m.group(1)) if m else None
    m = re.search(r"(?:Locator|Page|Frame|ElementHandle|FrameLocator)\.(\w+):", text)
    s["action"] = m.group(1) if m else None
    m = re.search(r"-\s+waiting for (.+?)\s*$", text, re.M)
    s["target"] = m.group(1).strip() if m else None
    m = re.search(r"locator resolved to (<.+?>)", text)
    s["resolved"] = m.group(1) if m else None
    m = re.search(r"(<[^\n]*?>)[^\n]*? intercepts pointer events", text)
    s["covering"] = m.group(1) if m else None
    s["not_enabled"] = "element is not enabled" in text
    s["not_visible"] = "element is not visible" in text
    s["not_stable"] = "element is not stable" in text
    s["detached"] = bool(re.search(r"not attached to the DOM|element was detached", text))
    s["options"] = "did not find some options" in text
    m = re.search(r"strict mode violation: (.+?) resolved to (\d+) elements", text)
    s["strict"] = (m.group(1), int(m.group(2))) if m else None
    m = re.search(r"net::(ERR_[A-Z_]+)(?: at (\S+))?", text)
    s["net"] = (m.group(1), m.group(2)) if m else None
    m = re.search(r'Expect "(to_\w+)"', text) or re.search(r"\b(to_have_url|to_have_title|to_have_value|to_be_checked|to_contain_text|to_have_text)\b", text)
    s["matcher"] = m.group(1) if m else None
    m = re.search(r"expected to be '(.*?)'\s*$", text, re.M) or re.search(r"expected to (?:have|contain) (?:text |Value |value )?'(.*?)'", text)
    s["expected"] = _plain_pattern(m.group(1)) if m else None
    m = re.search(r"Actual value: (.*?)(?:\n\s*Call log:|\Z)", text, re.S)
    s["actual"] = " ".join(m.group(1).split()) if m else None
    m = re.search(r"KeyError: '([A-Z][A-Z0-9_]+)'", text) or re.search(r"Set the ([A-Z][A-Z0-9_]+) environment variable", text)
    s["env_var"] = m.group(1) if m else None
    s["closed"] = bool(re.search(r"(Target page, context or browser has been closed|Browser has been closed|browser has disconnected)", text))
    s["no_browser"] = bool(re.search(r"Executable doesn't exist|playwright install", text))
    s["frame"] = bool(re.search(r"content_frame|frame_locator|iframe", s["target"] or ""))
    m = re.search(r"^Failed at: (.+)$", text, re.M)
    s["failed_at"] = m.group(1).strip() if m else None
    return s


def _facts(*pairs: tuple[str, str | None]) -> list:
    return [{"label": k, "value": _clip(v, 300)} for k, v in pairs if v]


# ---------------------------------------------------------------------------------------------------------------
def _rule_environment(s: dict, text: str):
    if s["no_browser"]:
        return _build("The browser needed to run the test is not installed", "environment", [
            ("most likely", "Playwright's browsers have not been downloaded on this machine.", ["Run:  playwright install chromium", "Or install Google Chrome."])])
    if s["env_var"]:
        v = s["env_var"]
        pw = bool(re.search(r"pass", v, re.I))
        return _build(f"The environment variable {v} is not set", "auth" if pw else "data", [
            ("most likely", "The test reads " + ("the password" if pw else "a value") + " from this variable, and it is never saved in the test file.",
             [f"Set it in the terminal that starts the app, then restart the app: PowerShell  $env:{v}='...'   bash  export {v}=...", "Run the test again."])])
    if s["closed"]:
        return _build("The browser or page closed before the test finished", "environment", [
            ("most likely", "The browser window was closed by hand, or the browser crashed.", ["Run again without touching the browser window."]),
            ("possible", "The test ran longer than the time allowed and was stopped.", ["Run it again; if it repeats, find the slow step."]),
            ("possible", "The machine ran out of memory.", ["Close other programs and try again."])])
    return None


def _rule_network(s: dict, text: str):
    if not s["net"]:
        return None
    code, url = s["net"]
    if code.startswith(("ERR_CERT", "ERR_SSL")):
        h, r = _CERT
    elif code in NET:
        h, r = NET[code]
    else:
        h, r = f"The browser could not load the page ({code})", [
            ("most likely", "A network, proxy or security setting stopped the page loading.", ["Open the address in a normal browser and compare."])]
    return _build(h, "navigation", r, _facts(("Address", url), ("Browser error", code)))


def _rule_strict(s: dict, text: str):
    if not s["strict"]:
        return None
    loc, n = s["strict"]
    return _build(f"{n} elements match {describe(loc)}, so the test does not know which one to use", "locator", [
        ("most likely", "The page now has more than one matching element (for example a new list item, a duplicate button or a hidden copy).",
         ["Make the locator more specific: use the exact name, or scope it to a section of the page.", "Re-record the step."]),
        ("possible", "The wrong page or a different layout (a mobile or A/B variant) was loaded.", ["Check the screenshot."])],
        _facts(("Locator", _clip(loc, 200)), ("Matches", str(n))))


PAGE_ACTIONS = {"goto", "reload", "go_back", "go_forward", "wait_for_load_state", "wait_for_url"}


def _rule_blocked_action(s: dict, text: str):
    """The element was found but could not be used, or was never found."""
    if not (s["action"] and s["timeout_ms"] is not None) or s["action"] in PAGE_ACTIONS:
        return None
    who = describe(s["target"])
    act = {"click": "clicked", "dblclick": "double-clicked", "fill": "filled in", "press": "used", "select_option": "selected from", "check": "ticked", "uncheck": "unticked", "hover": "hovered"}.get(s["action"], "used")
    if s["covering"]:
        return _build(f"{who[0].upper() + who[1:]} could not be {act} because something is covering it", "assertion", [
            ("most likely", "A pop-up, cookie banner, loading overlay or menu is on top of it.", ["Add a step that closes the banner or waits for the overlay to go away.", "Check the screenshot to see what is on top."]),
            ("possible", "The page has not finished loading or animating.", ["Wait for the page to settle before this step."])],
            _facts(("Covered by", s["covering"]), ("Waited", f"{s['timeout_ms']} ms")))
    if s["not_enabled"]:
        return _build(f"{who[0].upper() + who[1:]} is disabled, so it could not be {act}", "assertion", [
            ("most likely", "A required earlier step was skipped or failed, so the page has not enabled it yet (for example a form that is incomplete).", ["Check that the earlier steps did what they should (see the screenshot)."]),
            ("possible", "The page is still loading or validating.", ["Wait until the element is enabled before this step."]),
            ("possible", "The application changed so this element is no longer usable at this point.", ["Compare with the application by hand."])],
            _facts(("Element", s["resolved"]), ("Waited", f"{s['timeout_ms']} ms")))
    if s["action"] == "select_option" and s["options"]:
        return _build(f"The option to select was not found in {who}", "assertion", [
            ("most likely", "The option's value or text changed, or the list loads its choices later.", ["Open the list by hand and compare the options.", "Update the value in Review cases."]),
            ("possible", "The list depends on an earlier choice that did not happen.", ["Check the earlier steps."])],
            _facts(("Element", s["resolved"])))
    if s["resolved"] and (s["not_visible"] or s["not_stable"] or s["detached"]):
        why = "hidden" if s["not_visible"] else ("still moving" if s["not_stable"] else "removed from the page while the test used it")
        return _build(f"{who[0].upper() + who[1:]} was found but is {why}", "assertion", [
            ("most likely", "It sits inside a collapsed menu, another tab, a closed section, or a layout that hides it at this window size." if s["not_visible"]
             else "The page re-rendered while the test was using the element.", ["Add a step that opens the menu, tab or section first." if s["not_visible"] else "Wait for the page to settle, then try again."]),
            ("possible", "The page has not finished loading.", ["Wait for the page to settle before this step."])],
            _facts(("Element", s["resolved"]), ("Waited", f"{s['timeout_ms']} ms")))
    if s["resolved"]:
        return _build(f"{who[0].upper() + who[1:]} was found but could not be {act} within {s['timeout_ms']} ms", "assertion", [
            ("most likely", "The page was still busy or the element was not ready for the action.", ["Run again; if it repeats, check the screenshot and the error details below."])],
            _facts(("Element", s["resolved"])))
    # never found
    if s["frame"]:
        return _build(f"The embedded frame holding {who} was not found", "locator", [
            ("most likely", "The frame did not load in time, or its title or address changed.", ["Check the frame still exists on the page, and whether it needs more time to load."]),
            ("possible", "A different page was loaded, so there is no such frame.", ["Check the screenshot."]),
            ("possible", "The frame comes from another site that blocks automated browsers.", ["Open the page by hand to see whether it loads."])],
            _facts(("Locator", _clip(s["target"], 220)), ("Waited", f"{s['timeout_ms']} ms")))
    return _build(f"Could not find {who} on the page", "locator", [
        ("most likely", "The page has changed: the text, name or position of that element is different now.", ["Look at the screenshot and compare it with the recording.", "Re-record the step, or update it in Review cases."]),
        ("possible", "A different page was loaded than the one that was recorded (a redirect, sign-in, cookie wall, regional or A/B variant).", ["Check the screenshot, and the page address in the checks above."]),
        ("possible", "The element exists but is hidden right now (a collapsed menu, another tab, or a smaller window layout). Role-based locators ignore hidden elements.", ["Add a step that opens the menu or tab first."]),
        ("possible", "The element appears only after something slow loads, or depends on data that is not there now (search results, items, an account state).", ["Check the data the page needs.", "Wait for that content in an earlier step."]),
        ("possible", "A public site may be showing a CAPTCHA or bot-check page to automated browsers.", ["Open the page by hand from this machine to see what it shows."])],
        _facts(("Looked for", _clip(s["target"], 220)), ("Waited", f"{s['timeout_ms']} ms")))


def _rule_expect(s: dict, text: str):
    m = s["matcher"]
    if not m and "Page URL expected" in text:
        m = "to_have_url"
    if not m and "Page title expected" in text:
        m = "to_have_title"
    if not m:
        return None
    exp, act = s["expected"], s["actual"]
    f = _facts(("Expected", exp), ("Actual", act))
    if m == "to_have_url":
        return _build("The page address is not what the test expected", "assertion", [
            ("most likely", "The page redirected somewhere else (sign-in, a regional or language page, an error page) or the application's address scheme changed.", ["Open the screenshot and read the address it ended on."]),
            ("possible", "The address differs only by host: the test is running against a different environment than the one recorded.", ["Check BASE_URL."]),
            ("possible", "The previous step did not navigate (it failed quietly or the page was slow).", ["Check the previous step in the screenshot."]),
            ("possible", "The address contains something that changes every time (an id, a date, a token).", ["Edit the expected address in Review cases to match only the stable part."])], f)
    if m == "to_have_title":
        return _build("The page title is not what the test expected", "assertion", [
            ("most likely", "The page title changed (a redesign, a new product name, or a dynamic title).", ["Update the expected title in Review cases."]),
            ("possible", "A different page loaded than the one recorded.", ["Check the screenshot."])], f)
    if m == "to_have_value":
        return _build("A field does not hold the expected value", "assertion", [
            ("most likely", "The page formatted, masked or changed what was typed (for example spacing in a phone number, upper case, trimming).", ["Compare the typed and shown values."]),
            ("possible", "The field was re-rendered and lost the typed text, or something else filled it.", ["Check the earlier steps and the screenshot."]),
            ("possible", "The expected value in the test is out of date.", ["Update it in Review cases."])], f)
    if m in ("to_contain_text", "to_have_text"):
        return _build("The text the test looks for is not on the page", "assertion", [
            ("most likely", "The wording on the page changed, or it contains something that changes every time (a date, a price, a count).", ["Update the expected text in Review cases, or use a stable part of it."]),
            ("possible", "The page had not finished loading, or an earlier step did not do what it should.", ["Check the screenshot to see what the page showed."]),
            ("possible", "The text is shown in another frame or only after an action.", ["Check where the text appears on the page."])], f)
    if m == "to_be_checked":
        return _build("The box is not in the expected checked state", "assertion", [
            ("most likely", "The click that should tick or untick it did not take effect, or the page toggled it back.", ["Check the earlier step in the screenshot."]),
            ("possible", "The expected state in the test is out of date.", ["Update it in Review cases."])], f)
    return _build("A check on the page did not hold", "assertion", [
        ("most likely", "The page differs from what the test recorded.", ["Compare the screenshot with the expected result."])], f)


def _rule_page_timeout(s: dict, text: str):
    if s["timeout_ms"] is not None and re.search(r"Page\.(goto|wait_for_load_state|reload|go_back)|navigating to", text):
        return _build("The page took too long to load", "timeout", [
            ("most likely", "The site or network is slow right now.", ["Run again.", "Check whether the page loads quickly by hand."]),
            ("possible", "The page never reaches 'loaded' because of a long-running request (streaming, polling).", ["Ask the developers whether the page keeps a connection open."]),
            ("possible", "The address is blocked or very slow from this machine.", ["Open it in a browser here."])],
            _facts(("Waited", f"{s['timeout_ms']} ms")))
    if s["timeout_ms"] is not None:
        return _build(f"A step waited {s['timeout_ms']} ms and nothing happened", "timeout", [
            ("most likely", "The page was slower than the time allowed, or what the step waited for never appeared.", ["Check the screenshot, then run again."])])
    return None


_AUTOMATOR = [
    (r"locator matched no unique element|component_missing|not in locators\.json",
     ("The element was not found any more", "locator", [
         ("most likely", "The page was redesigned: that element's name, place or attributes changed.", ["Open the Healed locators tab to see whether a repair is proposed.", "Run the Explorer again so the test uses the new page."]),
         ("possible", "A different page was loaded.", ["Check the screenshot."])])),
    (r"assertions are never healed|assertion_not_healed",
     ("A check could not find its element, and checks are never repaired automatically", "locator", [
         ("most likely", "The element that was being checked is gone or changed, which may be a real problem in the application.", ["Look at the screenshot and decide: is the application wrong or is the test out of date?"])])),
    (r"expected a page matching|unexpected_page",
     ("The test is on a different page than it expected", "assertion", [
         ("most likely", "A redirect, sign-in or error page appeared instead of the expected page.", ["Check the screenshot and the address."]),
         ("possible", "The application's addresses changed.", ["Run the Explorer again."])])),
    (r"meaning_changed",
     ("The element that looks like the old one means something different now", "locator", [
         ("most likely", "A button or field was replaced by one with a different meaning (for example Save became Delete). The repair was refused on purpose.", ["Review the change and update the test by hand."])])),
    (r"type_changed",
     ("The element is now a different kind of control", "locator", [
         ("most likely", "For example a button became a link. The repair was refused on purpose.", ["Review the change and update the test."])])),
    (r"ambiguous_match",
     ("Two elements look equally like the one that was lost", "locator", [
         ("most likely", "The page now has similar elements and the test cannot tell which one is meant.", ["Update the test to name the right element."])])),
]


def _rule_automator(s: dict, text: str):
    for pat, (h, cat, r) in _AUTOMATOR:
        if re.search(pat, text):
            return _build(h, cat, r)
    return None


_FALLBACK = {
    "locator": ("An element the test needs was not found", [("most likely", "The page changed since the test was made.", ["Compare the screenshot with the recording.", "Re-record the step."])]),
    "assertion": ("A check did not hold", [("most likely", "The application behaves differently from what the test recorded.", ["Compare the screenshot with the expected result."])]),
    "timeout": ("The test waited too long", [("most likely", "The page or network was slow, or something never appeared.", ["Run again and check the screenshot."])]),
    "navigation": ("The page could not be reached", [("most likely", "The address is wrong or the application is down.", ["Open the address in a browser."])]),
    "auth": ("Signing in did not work", [("most likely", "The credentials are missing or wrong, or the account needs extra verification (MFA).", ["Check UIAUTO_USERNAME and UIAUTO_PASSWORD.", "Sign in by hand once with Run and watch."])]),
    "environment": ("The test environment is not ready", [("most likely", "A browser, service or setting the test needs is missing.", ["Read the error details below."])]),
    "data": ("The test is missing data or a setting", [("most likely", "A value the test needs is not configured.", ["Read the error details below."])]),
    "unknown": ("The test failed for a reason that is not recognised", [("possible", "The error is not one of the usual kinds.", ["Open the screenshot, then read the error details below."])]),
}

RULES = (_rule_environment, _rule_network, _rule_strict, _rule_blocked_action, _rule_expect, _rule_page_timeout, _rule_automator)


def diagnose(cause: str, message: str, detail: str = "") -> dict:
    """Reasons and next steps for one failure. `detail` is the fuller error text when there is one."""
    text = redact("\n".join(x for x in (detail, message) if x))
    s = _signals(text)
    for rule in RULES:
        d = rule(s, text)
        if d:
            break
    else:
        h, r = _FALLBACK.get(cause, _FALLBACK["unknown"])
        d = _build(h, cause if cause in _FALLBACK else "unknown", r)
    d["failed_at"] = s["failed_at"]
    return d


def error_type(text: str) -> str:
    """The `type` a recorded run stores for a failure, chosen so the report groups it under the right cause."""
    s = _signals(redact(text))
    if s["no_browser"] or s["closed"]:
        return "environment"
    if s["env_var"]:
        return "config"
    if s["net"]:
        return "navigation"
    if s["strict"]:
        return "locator:ambiguous_match"
    if s["action"] and s["timeout_ms"] is not None and s["action"] not in PAGE_ACTIONS:
        if s["covering"] or s["not_enabled"] or s["options"] or s["resolved"]:
            return "action"
        return "locator:component_missing"
    if s["matcher"] or "Page URL expected" in text or "Page title expected" in text or "AssertionError" in text:
        return "assertion"
    if s["timeout_ms"] is not None or "Timeout" in text:
        return "timeout"
    return "unknown"
