"""Sign-in handling.

The Explorer signs in by itself with an email ID and password taken from
environment variables (UIAUTO_USERNAME / UIAUTO_PASSWORD). It finds the fields
by their type, autocomplete, name and label - no app-specific selectors - and
handles one-step forms, two-step forms (email -> Next -> password, as on most
SSO pages) and "Stay signed in?" prompts. Credentials are never written to the
output. After a successful sign-in the browser session (Playwright
`storage_state`) is saved and reused by later runs, for every app that shares it.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Page

from uiauto.core.config import AuthConfig
from uiauto.core.logging import get_logger

log = get_logger(__name__)


def origin_of(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


class SessionStore:
    """Saved SSO sessions: <sessions_dir>/<name>.json plus an index of which app uses which."""

    def __init__(self, directory: str | Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.dir / "index.json"
        self.index = self._load()

    def _load(self) -> dict:
        if self.index_path.exists():
            return json.loads(self.index_path.read_text(encoding="utf-8"))
        return {"origins": {}, "sessions": {}}

    def _write(self) -> None:
        self.index_path.write_text(json.dumps(self.index, indent=2), encoding="utf-8")

    def path(self, name: str) -> Path:
        return self.dir / f"{re.sub(r'[^A-Za-z0-9._-]+', '_', name)}.json"

    def session_for(self, origin: str) -> tuple[str, Path] | None:
        """Session already linked to this app, else the most recent one (same SSO is likely)."""
        name = self.index["origins"].get(origin)
        if name and self.path(name).exists():
            return name, self.path(name)
        saved = sorted(self.index["sessions"].items(), key=lambda kv: kv[1].get("saved_at", ""), reverse=True)
        for name, _meta in saved:
            if self.path(name).exists():
                return name, self.path(name)
        return None

    def link(self, origin: str, name: str) -> None:
        self.index["origins"][origin] = name
        self._write()

    async def save(self, ctx: BrowserContext, name: str, origin: str) -> Path:
        p = self.path(name)
        await ctx.storage_state(path=str(p))
        self.index["sessions"][name] = {"saved_at": datetime.now(timezone.utc).isoformat()}
        self.index["origins"][origin] = name
        self._write()
        log.info("sso_session_saved", session=name, file=str(p))
        return p


_LOGIN_SCREEN_JS = """
(words) => {
  const vis = el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const pw = [...document.querySelectorAll('input[type=password]')].some(vis);
  const ctrls = [...document.querySelectorAll('a[href],button,input:not([type=hidden]),select,textarea,[role=button],[role=link]')].filter(vis);
  const txt = el => ((el.innerText || el.value || el.getAttribute('aria-label') || '') + '').toLowerCase();
  const loginCtrl = ctrls.some(el => words.some(w => txt(el).includes(w)));
  const path = location.pathname.toLowerCase();
  const loginPath = /(^|\\/)(login|log-in|signin|sign-in|sign_in|auth|sso)(\\/|\\.|$)/.test(path);
  return { password: pw, loginControl: loginCtrl, loginPath, controls: ctrls.length };
}
"""


class AuthHandler:
    def __init__(self, cfg: AuthConfig):
        self.cfg = cfg
        self.last_idp: str | None = None   # identity provider seen during this run, if any

    def is_idp(self, url: str) -> str | None:
        h = host_of(url)
        for d in self.cfg.idp_domains:
            d = d.lower()
            if h == d or h.endswith("." + d):
                return d
        return None

    async def login_screen_signals(self, page: Page) -> dict:
        try:
            return await page.evaluate(_LOGIN_SCREEN_JS, [w.lower() for w in self.cfg.login_words])
        except Exception:
            return {"password": False, "loginControl": False, "loginPath": False, "controls": 0}

    async def is_login_screen(self, page: Page) -> bool:
        s = await self.login_screen_signals(page)
        if s["password"]:
            return True
        # An app's own "Sign in with SSO" screen: a login control and either a login-like
        # path or very little else on the page.
        return bool(s["loginControl"] and (s["loginPath"] or s["controls"] <= 6))

    async def needs_sign_in(self, page: Page, target_host: str) -> str | None:
        """Returns why the page is not the signed-in app ('idp:<host>' / 'login_screen'), or None."""
        idp = self.is_idp(page.url)
        if idp:
            self.last_idp = host_of(page.url)
            return f"idp:{idp}"
        if host_of(page.url) != target_host:
            return None  # an external redirect we don't recognise; scan what we got
        if await self.is_login_screen(page):
            return "login_screen"
        return None

    async def wait_for_person(self, page: Page, target_host: str) -> bool:
        """Visible-window flow: wait until the person has finished SSO and is back on the app."""
        print(
            "\n>>> Sign-in needed. Complete the SSO sign-in (including MFA) in the Chrome window.\n"
            f">>> Waiting up to {self.cfg.login_timeout_s}s ...\n",
            flush=True,
        )
        deadline = time.monotonic() + self.cfg.login_timeout_s
        stable_hits = 0
        while time.monotonic() < deadline:
            await page.wait_for_timeout(1000)
            try:
                reason = await self.needs_sign_in(page, target_host)
            except Exception:
                continue  # page navigating
            if reason is None and host_of(page.url) == target_host:
                stable_hits += 1
                if stable_hits >= 2:  # back on the app for 2 consecutive checks
                    return True
            else:
                stable_hits = 0
        return False


_FORM_STATE_JS = """
([loginWords, nextWords, staySignedWords]) => {
  const vis = el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && !el.disabled; };
  const raw = (sel) => { const out = []; const walk = root => { root.querySelectorAll(sel).forEach(e => out.push(e));
    root.querySelectorAll('*').forEach(e => e.shadowRoot && walk(e.shadowRoot)); }; walk(document); return out; };
  const all = (sel) => raw(sel).filter(vis);
  const txt = el => ((el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '') + '').toLowerCase().trim();
  const pw = all('input[type=password]');
  const userSel = 'input[type=email], input[autocomplete=username], input[autocomplete=email], input[name*=user i], input[name*=email i], input[name*=login i], input[id*=user i], input[id*=email i], input[id*=login i], input[type=text], input:not([type])';
  const user = all(userSel).filter(e => !['search','hidden'].includes((e.type||'').toLowerCase()));
  const buttons = all('button, input[type=submit], input[type=button], [role=button], a[href]');
  const pick = words => buttons.find(b => words.some(w => txt(b) === w || txt(b).startsWith(w)));
  const submit = all('button[type=submit], input[type=submit]')[0] || pick(loginWords.concat(nextWords));
  const stay = /stay signed in|keep me signed in|remember (this|me)/i.test(document.body ? document.body.innerText : '');
  // One attribute per role, so one element can be both "submit" and "login-button".
  const KEYS = ['password', 'username', 'submit', 'login-button', 'stay'];
  KEYS.forEach(k => raw('[data-uiauto-auth-' + k + ']').forEach(e => e.removeAttribute('data-uiauto-auth-' + k)));
  const mark = (el, key) => { if (el) el.setAttribute('data-uiauto-auth-' + key, ''); return !!el; };
  return {
    password: mark(pw[0], 'password'),
    username: mark(user[0], 'username'),
    submit: mark(submit, 'submit'),
    loginButton: mark(pick(loginWords), 'login-button'),
    stayPrompt: stay && mark(pick(staySignedWords), 'stay'),
  };
}
"""


class Credentials:
    def __init__(self, username: str | None, password: str | None):
        self.username = username
        self.password = password

    @classmethod
    def from_env(cls) -> "Credentials":
        import os
        return cls(os.environ.get("UIAUTO_USERNAME"), os.environ.get("UIAUTO_PASSWORD"))

    @property
    def available(self) -> bool:
        return bool(self.username and self.password)


async def _auth_el(page: Page, key: str):
    return page.locator(f"[data-uiauto-auth-{key}]").first


async def auto_sign_in(handler: "AuthHandler", page: Page, creds: Credentials, target_host: str,
                       stabilize, max_steps: int = 8) -> tuple[bool, str]:
    """Fill the sign-in form(s) until we are back on the app. Returns (ok, detail)."""
    login_words = [w.lower() for w in handler.cfg.login_words] + ["submit"]
    next_words = ["next", "continue", "proceed"]
    stay_words = ["yes", "continue", "stay signed in"]
    last_sig = None
    repeats = 0
    for step in range(max_steps):
        reason = await handler.needs_sign_in(page, target_host)
        if reason is None and handler.is_idp(page.url) is None:
            return True, f"signed in after {step} step(s)"
        st = await page.evaluate(_FORM_STATE_JS, [login_words, next_words, stay_words])
        sig = (page.url.split("?")[0], st["password"], st["username"], st["stayPrompt"])
        repeats = repeats + 1 if sig == last_sig else 0
        last_sig = sig
        if repeats >= 2:
            return False, f"sign-in did not progress at {page.url.split('?')[0]} (wrong credentials, MFA, or CAPTCHA?)"
        try:
            if st["password"]:
                if st["username"]:
                    u = await _auth_el(page, "username")
                    if not (await u.input_value()).strip():
                        await u.fill(creds.username or "")
                await (await _auth_el(page, "password")).fill(creds.password or "")
                if st["submit"]:
                    await (await _auth_el(page, "submit")).click()
                else:
                    await (await _auth_el(page, "password")).press("Enter")
                action = "password"
            elif st["stayPrompt"]:
                await (await _auth_el(page, "stay")).click()
                action = "stay-signed-in"
            elif st["username"]:
                await (await _auth_el(page, "username")).fill(creds.username or "")
                if st["submit"]:
                    await (await _auth_el(page, "submit")).click()
                else:
                    await (await _auth_el(page, "username")).press("Enter")
                action = "username"
            elif st["loginButton"]:
                await (await _auth_el(page, "login-button")).click()
                action = "login-button"
            else:
                return False, f"no sign-in form found at {page.url.split('?')[0]}"
        except Exception as exc:
            return False, f"sign-in step failed: {str(exc)[:160]}"
        log.info("sign_in_step", step=step + 1, action=action)
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15_000)
        except Exception:
            pass
        await page.wait_for_timeout(800)
        await stabilize(page)
    return False, "sign-in did not finish within the step limit"
