"""Work out what a recorded flow should check, by replaying it once.

The recorder captures actions, not results. To write sensible assertions we replay the steps once in a
headless browser and look at what each step produced: the page address and title after a navigation, the value
left in a field, whether a typed word appears on the page that follows. A check is only proposed when the
replay actually saw it hold, so a freshly generated test passes on the application it was recorded from.

If the replay cannot run (a step fails, the site needs a login that is not in the recording), the checks that
need no replay are still produced: field values, ticked boxes and the address after the first page load.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from uiauto.recorder.steps import ParsedStep


@dataclass
class Obs:
    url: str
    title: str
    body: str
    input_value: str | None = None


@dataclass
class Check:
    after: int                 # index into the step list: the check is placed right after this step
    kind: str                  # url | title | value | state | text
    value: str
    text: str                  # human-readable description
    locator_of: int | None = None   # index of the step whose locator the check uses (value / state)


def page_key(url: str) -> str:
    """Address without query string and fragment: what identifies 'the same page'."""
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}{u.path}"


# a pink frame around the element a step is about, drawn only for the moment of the screenshot
_FRAME_JS = """el => { const d = el.ownerDocument, r = el.getBoundingClientRect(), b = d.createElement('div');
  b.setAttribute('data-uiauto-shot', '1');
  b.style.cssText = 'position:fixed;z-index:2147483647;pointer-events:none;box-sizing:border-box;border:3px solid #FF2D87;border-radius:6px;' +
    'box-shadow:0 0 0 4px rgba(255,45,135,.30),0 0 18px rgba(255,45,135,.7);left:' + (r.left - 4) + 'px;top:' + (r.top - 4) + 'px;width:' + (r.width + 8) + 'px;height:' + (r.height + 8) + 'px';
  d.documentElement.appendChild(b); }"""
_UNFRAME_JS = "el => el.ownerDocument.querySelectorAll('[data-uiauto-shot]').forEach(n => n.remove())"


def _shot(page, ns: dict, loc_expr: str | None) -> bytes | None:
    """A JPEG of the page, with the element of `loc_expr` framed when there is one. Never raises: a missing screenshot is not an error."""
    el = None
    try:
        if loc_expr:
            el = eval(loc_expr, ns).first          # noqa: S307 - allow-listed locator, as in the replay itself
            try:
                el.scroll_into_view_if_needed(timeout=1500)
                el.evaluate(_FRAME_JS, timeout=1500)
            except Exception:  # noqa: BLE001 - not found or hidden: shoot the page without a frame
                el = None
        return page.screenshot(type="jpeg", quality=70)
    except Exception:  # noqa: BLE001
        return None
    finally:
        if el is not None:
            try:
                el.evaluate(_UNFRAME_JS, timeout=1500)
            except Exception:  # noqa: BLE001
                pass


def replay(steps: list[ParsedStep], channel: str = "chrome", step_timeout_ms: int = 8000, trace: list | None = None,
           screenshots: bool = False) -> tuple[list[Obs | None], str | None]:
    """Run the steps once. Returns what each step produced and, if the replay stopped early, why.

    With `trace`, one dict per step is appended as the step starts: {"url", "title"} of the page it happens on and, with
    `screenshots`, {"shot": JPEG bytes}. Those are kept even for a step that then fails."""
    from playwright.sync_api import expect, sync_playwright

    obs: list[Obs | None] = [None] * len(steps)
    note: str | None = None
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel=channel or None, headless=True)
            except Exception:  # noqa: BLE001 - fall back to bundled Chromium
                browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_default_timeout(step_timeout_ms)
            ns = {"page": page, "expect": expect, "re": re}
            for i, s in enumerate(steps):
                rec: dict = {"url": "", "title": "", "shot": None}
                if trace is not None:
                    try:
                        rec["url"], rec["title"] = page.url, page.title()
                    except Exception:  # noqa: BLE001
                        pass
                    trace.append(rec)
                if screenshots and s.loc:
                    rec["shot"] = _shot(page, ns, s.loc)        # before the step: the element it acts on, framed
                try:
                    exec(s.raw, ns)    # noqa: S102 - statements were produced by the recorder and checked by steps.py
                    try:
                        page.wait_for_load_state("load", timeout=5000)
                    except Exception:  # noqa: BLE001
                        pass
                    time.sleep(0.4)
                    if screenshots and not s.loc:
                        rec["shot"] = _shot(page, ns, None)     # a page load has no element: the page it landed on
                    iv = None
                    if s.loc and s.action in ("fill", "select"):
                        try:
                            iv = eval(s.loc, ns).input_value(timeout=2000)   # noqa: S307 - allow-listed locator
                        except Exception:  # noqa: BLE001
                            iv = None
                    try:
                        body = page.inner_text("body", timeout=2000).lower()[:60000]
                    except Exception:  # noqa: BLE001
                        body = ""
                    obs[i] = Obs(page.url, page.title(), body, iv)
                except Exception as e:  # noqa: BLE001
                    note = f"Replay stopped at step {s.n} ({s.description}): {type(e).__name__}. Checks after that step were not added."
                    break
            browser.close()
    except Exception as e:  # noqa: BLE001
        note = f"Replay could not run: {type(e).__name__}: {str(e)[:120]}"
    return obs, note


def derive_checks(steps: list[ParsedStep], obs: list[Obs | None]) -> list[Check]:
    checks: list[Check] = []
    prev_key: str | None = None
    pending: list[str] = []        # typed words not yet seen on a later page
    for i, s in enumerate(steps):
        o = obs[i] if i < len(obs) else None
        if s.action == "fill" and not s.secret and s.value:
            v = o.input_value if (o and o.input_value is not None) else s.value
            checks.append(Check(i, "value", v, f'Check the field holds "{v}"', i))
            if len(s.value) >= 3:
                pending.append(s.value)
        elif s.action == "select" and o and o.input_value is not None:
            checks.append(Check(i, "value", o.input_value, f'Check the selected option is "{s.value}"', i))
        elif s.action in ("check", "uncheck"):
            checks.append(Check(i, "state", "checked" if s.action == "check" else "unchecked",
                                "Check the box is ticked" if s.action == "check" else "Check the box is not ticked", i))
        # navigation
        if o is not None:
            key = page_key(o.url)
            if key != prev_key and o.url.startswith("http"):
                checks.append(Check(i, "url", key, f'Check the page address is "{key}"'))
                if o.title.strip():
                    checks.append(Check(i, "title", o.title.strip(), f'Check the page title is "{o.title.strip()}"'))
                for w in list(pending):
                    if w.lower() in o.body:
                        checks.append(Check(i, "text", w, f'Check the page shows "{w}"'))
                        pending.remove(w)
                prev_key = key
        elif s.action == "goto" and s.value:
            checks.append(Check(i, "url", page_key(s.value), f'Check the page address is "{page_key(s.value)}"'))
            prev_key = page_key(s.value)
    return checks
