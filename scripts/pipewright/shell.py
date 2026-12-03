"""The application shell of the report and the pipeline map: a top bar, a left panel and the main area.

The top bar holds the panel button, the pipeline selector, the tabs (Report, Pipeline
map: current, Pipeline map: target) and the Theme button. The tabs start at the right edge of the open
panel. A Files tab follows when the pipeline has proposal files. The selector opens the same
page of another pipeline: a run in the run index (pipewright/runs.py), or in the same workspace.

The left panel holds the menu of the page: the report sections, or the map controls. The
person can hide it (the button or Ctrl+B) and drag its right edge to change its width. Both
pages keep the state in localStorage ("pipewright-rail", "pipewright-rail-w"), so the panel is the same
on each page. The panel is open by default. On a narrow screen it starts closed and opens over
the main area.

The pages stay separate files, each with its own Content-Security-Policy: a page puts SCRIPT
inline and adds its hash (script_hash). A tab is a plain link to the other page. The colours
are the tokens of pipewright/theme.py.
"""
from __future__ import annotations

import base64
import hashlib
import html
import os
from pathlib import Path
from urllib.parse import quote

from .core import layout_path

# id, label, href, icon (an SVG path, 16 x 16)
TABS = [
    ("report", "Report", "index.html",
     "M4 1.5h5.5L13 5v9.5H4z M9.5 1.5V5H13 M6 8h5 M6 10.5h5"),
    ("current", "Pipeline map: current", "pipeline-map.html#current",
     "M3.5 4a1.5 1.5 0 1 0 0-.01z M12.5 4a1.5 1.5 0 1 0 0-.01z M8 12.5a1.5 1.5 0 1 0 0-.01z M5 4h6 M4.3 5.3l2.6 5.9 M11.7 5.3l-2.6 5.9"),
    ("target", "Pipeline map: target", "pipeline-map.html#target",
     "M2.5 3h4v3h-4z M9.5 3h4v3h-4z M6 10.5h4v3H6z M4.5 6v2.5h7V6 M8 8.5v2"),
    ("files", "Files", "pipeline-map.html#files",      # only when the pipeline has proposal files
     "M1.5 4.5v8h13v-7H8L6.5 3.5h-5z"),
]
CHEVRON = '<path d="M4 6l4 4 4-4"/>'
RAIL_ICON = '<rect x="2" y="2.5" width="12" height="11" rx="2.5"/><path d="M6.5 2.5v11"/>'

CSS = """
:root{--top:42px;--rail-w:260px}
html,body{height:100%}body{margin:0;overflow:hidden}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.shell-top{height:var(--top);display:flex;align-items:stretch;padding:0 12px 0 0;background:var(--bar);border-bottom:1px solid var(--line);font:13px/1.3 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.shell-top svg{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:1.3;stroke-linecap:round;stroke-linejoin:round}
.shell-top .lead{flex:none;display:flex;align-items:center;gap:6px;width:var(--rail-w);padding:0 8px;background:var(--surface);border-right:1px solid var(--line)}
:root[data-rail=closed] .shell-top .lead{width:auto}
.railbtn{flex:none;display:grid;place-items:center;width:30px;height:28px;padding:0;border:1px solid transparent;border-radius:6px;background:transparent;color:var(--muted);cursor:pointer}
.railbtn:hover{background:var(--hover);color:var(--heading)}.railbtn[aria-expanded=true]{color:var(--heading)}
.railbtn:focus-visible,.shell-top a:focus-visible,.shell-top .theme:focus-visible,.pipes summary:focus-visible{outline:2px solid var(--focus);outline-offset:-2px}
/* the pipeline selector */
.pipes{position:relative;flex:1 1 auto;min-width:0;max-width:240px}
.pipes summary{list-style:none;display:flex;align-items:center;gap:6px;height:28px;padding:0 8px 0 10px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--heading);cursor:pointer;white-space:nowrap}
.pipes summary::-webkit-details-marker{display:none}.pipes summary span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis}
.pipes summary:hover{border-color:var(--muted)}.pipes[open] summary{border-color:var(--focus)}.pipes summary svg{width:12px;height:12px;color:var(--muted)}
.pipes .menu{position:absolute;top:calc(100% + 4px);left:0;min-width:100%;width:max-content;max-width:320px;z-index:30;background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:4px;box-shadow:0 8px 24px #0004}
.pipes .menu .hd{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);padding:6px 10px 4px}
.pipes .menu a{display:block;padding:6px 10px;border-radius:6px;color:var(--text);text-decoration:none}.pipes .menu a small{display:block;color:var(--muted);font-size:11px}
.pipes .menu a:hover{background:var(--hover)}.pipes .menu a[aria-current=page]{background:var(--sel-bg);color:var(--sel);font-weight:600}
/* the tabs: flat, the height of the bar, a line between tabs, a line on top of the open tab in the same grey */
.shell-top nav{display:flex}
.shell-top nav a{display:flex;align-items:center;gap:7px;padding:0 16px;color:var(--muted);text-decoration:none;border-right:1px solid var(--line)}
.shell-top nav a:hover{color:var(--heading);background:var(--hover)}
.shell-top nav a[aria-current=page]{color:var(--heading);background:var(--bg);box-shadow:inset 0 2px 0 var(--line);font-weight:600}
.shell-top .theme{margin:0 0 0 auto;align-self:center;font:inherit;font-size:12px;color:var(--muted);background:transparent;border:1px solid var(--line);border-radius:6px;padding:3px 10px;cursor:pointer}
.shell-top .theme:hover{color:var(--heading)}
.shell{position:relative;display:grid;grid-template-columns:var(--rail-w) minmax(0,1fr);height:calc(100% - var(--top))}
.rail{min-width:0;overflow:auto;background:var(--surface);border-right:1px solid var(--line);scrollbar-width:thin;scrollbar-color:var(--scroll) transparent}
.shell-main{min-width:0;overflow:auto;position:relative;background:var(--bg)}
#railgrip{position:absolute;top:0;bottom:0;left:calc(var(--rail-w) - 3px);width:6px;cursor:ew-resize;z-index:6}
#railgrip:hover,#railgrip.on,#railgrip:focus-visible{background:color-mix(in srgb,var(--focus) 40%,transparent);outline:none}
:root[data-rail=closed] .shell{grid-template-columns:0 minmax(0,1fr)}:root[data-rail=closed] .rail{visibility:hidden;border:0}:root[data-rail=closed] #railgrip{display:none}
@media (max-width:900px){.shell{grid-template-columns:minmax(0,1fr)!important}.rail{position:absolute;top:0;bottom:0;left:0;width:min(85vw,320px);z-index:20;box-shadow:0 8px 24px #0006}#railgrip{display:none}.shell-top nav a{padding:0 9px}.shell-top .lead{width:auto!important}.pipes{max-width:150px}}
@media print{html,body{height:auto;overflow:visible}.shell-top,.rail,#railgrip{display:none}.shell{display:block;height:auto}.shell-main{overflow:visible}}
"""

SCRIPT = r"""
(() => {
  const root = document.documentElement, btn = document.getElementById("railbtn"), grip = document.getElementById("railgrip");
  const narrow = () => matchMedia("(max-width:900px)").matches;
  const get = k => { try { return localStorage.getItem(k); } catch (e) { return null; } };
  const put = (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} };
  function set(open, save) {
    root.dataset.rail = open ? "open" : "closed"; btn.setAttribute("aria-expanded", String(open));
    btn.title = (open ? "Hide" : "Show") + " the side panel (Ctrl+B)";
    if (save && !narrow()) put("pipewright-rail", open ? "open" : "closed");
  }
  const toggle = () => set(root.dataset.rail !== "open", true);
  const MIN = 200, MAX = 480, DEF = 260;
  function width(w) { w = Math.round(Math.min(MAX, Math.max(MIN, w))); root.style.setProperty("--rail-w", w + "px"); grip.setAttribute("aria-valuenow", w); return w; }
  const saved = +get("pipewright-rail-w"); width(saved || DEF);
  set(!narrow() && get("pipewright-rail") !== "closed", false);   // open by default; closed on a narrow screen
  btn.addEventListener("click", toggle);
  document.addEventListener("keydown", e => { if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "b") { e.preventDefault(); toggle(); } });
  const pipes = document.getElementById("pipes");   // the selector closes on a click outside it, or on Escape
  if (pipes) {
    document.addEventListener("click", e => { if (pipes.open && !pipes.contains(e.target)) pipes.open = false; });
    document.addEventListener("keydown", e => { if (e.key === "Escape" && pipes.open) { pipes.open = false; pipes.querySelector("summary").focus(); e.stopPropagation(); } });
  }
  let drag = false;
  grip.addEventListener("mousedown", e => { drag = true; grip.classList.add("on"); e.preventDefault(); });
  window.addEventListener("mousemove", e => { if (drag) width(e.clientX); });
  window.addEventListener("mouseup", () => { if (drag) { drag = false; grip.classList.remove("on"); put("pipewright-rail-w", String(parseInt(root.style.getPropertyValue("--rail-w"), 10))); } });
  grip.addEventListener("dblclick", () => put("pipewright-rail-w", String(width(DEF))));
  grip.addEventListener("keydown", e => { const d = {ArrowLeft: -20, ArrowRight: 20}[e.key]; if (d) { e.preventDefault();
    put("pipewright-rail-w", String(width(parseInt(root.style.getPropertyValue("--rail-w"), 10) + d))); } });
})();
"""


def csp_hash(script: str) -> str:
    """The CSP source of an inline script."""
    return f"'sha256-{base64.b64encode(hashlib.sha256(script.encode('utf-8')).digest()).decode()}'"


def script_hash() -> str:
    """The CSP source of SCRIPT."""
    return csp_hash(SCRIPT)


def words(system: str) -> str:
    return system.replace("-", " ").replace("_", " ")


def html_link(here: Path, there: Path) -> str:
    """The link from the html/ folder of one run to the html/ folder of another, ending in "/".

    A relative path, so that the pages work wherever the repositories are. On another drive, a file URL.
    """
    if Path(here).resolve() == Path(there).resolve():
        return ""
    try:
        rel = os.path.relpath(Path(there).resolve() / "html", Path(here).resolve() / "html")
    except ValueError:                                     # Windows: another drive has no relative path
        return (Path(there).resolve() / "html").as_uri() + "/"
    return quote(rel.replace("\\", "/")) + "/"


def pipelines(current_dir: Path, current: str) -> list[tuple[str, str, str]]:
    """The pipelines that have pages, as (system, title, link to their html/ folder), with the current one.

    The runs come from the run index, and from the workspace of the current run, so a holding workspace
    with more than one run lists them all. The title comes from SCOPE.yml. A page knows only the pipelines
    that had pages when it was written: render the other pipelines again to add a new one to their selector.
    """
    import yaml
    from . import runs

    here = Path(current_dir)
    dirs = {p.name: p for p in here.parent.iterdir() if p.is_dir()} if here.parent.is_dir() else {}
    dirs.update(runs.runs())
    dirs[current] = here
    out = []
    for s, d in sorted(dirs.items()):
        if s != current and not (d / layout_path("html") / "index.html").exists():
            continue
        try:
            title = str((yaml.safe_load((d / "SCOPE.yml").read_text(encoding="utf-8")) or {}).get("title") or "")
        except (OSError, yaml.YAMLError):
            title = ""
        if not title or title == s:                     # a system name: "legislation" shows as "Legislation"
            title = words(s).capitalize()
        out.append((s, title, html_link(here, d)))
    return out


def selector(system: str, pipes: list[tuple[str, str, str]], in_map: bool) -> str:
    """The pipeline selector: a link to the same page of each pipeline. The map sets its view in the links."""
    page = "pipeline-map.html#current" if in_map else "index.html"
    items = []
    for s, t, link in pipes:
        cur = ' aria-current="page"' if s == system else ""
        sub = f"<small>{html.escape(s)}</small>" if t.lower() != words(s).lower() else ""
        items.append(f'<a href="{html.escape(link)}{page}"{cur}>{html.escape(t)}{sub}</a>')
    title = html.escape(next((t for s, t, _ in pipes if s == system), system))
    return (f'<details id="pipes" class="pipes"><summary title="Pipeline: {title}"><span>{title}</span>'
            f'<svg viewBox="0 0 16 16" aria-hidden="true">{CHEVRON}</svg></summary>'
            f'<div class="menu"><div class="hd">Pipelines</div>{"".join(items)}</div></details>')


def top_bar(current: str, system: str | None = None, pipes: list[tuple[str, str, str]] = (), files: bool = False) -> str:
    """The panel button, the pipeline selector, the tabs and the Theme button. In the map (every page
    but the report), the map tabs are hash links, so the page does not load again. files: show the
    Files tab. The page script connects to the Theme button (id "theme")."""
    in_map = current != "report"
    tabs = []
    for tid, label, href, icon in TABS:
        if tid == "files" and not files:
            continue
        if in_map and href.startswith("pipeline-map.html"):
            href = href[len("pipeline-map.html"):]
        cur = ' aria-current="page"' if tid == current else ""
        tabs.append(f'<a href="{html.escape(href)}" data-tab="{tid}"{cur}><svg viewBox="0 0 16 16" aria-hidden="true"><path d="{icon}"/></svg>'
                    f'{html.escape(label)}</a>')
    return ('<header class="shell-top"><div class="lead">'
            '<button id="railbtn" class="railbtn" type="button" aria-controls="rail" aria-expanded="true" title="Hide the side panel (Ctrl+B)">'
            f'<svg viewBox="0 0 16 16" aria-hidden="true">{RAIL_ICON}</svg><span class="sr">Side panel</span></button>'
            f'{selector(system, list(pipes), in_map) if system and pipes else ""}</div>'
            f'<nav aria-label="Pages">{"".join(tabs)}</nav>'
            '<button id="theme" class="theme" type="button">Theme</button></header>')


def frame(current: str, rail: str, main: str, rail_label: str,
          system: str | None = None, pipes: list[tuple[str, str, str]] = (), files: bool = False) -> str:
    """The body of a page: the top bar, the left panel with its script, and the main area."""
    return (f'{top_bar(current, system, pipes, files)}\n<div class="shell">'
            f'<aside id="rail" class="rail" aria-label="{html.escape(rail_label)}">{rail}</aside>'
            '<div id="railgrip" role="separator" aria-orientation="vertical" aria-label="Resize the side panel" aria-valuemin="200" '
            'aria-valuemax="480" tabindex="0" title="Drag to resize. Double-click to reset."></div>'
            f'<script>{SCRIPT}</script>\n'
            f'<main id="main" class="shell-main">{main}</main></div>')
