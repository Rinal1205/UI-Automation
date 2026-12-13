// Shared helpers for every screen.
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
// Everything that came from the application under test (titles, labels, messages) is untrusted: always escape it.
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
class ApiError extends Error { constructor(message, status) { super(message); this.status = status; } }
async function api(path, opt) {
  const r = await fetch(path, opt);
  if (!r.ok) {
    let d = r.statusText;
    try { const j = await r.json(); d = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch {}
    throw new ApiError(d, r.status);
  }
  return r.json();
}
const jsonBody = (method, body) => ({method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
const badge = (text, cls) => `<span class="badge ${esc(cls)}">${esc(String(text).replace(/_/g, " "))}</span>`;

// ---- top bar -------------------------------------------------------------------------------------------------------------------
const ICON = {
  sun: '<svg class="i-sun" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
  moon: '<svg class="i-moon" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3 7 7 0 0 0 21 12.8z"/></svg>',
};
function nav(active) {
  const links = [["/", "Explore"], ["/record", "Record"], ["/review", "Review cases"], ["/results", "Results"], ["/quality", "Quality"], ["/agents", "Agent status"]];
  setTimeout(initNav, 0);
  return `<header class="top"><div class="top-in">
    <a class="brand" href="/" aria-label="UI Explorer home"><span class="orb" aria-hidden="true"></span>UI Explorer<span class="tag">AI</span></a>
    <nav class="links" aria-label="Screens">` +
    links.map(([h, t]) => `<a href="${h}" class="${h === active ? "on" : ""}"${h === active ? ' aria-current="page"' : ""}>${t}</a>`).join("") +
    `<i class="ind" aria-hidden="true"></i></nav>
    <div class="top-r"><span class="live"><i></i>Local engine ready</span>
      <button type="button" class="icon-btn" id="theme" aria-label="Switch between dark and light theme" title="Theme">${ICON.sun}${ICON.moon}</button></div>
  </div></header>`;
}
// A highlight that slides under the screen you are on, and follows the pointer.
function initNav() {
  const w = $(".links"); if (!w) return;
  const ind = $(".ind", w), on = () => $("a.on", w);
  const move = a => { if (!a) { ind.style.opacity = 0; return; } ind.style.opacity = 1; ind.style.width = a.offsetWidth + "px"; ind.style.transform = `translateX(${a.offsetLeft}px)`; };
  move(on());
  const cur = on();           // narrow screens scroll the bar sideways: bring the current screen into view
  if (cur && w.scrollWidth > w.clientWidth) w.scrollLeft = cur.offsetLeft - (w.clientWidth - cur.offsetWidth) / 2;
  $$("a", w).forEach(a => { a.onmouseenter = a.onfocus = () => move(a); });
  w.onmouseleave = () => move(on());
  window.addEventListener("resize", () => move(on()));
  if (document.fonts) document.fonts.ready.then(() => move(on()));
}

// ---- theme: dark is the house look; light is for printing ---------------------------------------------------------------------
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("theme", t); } catch {}
  window.dispatchEvent(new Event("themechange"));
}
document.addEventListener("click", e => {
  if (e.target.closest("#theme")) setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
});

// ---- small helpers -------------------------------------------------------------------------------------------------------------
function toast(msg, ms = 2400) {
  let box = $(".toasts");
  if (!box) { box = document.createElement("div"); box.className = "toasts"; box.setAttribute("role", "status"); box.setAttribute("aria-live", "polite"); document.body.append(box); }
  const t = document.createElement("div"); t.className = "toast"; t.textContent = msg; box.append(t);
  setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), 320); }, ms);
}
// Colour a Playwright locator for reading: strings, method names, the page object. The text is escaped first.
const hl = s => esc(s)
  .replace(/(&#39;.*?&#39;|&quot;.*?&quot;)/g, '<span class="t-s">$1</span>')
  .replace(/\b(get_by_\w+|locator|filter|first|last|nth)(?=\()/g, '<span class="t-f">$1</span>')
  .replace(/^(page)\b/, '<span class="t-k">$1</span>');

// One way to show a time everywhere: the viewer's own clock, with date and seconds (e.g. "08 Dec 2026, 22:04:18").
// Stored times (started_at) are UTC and shown on the viewer's clock. A run id such as 2026-12-08T22-04-18 is already local time.
const fmtTime = d => (d instanceof Date && !isNaN(d))
  ? d.toLocaleString("en-GB", {day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false})
  : "";
const runTime = id => { const d = new Date(String(id).replace(/T(\d\d)-(\d\d)-(\d\d)$/, "T$1:$2:$3")); return isNaN(d) ? null : d; };
const runWhen = r => fmtTime(r.started_at ? new Date(r.started_at) : runTime(r.run_id)) || r.run_id;
function ago(iso) {
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (!isFinite(s)) return "";
  if (s < 90) return "just now";
  if (s < 5400) return Math.round(s / 60) + " min ago";
  if (s < 129600) return Math.round(s / 3600) + " h ago";
  return Math.round(s / 86400) + " days ago";
}

// ---- motion --------------------------------------------------------------------------------------------------------------------
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;

// Numbers in stat tiles count up. Only plain numbers ("74", "92.5%", "12 s") are touched; dates and words are left alone.
function countUp(el) {
  if (el.dataset.cu || REDUCED || el.children.length) return;
  const m = /^(-?\d+(?:\.\d+)?)(%|\s?s)?$/.exec(el.textContent.trim());
  if (!m) return;
  el.dataset.cu = 1;
  const end = parseFloat(m[1]), dec = (m[1].split(".")[1] || "").length, suf = m[2] || "", t0 = performance.now(), dur = 1000;
  const step = t => { const p = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - p, 4); el.textContent = (end * e).toFixed(dec) + suf; if (p < 1) requestAnimationFrame(step); };
  el.textContent = (0).toFixed(dec) + suf;
  requestAnimationFrame(step);
}
const COUNTABLE = ".tile b,.countup";
new MutationObserver(ms => {
  for (const m of ms) for (const n of m.addedNodes) {
    if (n.nodeType !== 1) continue;
    if (n.matches(COUNTABLE)) countUp(n);
    n.querySelectorAll(COUNTABLE).forEach(countUp);
  }
}).observe(document.documentElement, {childList: true, subtree: true});
$$(COUNTABLE).forEach(countUp);

// A soft light follows the pointer across cards and tiles.
document.addEventListener("pointermove", e => {
  const c = e.target.closest && e.target.closest(".card,.tile"); if (!c) return;
  const r = c.getBoundingClientRect();
  c.style.setProperty("--mx", (e.clientX - r.left) + "px"); c.style.setProperty("--my", (e.clientY - r.top) + "px");
}, {passive: true});

// Headline words rise in one after another. Screen readers get the sentence whole.
function splitWords(root) {
  let i = 0;
  root.setAttribute("aria-label", root.textContent.trim());
  const walk = n => [...n.childNodes].forEach(c => {
    if (c.nodeType === 3) {
      const f = document.createDocumentFragment();
      c.textContent.split(/(\s+)/).forEach(p => {
        if (!p) return;
        if (/^\s+$/.test(p)) { f.append(p); return; }
        const s = document.createElement("span"); s.className = "w"; s.style.setProperty("--i", i++); s.setAttribute("aria-hidden", "true"); s.textContent = p; f.append(s);
      });
      c.replaceWith(f);
    } else if (c.nodeType === 1) walk(c);
  });
  walk(root);
}
$$(".split").forEach(splitWords);

// A quiet neural-network field behind everything: nodes drift, link when close, and reach for the pointer.
(function neural() {
  const c = document.createElement("canvas"); c.id = "neural"; c.setAttribute("aria-hidden", "true"); document.body.prepend(c);
  const g = c.getContext("2d"); if (!g) return;
  let W = 0, H = 0, pts = [], col = "39,170,225", raf = 0, mx = -1e4, my = -1e4;
  const readCol = () => { col = getComputedStyle(document.documentElement).getPropertyValue("--net").trim() || col; };
  readCol(); window.addEventListener("themechange", () => { readCol(); if (REDUCED) draw(); });
  function size() {
    const dpr = Math.min(devicePixelRatio || 1, 2);
    W = innerWidth; H = innerHeight; c.width = W * dpr; c.height = H * dpr; g.setTransform(dpr, 0, 0, dpr, 0, 0);
    const n = Math.round(Math.min(90, W * H / 17000));
    pts = Array.from({length: n}, () => ({x: Math.random() * W, y: Math.random() * H, vx: (Math.random() - .5) * .28, vy: (Math.random() - .5) * .28, r: Math.random() * 1.4 + .7}));
    if (REDUCED) draw();
  }
  function draw() {
    g.clearRect(0, 0, W, H);
    const D = 150;
    for (let i = 0; i < pts.length; i++) {
      const a = pts[i];
      for (let j = i + 1; j < pts.length; j++) {
        const b = pts[j], dx = a.x - b.x, dy = a.y - b.y, d = Math.hypot(dx, dy);
        if (d < D) { g.strokeStyle = `rgba(${col},${(1 - d / D) * .32})`; g.lineWidth = 1; g.beginPath(); g.moveTo(a.x, a.y); g.lineTo(b.x, b.y); g.stroke(); }
      }
      const dm = Math.hypot(a.x - mx, a.y - my);
      if (dm < 190) { g.strokeStyle = `rgba(${col},${(1 - dm / 190) * .6})`; g.beginPath(); g.moveTo(a.x, a.y); g.lineTo(mx, my); g.stroke(); }
      g.fillStyle = `rgba(${col},.75)`; g.beginPath(); g.arc(a.x, a.y, a.r, 0, 6.2832); g.fill();
    }
  }
  function tick() {
    for (const p of pts) {
      p.x += p.vx; p.y += p.vy;
      if (p.x < -10) p.x = W + 10; else if (p.x > W + 10) p.x = -10;
      if (p.y < -10) p.y = H + 10; else if (p.y > H + 10) p.y = -10;
      const dx = mx - p.x, dy = my - p.y, d = Math.hypot(dx, dy);
      if (d < 190 && d > 1) { p.x += dx / d * .22; p.y += dy / d * .22; }
    }
    draw(); raf = requestAnimationFrame(tick);
  }
  addEventListener("pointermove", e => { mx = e.clientX; my = e.clientY; }, {passive: true});
  document.addEventListener("pointerleave", () => { mx = my = -1e4; });
  let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(size, 150); });
  size();
  if (!REDUCED) {
    raf = requestAnimationFrame(tick);
    document.addEventListener("visibilitychange", () => { cancelAnimationFrame(raf); if (!document.hidden) raf = requestAnimationFrame(tick); });
  }
})();

// ---- why a test may have failed -------------------------------------------------------------------------------------------------------
// `r` is a failed test from the API: {diagnosis, detail, message, links}. Every piece of text is escaped. The reasons are suggestions
// read from the error and are labelled that way.
// A link to log a failed test as a defect, for a test in a named suite (project "suites/<slug>"); "" for any other project.
function defectLink(project, caseId, runId) {
  const m = /^suites\/([^/]+)$/.exec(project || "");
  return m && caseId ? `/quality?tab=defects&new=1&suite=${encodeURIComponent(m[1])}&case=${encodeURIComponent(caseId)}&run=${encodeURIComponent(runId || "")}` : "";
}
function whyPanel(r) {
  const d = r && r.diagnosis;
  if (!d) return "";
  const links = r.links || {};
  const facts = (d.facts || []).map(f => `<div><dt>${esc(f.label)}</dt><dd>${esc(f.value)}</dd></div>`).join("");
  const reasons = (d.reasons || []).map(x => `<li><span class="lk ${x.likelihood === "most likely" ? "hi" : ""}">${esc(x.likelihood)}</span>${esc(x.reason)}` +
    (x.tries && x.tries.length ? `<ul class="tries">${x.tries.map(t => `<li>${esc(t)}</li>`).join("")}</ul>` : "") + `</li>`).join("");
  const ext = [links.trace ? `<a href="${esc(links.trace)}" download>Download trace</a>` : "", links.log ? `<a href="${esc(links.log)}" target="_blank" rel="noopener">Full error log</a>` : "",
    links.console ? `<a href="${esc(links.console)}" target="_blank" rel="noopener">Console log</a>` : "",
    r.defect_url ? `<a href="${esc(r.defect_url)}">Log as a defect</a>` : ""].filter(Boolean).join(" · ");
  const raw = r.detail || r.message || "";
  return `<div class="why" role="group" aria-label="Why this test may have failed">
    <div class="why-h"><span class="why-k">Why it may have failed</span><b>${esc(d.headline)}</b></div>
    ${d.failed_at ? `<div class="why-at">Failed at: <b>${esc(d.failed_at)}</b></div>` : ""}
    ${facts ? `<dl class="why-f">${facts}</dl>` : ""}
    <ol class="why-r">${reasons}</ol>
    <div class="hint">Suggestions read from the error, most likely first. Check the screenshot to confirm.</div>
    <div class="why-links">${links.screenshot ? `<a href="${esc(links.screenshot)}" target="_blank" rel="noopener" title="Open the screenshot taken when it ended"><img class="why-shot" loading="lazy" alt="Screenshot taken when the test ended" src="${esc(links.screenshot)}"></a>` : ""}
      <div>${ext}</div></div>
    ${raw ? `<details><summary>Error details</summary><pre>${esc(raw)}</pre></details>` : ""}</div>`;
}
