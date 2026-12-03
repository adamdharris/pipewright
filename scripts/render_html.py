#!/usr/bin/env python3
"""REPORT: write one self-contained HTML report from REPORT.md, PLAN.md, ASSESSMENT.md and the artefacts.

usage: render_html.py <system> [--workspace <dir>]

Reads   REPORT.md, PLAN.md, ASSESSMENT.md, run.json, coverage.json, checks.json, claims.json,
        claims.validation.json, plan.json, plan.validation.json, topology.target.json
Writes  html/index.html

The section "Open questions" is a board: one column for each state of the cards in plan.json
"questions", with filters for the owner, the phase and the cards that block an item.
"Plan in full" has an answer panel under each item, for each open card of the item. A person
chooses an option, "Not sure" or "Other". The page keeps the answers in the browser (localStorage)
and "Download answers" writes them to a JSON file. The page writes no run file:
grill_session.py answers checks the file and makes the entries of a grill-me round.

The page holds the same text as the Markdown, plus an "at a glance" panel with counts from
the artefacts. It needs no network access: Mermaid is inside the file (assets/), and a
Content-Security-Policy allows only the two scripts of the page. A menu shows one section
at a time. The search box finds text in all sections.
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path

import markdown

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import PLUGIN_ROOT, phase_name, run_scripts, workspace_from_args  # noqa: E402
from pipewright.run import BLOCKED, NEEDS_AGREEMENT, READY, Run, record_report  # noqa: E402
from pipewright.questions import COLUMNS, NOT_NAMED  # noqa: E402
from pipewright import runs, shell  # noqa: E402
from pipewright.theme import css as theme_css  # noqa: E402

MERMAID = PLUGIN_ROOT / "assets" / "mermaid-11.17.2.min.js"

CSS = theme_css() + r"""
*{box-sizing:border-box}[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;overflow-wrap:anywhere}
.wrap{max-width:1280px;margin:0 auto;padding:0 16px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.skip{position:absolute;left:8px;top:-60px;background:var(--surface);padding:8px 12px;border-radius:6px;z-index:10}.skip:focus{top:8px}
a{color:var(--link)}:focus-visible{outline:3px solid var(--focus);outline-offset:2px}.muted{color:var(--muted)}
.top{padding-top:18px;padding-bottom:4px}
h1,h2,h3{color:var(--heading)}h1{font-size:1.3rem;line-height:1.25;margin:0}#sub{margin:2px 0 0;font-size:.875rem}
input,button,select{font:inherit;color:var(--text);border:1px solid var(--line);border-radius:8px;background:var(--surface)}
input{flex:1 1 180px;max-width:380px;min-width:0;padding:8px 10px;background:var(--bg)}button,select{padding:7px 12px;cursor:pointer}
#page{padding-bottom:64px}
h2{font-size:1.25rem;margin:0 0 12px}h3{font-size:1.05rem;margin:22px 0 8px}
.glance{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:20px}
.glance h2{font-size:1rem;text-transform:uppercase;letter-spacing:.05em;color:var(--muted)}
.banner{border-radius:8px;padding:10px 14px;margin:0 0 12px;font-weight:600}.banner.warn{border:1px solid var(--warn-line)}.banner p{margin:4px 0 0;font-weight:400}
.ok{background:var(--ok-bg);color:var(--ok)}.bad{background:var(--bad-bg);color:var(--bad)}.warn{background:var(--warn-bg);color:var(--warn)}.info{background:var(--info-bg);color:var(--info)}.flat{background:var(--flat-bg);color:var(--flat)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 12px;padding:0;list-style:none}
.chip,.badge{display:inline-block;border-radius:999px;padding:2px 10px;font-size:.8125rem;line-height:1.5;font-weight:600;background:var(--flat-bg);color:var(--flat);white-space:nowrap}
.chip.ok,.badge.ok{background:var(--ok-bg);color:var(--ok)}.badge.bad{background:var(--bad-bg);color:var(--bad)}.badge.warn,.chip.warn{background:var(--warn-bg);color:var(--warn)}.badge.info{background:var(--info-bg);color:var(--info)}
.chip.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-weight:400;border-radius:6px;white-space:normal}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin:0 0 12px}
.stat dd a{color:var(--link);text-underline-offset:3px}.maplink{background:var(--info-bg);border-radius:8px;padding:8px 12px}
.stat{background:var(--raised);border-radius:8px;padding:10px 12px}.stat dt{font-size:.8125rem;color:var(--muted)}.stat dd{margin:2px 0 0;font-weight:600;font-size:1.05rem}.stat small{display:block;font-weight:400;color:var(--muted);font-size:.8125rem}
.rsearch{padding:14px 12px 4px}.rsearch input{width:100%;max-width:none}#nav{padding:0 8px 16px}#nav ul{list-style:none;margin:0;padding:0}
#nav .grp{font-size:.75rem;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin:14px 12px 4px}
#nav li a{display:flex;justify-content:space-between;gap:8px;padding:6px 12px;border-radius:8px;color:var(--text);text-decoration:none;font-size:.9375rem}
#nav li a:hover{background:var(--flat-bg)}#nav li a[aria-current=true]{background:var(--sel-bg);color:var(--sel);font-weight:600}
#nav li a .n{font-size:.75rem;background:var(--hit);color:var(--hit-text);border-radius:999px;padding:0 7px;font-weight:600}
#found{font-size:.8125rem;margin:8px 12px}
#content{min-width:0}.sec{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:20px 24px}
.docname{font:600 .8125rem ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--muted);margin:0 0 8px}
.sec p,.sec li{max-width:90ch}.sec ul,.sec ol{padding-left:1.4em}.sec h3{line-height:1.3;border-top:1px solid var(--line);padding-top:14px}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.875em;background:var(--code);padding:1px 5px;border-radius:4px}
pre{background:var(--code);border-radius:8px;padding:12px;overflow:auto;max-width:100%;margin:12px 0;font-size:.8125rem;line-height:1.5;overflow-wrap:normal}pre code{background:none;padding:0}
.tw{overflow:auto;max-width:100%;margin:12px 0;border:1px solid var(--line);border-radius:8px}table{border-collapse:collapse;width:100%;font-size:.875rem}
th,td{padding:7px 10px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line);overflow-wrap:break-word}th{background:var(--code);white-space:nowrap}tr:last-child td{border-bottom:0}td code{overflow-wrap:anywhere}
mark.hit{background:var(--hit);color:var(--hit-text);border-radius:2px}
figure{margin:16px 0}figcaption{font:.8125rem ui-monospace,Menlo,Consolas,monospace;color:var(--muted);margin-top:6px}
.tool{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px}.tool button{font-size:.8125rem;padding:3px 10px}
.mm{--text:#1a1f27;background:var(--paper);color:#1a1f27;border:1px solid var(--line);border-radius:8px;padding:12px;overflow:auto;max-height:78vh;min-height:48px}
.mm svg{display:block;margin:0 auto;height:auto}.mm pre{text-align:left}
.next{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin:0}.next b{font-size:.875rem}.next .why{color:var(--muted);font-size:.875rem}
.copy{font-size:.8125rem;border-radius:6px;padding:2px 10px}.copy:hover{border-color:var(--link)}
a.ref{text-decoration:none;border-bottom:1px dotted var(--link);white-space:nowrap}
.qbar{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;margin:0 0 12px;font-size:.875rem}.qbar label{display:flex;gap:6px;align-items:center}.qbar select,.qbar input{flex:none;max-width:22rem;width:auto}
.board{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;align-items:start}
.qcol{background:var(--raised);border-radius:10px;padding:10px;border-top:3px solid var(--line);min-width:0}
.qcol h3{margin:0 0 4px;border:0;padding:0;font-size:.9375rem;display:flex;justify-content:space-between}.qcol h3 .n{color:var(--muted);font-weight:600}
.qcol.open{border-top-color:var(--warn)}.qcol.proposed{border-top-color:var(--info)}.qcol.awaiting-owner{border-top-color:var(--sel)}.qcol.closed{border-top-color:var(--ok)}
.qcol>p{font-size:.8125rem;margin:0 0 6px}
.qcard{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:10px;margin-top:8px;font-size:.875rem}
.qcard.blocks{border-left:4px solid var(--warn)}.qcard .qid{font:600 .8125rem ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.qcard .qtext{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:4;overflow:hidden}.qcard:hover .qtext,.qcard:focus-within .qtext,.qcard:focus .qtext{-webkit-line-clamp:unset}
.qcard .tags{display:flex;flex-wrap:wrap;gap:4px;margin:6px 0}.qcard p{margin:4px 0}.qcard .meta{color:var(--muted);font-size:.8125rem}
.qtray{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;background:var(--info-bg);border-radius:8px;padding:8px 12px;margin:0 0 12px;font-size:.875rem}
.qtray input{flex:0 1 16rem}.qtray .qcount{font-weight:600}
.qpanel{border:1px solid var(--line);border-left:4px solid var(--info);border-radius:8px;padding:10px 14px;margin:12px 0;background:var(--raised)}
.qpanel.done{border-left-color:var(--ok)}.qpanel .qph{margin:0 0 4px;font-size:.875rem}.qpanel .qph b{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.qopts{display:grid;gap:4px;margin:6px 0}.qopts input[type=radio]{flex:none;width:auto;max-width:none;margin:0;padding:0}.qopts label{display:flex;gap:8px;align-items:baseline;font-size:.9rem}.qopts small{color:var(--muted)}
.qopts textarea{width:100%;min-height:4em;font:inherit;border:1px solid var(--line);border-radius:6px;padding:6px;background:var(--bg);color:var(--text)}
.qact{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.qact button{font-size:.8125rem;padding:3px 10px}.qsaved{font-size:.8125rem;color:var(--ok)}
.qcard .qans{display:flex;gap:8px;align-items:center;margin-top:6px;font-size:.8125rem}
@media (max-width:900px){.sec{padding:14px}}
@media print{:root,:root[data-theme]{color-scheme:light;--bg:#fff;--surface:#fff;--raised:#f4f4f4;--heading:#000;--text:#000;--muted:#333;--line:#999;--link:#000;--code:#f0f0f0}.tool,.copy{display:none}.sec[hidden]{display:block!important}.sec,.glance{border:0;padding:0}figure,tr{break-inside:avoid}body{font-size:11pt}.mm{max-height:none}}
"""

APP = r"""
(() => {
  const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const root = document.documentElement, secs = $$(".sec"), links = $$("#navlist a"), main = $("#main");
  const themes = ["auto", "light", "dark"], tb = $("#theme");
  function setTheme(t) { if (t === "auto") root.removeAttribute("data-theme"); else root.setAttribute("data-theme", t);
    try { localStorage.setItem("pipewright-theme", t); } catch (e) {} tb.textContent = "Theme: " + t; }
  let theme = "auto"; try { theme = localStorage.getItem("pipewright-theme") || "auto"; } catch (e) {}
  setTheme(theme); tb.addEventListener("click", () => { theme = themes[(themes.indexOf(theme) + 1) % 3]; setTheme(theme); });

  let mmReady = false, n = 0;
  if (window.mermaid) { mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "default",
    flowchart: { htmlLabels: false, useMaxWidth: false } }); mmReady = true; }
  async function draw(sec) {
    if (!mmReady) return;
    for (const box of $$(".mm[data-src]", sec)) {
      const src = box.querySelector("pre").textContent;
      try { const { svg } = await mermaid.render("mmd" + (n++), src); box.innerHTML = svg; box.removeAttribute("data-src");
        const s = box.querySelector("svg"); s.dataset.w = s.viewBox.baseVal.width || s.getBBox().width; zoom(box, "start"); }
      catch (e) { box.insertAdjacentHTML("afterbegin", '<p class="muted">The diagram could not be drawn. Its source is below.</p>'); }
    }
  }
  function zoom(box, how) {
    const s = box.querySelector("svg"); if (!s) return;
    const w = +s.dataset.w, cur = +(s.dataset.z || 1);
    const fit = Math.min(1, (box.clientWidth - 24) / w);
    const z = how === "start" ? Math.max(fit, 0.8) : how === "fit" ? fit : how === "in" ? cur * 1.25 : how === "out" ? cur / 1.25 : 1;
    s.dataset.z = z; s.style.width = (w * z) + "px"; s.style.maxWidth = "none";
  }
  document.addEventListener("click", e => {
    const b = e.target.closest("[data-zoom]"); if (b) zoom(b.closest("figure").querySelector(".mm"), b.dataset.zoom);
    const c = e.target.closest(".copy"); if (c) { navigator.clipboard?.writeText(c.dataset.copy); c.textContent = "Copied"; setTimeout(() => c.textContent = "Copy", 1500); }
  });

  function show(id, anchor) {
    const sec = document.getElementById("s-" + id) || secs[0];
    secs.forEach(s => s.hidden = s !== sec);
    links.forEach(a => a.setAttribute("aria-current", a.dataset.id === sec.dataset.id ? "true" : "false"));
    draw(sec).then(() => { highlight(sec); const t = anchor && document.getElementById(anchor);
      if (t) t.scrollIntoView({ block: "start" }); else if (anchor !== false) main.scrollTo({ top: 0 }); });
  }
  function route() { const [id, a] = decodeURIComponent(location.hash.slice(1)).split("/"); show(id || secs[0].dataset.id, a); }
  window.addEventListener("hashchange", route);
  links.forEach(a => a.addEventListener("click", () => { if (matchMedia("(max-width:900px)").matches && root.dataset.rail === "open") $("#railbtn").click(); }));

  const q = $("#q"), found = $("#found"); let term = "";
  function clear(sec) { $$("mark.hit", sec).forEach(m => m.replaceWith(m.textContent)); sec.normalize(); }
  function highlight(sec) {
    clear(sec); if (!term) return;
    const re = new RegExp(term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
    const w = document.createTreeWalker(sec, NodeFilter.SHOW_TEXT, { acceptNode: t =>
      t.parentElement.closest("svg,script,style,.mm") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT });
    const nodes = []; while (w.nextNode()) if (re.test(w.currentNode.data)) nodes.push(w.currentNode);
    for (const t of nodes) { const f = document.createDocumentFragment(); let last = 0; t.data.replace(re, (m, i) => {
      f.append(t.data.slice(last, i)); const k = document.createElement("mark"); k.className = "hit"; k.textContent = m; f.append(k); last = i + m.length; });
      f.append(t.data.slice(last)); t.replaceWith(f); }
    sec.querySelector("mark.hit")?.scrollIntoView({ block: "center" });
  }
  let timer;
  q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => {
    term = q.value.trim(); let total = 0, hitSecs = 0;
    links.forEach(a => { const s = document.getElementById("s-" + a.dataset.id); a.querySelector(".n")?.remove();
      if (!term) { a.parentElement.hidden = false; return; }
      const c = (s.textContent.toLowerCase().split(term.toLowerCase()).length - 1);
      a.parentElement.hidden = c === 0; if (c) { total += c; hitSecs++; a.insertAdjacentHTML("beforeend", '<span class="n">' + c + "</span>"); } });
    found.textContent = term ? total + " matches in " + hitSecs + " sections" : "";
    const cur = secs.find(s => !s.hidden); if (term && cur && !cur.textContent.toLowerCase().includes(term.toLowerCase())) {
      const first = links.find(a => !a.parentElement.hidden); if (first) { location.hash = first.dataset.id; return; } }
    if (cur) highlight(cur);
  }, 200); });
  route();

  const qo = $("#qowner"), qp = $("#qphase"), qb = $("#qblocks");
  function filterBoard() {
    $$(".qcol").forEach(col => { let n = 0;
      $$(".qcard", col).forEach(c => { const ok = (!qo.value || c.dataset.owner.split("|").includes(qo.value))
        && (!qp.value || c.dataset.phase === qp.value) && (!qb.checked || c.dataset.blocks === "1"); c.hidden = !ok; if (ok) n++; });
      col.querySelector("h3 .n").textContent = n; });
  }
  if (qo) [qo, qp, qb].forEach(x => x.addEventListener("change", filterBoard));

  // answers: kept in the browser, downloaded as a file; grill_session.py answers checks and records them
  const tray = $(".qtray"), KEY = tray ? tray.dataset.key : "";
  let st = { by: "", answers: {} };
  try { st = Object.assign(st, JSON.parse(localStorage.getItem(KEY) || "{}")); } catch (e) {}
  function save() { try { localStorage.setItem(KEY, JSON.stringify(st)); } catch (e) {} paint(); }
  function paint() {
    const n = Object.keys(st.answers).length;
    $$(".qtray").forEach(t => { t.querySelector(".qcount").textContent = n + (n === 1 ? " answer" : " answers") + " not recorded";
      t.querySelector(".qby").value = st.by; t.querySelector(".qdl").disabled = !n; t.querySelector(".qreset").disabled = !n; });
    $$(".qpanel").forEach(p => { const a = st.answers[p.dataset.card];
      p.classList.toggle("done", !!a); p.querySelector(".qsaved").textContent = a ? "Saved: " + (a.answer || "not sure") + " (not recorded)" : "";
      p.querySelectorAll("input[type=radio]").forEach(r => r.checked = !!a && r.value === a.choice);
      const o = p.querySelector("textarea"); o.hidden = !(a && a.choice === "other"); if (a && a.choice === "other") o.value = a.answer; });
    $$(".qcard .qstate").forEach(c => { c.hidden = !st.answers[c.dataset.card]; });
  }
  document.addEventListener("change", e => {
    const r = e.target.closest(".qpanel input[type=radio]"); if (r) r.closest(".qpanel").querySelector("textarea").hidden = r.value !== "other";
    const by = e.target.closest(".qby"); if (by) { st.by = by.value.trim(); save(); }
  });
  document.addEventListener("click", e => {
    const p = e.target.closest(".qpanel");
    if (p && e.target.closest(".qsave")) {
      const r = p.querySelector("input[type=radio]:checked"); if (!r) { p.querySelector(".qsaved").textContent = "Choose an answer first."; return; }
      const other = p.querySelector("textarea").value.trim();
      if (r.value === "other" && !other) { p.querySelector(".qsaved").textContent = "Write your answer first."; return; }
      st.answers[p.dataset.card] = { card: p.dataset.card, question: p.dataset.text, choice: r.value,
        answer: r.value === "other" ? other : r.value === "not sure" ? "" : r.dataset.answer, at: new Date().toISOString() };
      save();
    }
    if (p && e.target.closest(".qclear")) { delete st.answers[p.dataset.card]; save(); }
    if (e.target.closest(".qreset") && confirm("Remove all the answers that are not recorded?")) { st.answers = {}; save(); }
    if (e.target.closest(".qdl")) {
      const body = { system: tray.dataset.system, target_sha256: tray.dataset.sha, by: st.by, exported_at: new Date().toISOString(),
        answers: Object.values(st.answers) };
      const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([JSON.stringify(body, null, 1)], { type: "application/json" }));
      a.download = "answers-" + tray.dataset.system + "-" + body.exported_at.slice(0, 10) + ".json"; document.body.append(a); a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    }
  });
  if (tray) paint();
})();
"""

# words in a table cell that get a badge
BADGE = {"high": "bad", "medium": "warn", "low": "flat", "fired": "bad", "pass": "ok", "ready": "ok", "needs agreement": "info",
         "blocked": "warn", "open": "warn", "proposed": "info", "decided": "ok", "decide": "warn", "change": "info", "create": "flat",
         "ok": "ok", "valid": "ok", "complete": "ok", "failed": "bad", "NOT valid": "bad", "INCOMPLETE": "bad", "FINDING": "info",
         "ASSUMPTION": "warn", "UNKNOWN": "bad", "decision": "warn", "conflict": "bad", "unknown": "bad", "clean": "ok", "dirty": "warn",
         "missing": "bad", "not addressed": "bad", "observed": "ok", "resolved": "info", "inferred": "warn"}
ITEM = re.compile(r"\b(T-[A-Z]{2,4}-\d+)\b")
# the view of the pipeline map for each topology section, and for the tiles
MAP_LINKS = {"current": "pipeline-map.html#current", "target": "pipeline-map.html#target"}
MAP_SECTIONS = {"current-state-topology": ("current", "current state"), "proposed-target-state-topology": ("target", "target state")}


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def md_html(text: str) -> str:
    """The HTML of a Markdown text. Raw HTML in the text is escaped, so <ENV>_DB stays text and is not read as a tag."""
    md = markdown.Markdown(extensions=["tables", "fenced_code", "toc", "sane_lists"])
    md.preprocessors.deregister("html_block")
    md.inlinePatterns.deregister("html")
    body = md.convert(text)
    body = re.sub(r"<table>", '<div class="tw"><table>', body).replace("</table>", "</table></div>")
    body = re.sub(r'<pre><code class="language-mermaid">(.*?)</code></pre>', lambda m: (
        '<figure><div class="tool"><button type="button" data-zoom="out">Zoom out</button><button type="button" data-zoom="in">Zoom in</button>'
        '<button type="button" data-zoom="fit">Fit</button><button type="button" data-zoom="one">Actual size</button></div>'
        f'<div class="mm" data-src="1"><pre>{m.group(1)}</pre></div></figure>'), body, flags=re.S)
    body = re.sub(r"<td>([^<]{1,20})</td>", lambda m: f'<td><span class="badge {BADGE[m.group(1)]}">{m.group(1)}</span></td>'
                  if m.group(1) in BADGE else m.group(0), body)
    return body


def link_items(body: str, anchors: dict[str, str]) -> str:
    """Link each plan item ID in the text (not inside a tag) to its card in the full plan."""
    parts = re.split(r"(<[^>]+>)", body)
    in_a = False
    for i, p in enumerate(parts):
        if p.startswith("<"):
            in_a = (in_a or p.startswith("<a ")) and not p.startswith("</a")
            continue
        if not in_a and not (i and parts[i - 1].startswith("<h3")):
            parts[i] = ITEM.sub(lambda m: f'<a class="ref" href="#plan-full/{anchors[m.group(1)]}">{m.group(1)}</a>' if m.group(1) in anchors else m.group(1), p)
    return "".join(parts)


def tray(plan: dict, system: str) -> str:
    """The answers of this browser: who answers, how many, download. One on the board and one on the plan."""
    sha = (plan.get("inputs") or {}).get("target_sha256", "")
    esc = html.escape
    return (f'<div class="qtray" role="group" aria-label="Your answers" data-key="pipewright-answers:{esc(system)}:{esc(sha)}" '
            f'data-system="{esc(system)}" data-sha="{esc(sha)}"><label>Answering as <input class="qby" type="text" placeholder="name and role" '
            'autocomplete="off"></label><span class="qcount">0 answers not recorded</span>'
            '<button type="button" class="qdl" disabled>Download answers</button><button type="button" class="qreset" disabled>Clear all</button>'
            '<span class="muted">Give the file to the person who records the round. They decide which answers are decisions.</span></div>')


def panel(c: dict, item: str) -> str:
    """The answer panel of one card, under one of its items in the plan."""
    esc = html.escape
    name = f"a-{slug(c['id'])}-{slug(item)}"
    others = [i for i in c["items"] if i != item]
    opts = "".join(
        f'<label><input type="radio" name="{name}" value="{n}" data-answer="{esc(o["answer"])}"> {n}. {esc(o["answer"])}'
        + (' <span class="badge ok">recommended</span>' if o["recommended"] else "")
        + (f' <small>{esc(o["source"])}</small>' if o.get("source") else "") + '</label>'
        for n, o in enumerate(c.get("options") or [], 1))
    return (f'<div class="qpanel" data-card="{esc(c["id"])}" data-text="{esc(c["text"])}">'
            f'<p class="qph">Answer <b>{esc(c["id"])}</b> · {esc(c["column"])} · owner: {esc(", ".join(c["owners"]) or NOT_NAMED)}'
            + (f' · also on {esc(", ".join(others))}' if others else "") + '</p>'
            f'<p>{esc(c["text"])}</p>'
            f'<div class="qopts" role="radiogroup" aria-label="Answers to {esc(c["id"])}">{opts}'
            f'<label><input type="radio" name="{name}" value="not sure"> Not sure: park it for a session with other people</label>'
            f'<label><input type="radio" name="{name}" value="other"> Other</label>'
            f'<textarea hidden aria-label="Your answer to {esc(c["id"])}" maxlength="2000" placeholder="Your answer, and its source"></textarea></div>'
            '<div class="qact"><button type="button" class="qsave">Save answer</button><button type="button" class="qclear">Clear</button>'
            '<span class="qsaved" role="status" aria-live="polite"></span></div></div>')


def with_panels(body: str, plan: dict) -> str:
    """Put the answer panels of the open cards under each item of the plan in full."""
    cards = [c for c in plan.get("questions") or [] if c["column"] != "closed"]
    parts = re.split(r'(?=<h[23][ >])', body)
    for n, part in enumerate(parts):
        m = re.match(r'<h3 id="[^"]+">(T-[A-Z]{2,4}-\d+) ', part)
        if m:
            parts[n] = part + "".join(panel(c, m.group(1)) for c in cards if m.group(1) in c["items"])
    return "".join(parts)


def board(plan: dict, anchors: dict[str, str] | None = None) -> str:
    """The open questions of plan.json as a board: one column for each state, one card for each question."""
    cards = plan.get("questions") or []
    esc = html.escape
    anchors = anchors or {}
    owners = sorted({o for c in cards for o in c["owners"] or [NOT_NAMED]})
    phases = sorted({(c["phase"], c["phase_title"]) for c in cards if c["phase"] is not None})
    blocking = sum(1 for c in cards if c["blocks"])
    bar = ('<div class="qbar" role="group" aria-label="Filter the questions">'
           '<label>Owner <select id="qowner"><option value="">All</option>' + "".join(f'<option>{esc(o)}</option>' for o in owners) + '</select></label>'
           '<label>Phase <select id="qphase"><option value="">All</option>'
           + "".join(f'<option value="{p}">{esc(phase_name(p, t))}</option>' for p, t in phases) + '</select></label>'
           f'<label><input type="checkbox" id="qblocks"> Only the {blocking} that block an item</label></div>')
    about = {"open": "No answer yet.", "proposed": "A source proposes an answer. No decision record names it.",
             "awaiting owner": "A decision record proposes the answer. The owner must confirm it.", "closed": "Decided."}
    cols = []
    for k in COLUMNS:
        cs = [c for c in cards if c["column"] == k]
        body = "".join(
            f'<article class="qcard{" blocks" if c["blocks"] else ""}" data-owner="{esc("|".join(c["owners"] or [NOT_NAMED]))}" '
            f'data-phase="{c["phase"] if c["phase"] is not None else ""}" data-blocks="{1 if c["blocks"] else 0}" tabindex="0">'
            f'<div class="qid">{esc(c["id"])}</div>'
            '<div class="tags">' + "".join(f'<span class="badge {BADGE.get(x, "flat")}">{esc(x)}</span>' for x in c["kinds"])
            + ('<span class="badge warn">blocks</span>' if c["blocks"] else "") + '</div>'
            f'<p class="qtext">{esc(c["text"])}</p>' + (f'<p class="meta">Ask: {esc(c["ask"])}</p>' if c.get("ask") else "")
            + f'<p class="meta">Owner: {esc(", ".join(c["owners"]) or NOT_NAMED)}' + (f' · {esc(phase_name(c["phase"], c["phase_title"]))}' if c["phase"] is not None else "") + '</p>'
            + (f'<p class="meta">Items: {esc(", ".join(c["items"]))}</p>' if c["items"] else "")
            + (f'<p class="meta">Record: {esc(", ".join(c["records"]))}</p>' if c["records"] else "")
            + (f'<p class="qans"><a href="#plan-full/{esc(anchors[c["items"][0]])}">Answer</a>'
               f'<span class="badge ok qstate" data-card="{esc(c["id"])}" hidden>answered, not recorded</span></p>'
               if k != "closed" and c["items"] and c["items"][0] in anchors else "")
            + '</article>' for c in cs)
        cols.append(f'<section class="qcol {slug(k)}" aria-label="{esc(k)}"><h3>{esc(k.capitalize())} <span class="n">{len(cs)}</span></h3>'
                    f'<p class="muted">{esc(about[k])}</p>{body}</section>')
    return bar + f'<div class="board">{"".join(cols)}</div>'


def split_h2(text: str) -> tuple[str, list[tuple[str, str]]]:
    head, *rest = re.split(r"^## ", text, flags=re.M)
    return head, [(r.split("\n", 1)[0].strip(), r.split("\n", 1)[1] if "\n" in r else "") for r in rest]


def glance(rn: Run) -> str:
    run, checks, claims = rn.run_record, list(rn.checks.values()), list(rn.claims.values())
    cval, pval, plan, tgt, model = rn.claims_validation, rn.plan_validation, rn.plan, rn.target_topology, rn.model
    cov = rn.coverage.get("summary", {})
    pc, tc, mc = plan.get("counts", {}), tgt.get("counts", {}), model.get("counts", {})
    qc = pc.get("questions") or {}
    fired = [r for r in checks if r["status"] == "fired"]
    sev = {k: sum(1 for r in fired if r.get("severity") == k) for k in ("high", "medium", "low")}
    cls = {k: sum(1 for c in claims if c["class"] == k) for k in ("FINDING", "ASSUMPTION", "UNKNOWN")}
    problems = rn.problems
    diagnostics = any(x.get("stderr") for x in run_scripts(run))
    blocked = rn.first_blocked
    first = blocked.decisions if blocked else []
    name = phase_name(blocked.phase, blocked.title) if blocked else ""
    rd, fc = rn.readiness_counts, rn.finding_counts
    if problems:
        more = f" and {len(problems) - 1} more" if len(problems) > 1 else ""
        banner = (f'<div class="banner bad">The run is not valid<p>{html.escape(problems[0])}{more}. Do not use this report until you fix it. '
                  'Section 15 lists each problem.</p></div>')
    elif diagnostics:
      banner = ('<div class="banner warn">Assessment evidence needs review'
            '<p>The recorded run contains diagnostic errors. A successful exit status does not establish complete source reads. '
            '<a href="#evidence-limitations">Review the evidence limitations</a> before relying on this report.</p></div>')
    elif rn.plan_stale:
        banner = (f'<div class="banner warn">PLAN is stale<p>{html.escape("; ".join(rn.plan_stale))}. The plan numbers on this page are from the earlier run. '
                  f'Run <code>python scripts/modernise.py {html.escape(rn.ws.system)} --stale</code>.</p></div>')
    elif first:
        banner = (f'<div class="banner warn">The plan is blocked: {len(first)} open decisions and unknowns in {html.escape(name)}'
                  f'<p>All steps are valid and every evidence record is accounted for. {rd[READY]} of {pc.get("items", 0)} target items '
                  f'are ready. The team must decide {html.escape(name)} first.</p></div>')
    else:
        banner = '<div class="banner ok">Ready for BUILD<p>All steps are valid, and no decision blocks the plan.</p></div>'
    steps = "".join(f'<li class="chip {"ok" if done else ""}">{"&#10003; " if done else ""}{name}</li>' for name, done in (
        ("Assess", bool(run.get("ok")) and not diagnostics), ("Map", not tgt.get("errors") and bool(tgt)), ("Plan", bool(pval.get("valid"))), ("Report", True),
        ("Build", False), ("Prove", False)))
    db = run.get("database") or {}

    def stat(label, value, small, href=None):
        value = f'<a href="{href}" title="Open in the pipeline map">{value}</a>' if href else value
        return f'<div class="stat"><dt>{html.escape(label)}</dt><dd>{value}</dd><small>{html.escape(small)}</small></div>'
    stats = "".join([
        stat("Pipeline lineage", f"{mc.get('in_pipeline', 0)} entities", f"{mc.get('entities', 0)} entities and {mc.get('relations', 0)} relations in the model", MAP_LINKS["current"]),
        stat("Evidence coverage", f"{cov.get('unaccounted', 0)} unaccounted", f"{cov.get('relevant', 0)} relevant: {cov.get('used', 0)} used, {cov.get('context', 0)} context, {cov.get('excluded', 0)} excluded, {cov.get('unresolved', 0)} unresolved"),
        stat("Checks fired", f"{len(fired)} of {len(checks)}", f"{sev['high']} high, {sev['medium']} medium, {sev['low']} low"),
        stat("Claims", f"{cls['FINDING']} / {cls['ASSUMPTION']} / {cls['UNKNOWN']}", f"FINDING / ASSUMPTION / UNKNOWN; {'valid' if cval.get('valid') else 'NOT valid'}"),
        stat("Target items", f"{pc.get('items', 0)}", f"{rd[READY]} ready, {rd[NEEDS_AGREEMENT]} need agreement, {rd[BLOCKED]} blocked"),
        stat("Open questions", f"{qc.get('cards', 0) - (qc.get('by_column') or {}).get('closed', 0)} to answer",
             f"{qc.get('blocking', 0)} block an item; " + ", ".join(f"{v} {k}" for k, v in (qc.get('by_column') or {}).items()), "#open-questions"),
        stat("Findings addressed", f"{fc['addressed']} of {fc['fired']}", f"{fc['dispositioned']} with a reason for no action, {fc['unaddressed']} open"),
        stat("Transition", f"{tc.get('current_placed', 0)} of {tc.get('current_nodes', 0)} placed", f"{tc.get('nodes', 0)} target components: " + ", ".join(f"{v} {k}" for k, v in (tc.get('by_status') or {}).items() if v), MAP_LINKS["target"]),
        stat("Database", f"{db.get('queries', 0)} statements", f"read-only, {db.get('errors', 0)} failed; account {db.get('account')}"),
    ])
    cmd = f"python scripts/modernise.py {rn.ws.system} --skip-db"
    nxt = (f'<div class="next"><b>Next</b><span>{html.escape(first[0]["item"] + ": " + first[0]["text"][:150]) if first else "Start BUILD with the ready items."}</span></div>'
           f'<div class="next" style="margin-top:8px"><b>Then</b><span class="chip mono">{html.escape(cmd)}</span>'
           f'<button type="button" class="copy" data-copy="{html.escape(cmd)}">Copy</button>'
           '<span class="why">after you record the decisions in TARGET.yml</span></div>')
    if diagnostics:
        nxt = '<div class="next"><b>Next</b><span>Resolve recorded source-read diagnostics. Reassess only with approved access.</span></div>'
    return f'<section id="glance" class="glance" aria-labelledby="glance-h"><h2 id="glance-h">At a glance</h2>{banner}<ul class="chips">{steps}</ul><dl class="stats">{stats}</dl>{nxt}</section>'


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    d = ws.dir
    report, plan, assess = (d / "REPORT.md"), (d / "PLAN.md"), (d / "ASSESSMENT.md")
    if not report.exists():
        raise SystemExit("REPORT.md not found: run render_report.py first")
    head, parts = split_h2(report.read_text(encoding="utf-8"))
    title = re.search(r"^# (.+)$", head, re.M).group(1)
    intro = re.sub(r"^# .+\n", "", head)
    rn = Run(ws)
    details, anchors = [], {}                      # the plan in full first: the board links to its items
    for grp, f, sid, name in (("Detail", plan, "plan-full", "Plan in full"), ("Detail", assess, "assessment-full", "Assessment in full")):
        if f.exists():
            body = md_html(re.sub(r"^# .+\n", "", f.read_text(encoding="utf-8"), count=1))
            if sid == "plan-full":
                anchors = {m.group(2): m.group(1) for m in re.finditer(r'<h3 id="([^"]+)">(T-[A-Z]{2,4}-\d+) ', body)}
                body = tray(rn.plan, ws.system) + with_panels(body, rn.plan)
            details.append((grp, sid, name, f'<p class="docname">{f.name}</p>' + body))
    sections = []                                  # (group, id, title, html)
    for i, (h, body) in enumerate(parts):
        t = re.sub(r"^\d+\.\s*", "", h)
        if slug(t) == "open-questions":            # the board, from plan.json; its first paragraph stays
            body = body.split("\n### ", 1)[0]
            body = md_html((intro if i == 0 else "") + body) + tray(rn.plan, ws.system) + board(rn.plan, anchors)
        else:
            body = md_html((intro if i == 0 else "") + body)
        if slug(t) in MAP_SECTIONS:
            v, name = MAP_SECTIONS[slug(t)]
            body = f'<p class="maplink"><a href="{MAP_LINKS[v]}">Open the {name} in the pipeline map</a>: select a node to see its evidence.</p>' + body
        sections.append(("Report", slug(t), t, body))
    sections += details
    nav, secs, group = [], [], None
    for grp, sid, name, body in sections:
        if grp != group:
            nav.append(f'<li class="grp">{grp}</li>')
            group = grp
        nav.append(f'<li><a href="#{sid}" data-id="{sid}">{html.escape(name)}</a></li>')
        secs.append(f'<section class="sec" id="s-{sid}" data-id="{sid}" hidden><h2>{html.escape(name)}</h2>{link_items(body, anchors)}</section>')
    run, plan_json = rn.run_record, rn.plan
    sub = (f"{ws.system} · ASSESS ran {run.get('finished_at', '?')} · plugin {(run.get('tools') or {}).get('plugin_git', '?')} · "
           f"target {plan_json.get('inputs', {}).get('target_status', '?')} as of {plan_json.get('inputs', {}).get('target_as_of', '?')}")
    rail = ('<div class="rsearch"><label class="sr" for="q">Search the report</label><input id="q" type="search" placeholder="Search the report" autocomplete="off"></div>'
            f'<nav id="nav" aria-label="Report sections"><ul id="navlist">{"".join(nav)}</ul><p id="found" class="muted" role="status" aria-live="polite"></p></nav>')
    main = (f'<div id="page" class="wrap"><header class="top"><h1 id="ttl">{html.escape(title)}</h1><p id="sub" class="muted">{html.escape(sub)}</p></header>'
            f'{glance(rn)}<div id="content" tabindex="-1">{"".join(secs)}</div></div>')
    has_files = any(n.get("files") for n in rn.target_topology.get("nodes", []))   # the Files tab of the map
    lib = MERMAID.read_text(encoding="utf-8") if MERMAID.exists() else ""
    shas = " ".join(shell.csp_hash(s) for s in (lib, APP, shell.SCRIPT) if s)
    csp = f"default-src 'none'; script-src {shas}; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="referrer" content="no-referrer">
<meta name="color-scheme" content="light dark">
<title>{html.escape(title)}</title>
<style>{shell.CSS}{CSS}</style>
</head>
<body>
<a class="skip" href="#content">Skip to the report</a>
{shell.frame("report", rail, main, "Report sections", system=ws.system, pipes=shell.pipelines(d, ws.system), files=has_files)}
<noscript><p class="wrap">The menu, the search and the diagrams need JavaScript. Nothing is fetched from the network: all of the report is inside this file.</p></noscript>
<script>{lib}</script>
<script>{APP}</script>
</body>
</html>
"""
    out = ws.file("html")
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text(page, encoding="utf-8")
    record_report(ws, "html/index.html")
    runs.register(ws.system, d)                    # the pipeline selector of the other runs finds this run
    for old in ("plan.html", "assessment.html"):        # pages of the earlier renderer
        (out / old).unlink(missing_ok=True)
    print(f"wrote {out / 'index.html'} ({len(sections)} sections, {len(anchors)} plan items linked)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
