#!/usr/bin/env python3
"""MAP: write the interactive pipeline map, html/pipeline-map.html, from the MAP and PLAN artefacts.

usage: render_topology_html.py <system> [--workspace <dir>]

Reads   topology.current.json, topology.target.json, model.json, claims.json, checks.json, plan.json, run.json
Writes  html/pipeline-map.html

The page data comes from map_page.py (page(run)): the views, their layouts, paths, cards and
files. This script only turns the data into HTML (html_page) and writes the page. The page only
draws and filters the data. Its browser code is in scripts/map/ (state.js and app.js, see map_script),
inlined into the page. It has no library and fetches nothing from the network.
"""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import Workspace, workspace_from_args  # noqa: E402
from pipewright import runs, shell  # noqa: E402
from pipewright.theme import css as theme_css  # noqa: E402
from pipewright.run import record_report  # noqa: E402
from explain import CardRun  # noqa: E402
from map_page import page as page_data  # noqa: E402


CSS = theme_css() + r"""
:root{--side-w:340px}
*{box-sizing:border-box;margin:0}[hidden]{display:none!important}   /* a hidden pane or menu never covers the map */
html,body{height:100%;overflow:hidden;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,"Segoe UI",sans-serif}
#map{position:absolute;inset:0;width:100%;height:100%;cursor:grab;user-select:none}#map.drag{cursor:grabbing}
#hud,#filesnav{display:flex;flex-direction:column}#hud .panel,#filesnav .panel{background:none;border:0;border-bottom:1px solid var(--line);border-radius:0;padding:12px 14px}
.panel{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.panel h1{font-size:15px;color:var(--accent);margin-bottom:2px}.sub{color:var(--muted);font-size:12px}
#search{width:100%;padding:6px 8px;border-radius:6px;border:1px solid var(--line);background:var(--raised);color:var(--text);font:inherit;outline:none}#search:focus{border-color:var(--accent)}
#results{max-height:180px;overflow-y:auto;margin-top:4px}#results div{padding:4px 6px;border-radius:4px;cursor:pointer;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#results div:hover{background:var(--raised)}.kind{color:var(--muted);font-size:11px;margin-left:6px}
.toggles label{display:flex;align-items:center;gap:7px;font-size:13px;padding:2px 0;cursor:pointer}.toggles h3,#hud h3{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin:6px 0 2px}
#filters summary{cursor:pointer;color:var(--muted);font-size:12px}#filters[open] summary{margin-bottom:4px}#foff{color:var(--warn)}
#upto{width:100%;margin:2px 0 4px;padding:4px;background:var(--raised);color:var(--text);border:1px solid var(--line);border-radius:6px;font:inherit;font-size:12px}
/* thin scroll bars that show only when the pointer is over the panel */
#side,#results{scrollbar-width:thin;scrollbar-color:transparent transparent}
#side:hover,#results:hover{scrollbar-color:var(--scroll) transparent}
.sw{width:14px;height:3px;border-radius:2px;display:inline-block}.box{width:12px;height:12px;border-radius:3px;display:inline-block;border:1px solid #0006}
select{width:100%;margin-top:4px;padding:5px;background:var(--raised);color:var(--text);border:1px solid var(--line);border-radius:6px;font:inherit}
#obs ul{padding-left:16px;margin-top:6px;font-size:12.5px}#obs li{margin:4px 0}.sev{font-size:11px;font-weight:600;text-transform:uppercase;margin-right:4px}
.sev.high{color:var(--bad)}.sev.medium{color:var(--warn)}.sev.low{color:var(--muted)}
#grip{position:absolute;top:12px;bottom:12px;right:calc(12px + var(--side-w) - 4px);width:8px;cursor:ew-resize;z-index:3;display:none;border-radius:4px}
#grip:hover,#grip.on,#grip:focus-visible{background:color-mix(in srgb,var(--focus) 40%,transparent);outline:none}#side.open ~ #grip{display:block}
#side{position:absolute;top:12px;right:12px;bottom:12px;width:var(--side-w);overflow-y:auto;z-index:2;display:none}#side.open{display:block}
#side h2{font-size:16px;word-break:break-word}#side .meta{color:var(--muted);font-size:12px;margin:2px 0 10px}
#side h3{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin:12px 0 4px}
#side details.sec{border-top:1px solid var(--line);margin:10px -12px 0;padding:8px 12px 0}#side details.sec > summary{cursor:pointer;color:var(--muted);font-size:12px;margin-bottom:4px}
#side details.sec:not([open]) > summary{margin-bottom:0}#side details.sec > summary:hover{color:var(--text)}
#side details.sec > summary .hint{color:var(--muted);opacity:.8}#side details[open].sec > summary .hint{display:none}
#side .subh{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin:8px 0 2px}#side .subh:first-of-type{margin-top:2px}
#side .meta a.out{display:inline-block;margin-left:8px;vertical-align:1px}#side .keys{margin:6px 0 2px}
#side .link{color:var(--link);cursor:pointer;display:block;padding:2px 0;font-size:13px;word-break:break-word}#side .link:hover{text-decoration:underline}
#side .row{font-size:13px;padding:2px 0;word-break:break-word}#side .row b{color:var(--muted);font-weight:500;margin-right:4px}
#side .claim{font-size:12.5px;margin:4px 0;padding:6px 8px;border-radius:6px;background:var(--raised)}
#side a.ext{color:var(--link);display:block;padding:4px 0 0;font-size:13px;text-decoration:none;word-break:break-word}#side a.ext:hover{text-decoration:underline}
#side .rel{display:flex;align-items:baseline;gap:6px}#side .rel .link{flex:1;min-width:0}
#side a.out{flex:none;font-size:11px;line-height:16px;color:var(--muted);border:1px solid var(--line);border-radius:4px;padding:0 5px;text-decoration:none;white-space:nowrap}
#side a.out:hover,#side a.out:focus-visible{color:var(--link);border-color:var(--link);outline:none}
#side .pass{color:var(--ok);font-weight:700;margin-right:6px}
#side .story{font-size:13px;margin:2px 0 6px}#side ol.steps{margin:0;padding-left:20px}#side ol.steps li{font-size:12.5px;margin:5px 0;word-break:break-word}
#side .fact.gen{color:var(--warn);cursor:help}
#side a.ref{color:var(--link);text-decoration:none}#side a.ref:hover{text-decoration:underline}#side .conf{font-size:11px;color:var(--warn);border:1px solid var(--warn);border-radius:4px;padding:0 4px}
#side .fact{color:var(--muted);font-size:12px}#side .note{color:var(--muted);font-size:12px;margin-top:10px}
#side .tabs{display:flex;gap:4px;margin:0 0 10px}#side .tabs button{flex:1;background:var(--raised);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:4px;font:inherit;font-size:13px;cursor:pointer}
#side .tabs button[aria-selected=true]{border-color:var(--sel);color:var(--sel);background:var(--sel-bg)}
#colq{width:100%;padding:5px 8px;margin-bottom:6px;border-radius:6px;border:1px solid var(--line);background:var(--raised);color:var(--text);font:inherit;font-size:13px;outline:none}#colq:focus{border-color:var(--accent)}
#side table.cols{width:100%;border-collapse:collapse;font-size:12.5px}#side .cols th,#side .cols td{padding:3px 6px;border-bottom:1px solid var(--line);text-align:left;word-break:break-word}
#side .cols th{color:var(--muted);font-weight:500}#side .cols td.n{color:var(--muted);width:2.6em}#side .cols td.t{white-space:nowrap}
#side .cols .sub{font-size:11.5px}#side .summary{font-size:12.5px;margin:0 0 8px}#side .files th,#side .files td{white-space:nowrap;padding:3px 4px}#side .files td:first-child{white-space:normal;word-break:break-word}
#side .x{float:right;cursor:pointer;color:var(--muted);font-size:18px;line-height:1}#side .link.inline{display:inline;padding:0}
#results .card-hit{color:var(--accent)}
.pill{display:inline-block;border-radius:999px;padding:0 8px;font-size:11px;font-weight:600;margin-right:4px;background:var(--flat-bg);color:var(--flat)}
.pill.UNKNOWN,.pill.blocked,.pill.open,.pill.not_in_database{background:var(--bad-bg);color:var(--bad)}.pill.ASSUMPTION,.pill.proposed,.pill.needs{background:var(--warn-bg);color:var(--warn)}
.pill.FINDING{background:var(--info-bg);color:var(--info)}.pill.ready,.pill.decided,.pill.exists{background:var(--ok-bg);color:var(--ok)}
#hint{position:absolute;bottom:10px;left:50%;transform:translateX(-50%);color:var(--muted);font-size:12px;background:var(--hint);padding:4px 10px;border-radius:6px;z-index:1}
svg text{font:12px system-ui,"Segoe UI",sans-serif;fill:#e6e6e6;pointer-events:none}.node text{fill:#f2f2f2}
.node rect{stroke:#0008;stroke-width:1;rx:5}.node{cursor:pointer}.node.sel rect{stroke:var(--node-sel);stroke-width:2.5}
.node.miss rect{stroke-dasharray:4 3;stroke:var(--miss);stroke-width:1.5}.node.proposed rect{stroke-dasharray:4 3;stroke:#ffd27a;stroke-width:1.5}.node.proposed.infra rect{stroke:#7fd6d0}.node.lead rect{stroke:var(--heading);stroke-width:2}.node.lead text{font-weight:700}.node.supporting{opacity:.62}.node .q{fill:#ffd27a;font-weight:700}.node .parts{font-size:10px;opacity:.8}
.grp rect{fill:var(--grp-fill);stroke:var(--grp-line);rx:8}.grp text{fill:var(--grp-text);font-size:11px}
.head{pointer-events:auto;cursor:default;fill:var(--accent);font-size:13px;font-weight:600;text-transform:uppercase;letter-spacing:.06em}
.edge{fill:none;stroke-width:1.4;opacity:.75}.edge.resolved{stroke-dasharray:6 3}.edge.inferred{stroke-dasharray:2 3}.edge.stated{stroke-dasharray:none}
.dim{opacity:.12!important}.hot{opacity:1!important;stroke-width:2.4}
#map.right .edge{stroke-width:1;opacity:.5}#map.right .edge.hot{stroke-width:1.8}
.node.anchor rect{stroke:var(--focus);stroke-width:2.5}
/* the status bar: what the map shows */
.status{position:absolute;top:12px;left:12px;z-index:3;display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;max-width:calc(100% - 24px);background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-size:12.5px;box-shadow:0 2px 8px #0002}
#side.open ~ .status{max-width:calc(100% - var(--side-w) - 48px)}
.status b{color:var(--heading);font-weight:600;word-break:break-word}.status .n{color:var(--muted)}
.status button,.status select{width:auto;margin:0;font:inherit;font-size:12px;color:var(--text);background:var(--raised);border:1px solid var(--line);border-radius:6px;padding:2px 8px;cursor:pointer}
.status button:hover,.status select:hover{border-color:var(--focus)}.status .acc{display:flex;align-items:center;gap:4px;color:var(--muted);cursor:pointer}
/* the proposal files: the list in the inspector, the file tabs and the file pane */
#side .role{font-size:13px;margin:4px 0 6px}
#side .tq{margin:8px 0 2px;padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--raised)}#side .tq .subh{margin-top:0}
#side .tq code.filt{display:block;font-size:12px;word-break:break-word;margin:2px 0 6px}#side .tq .acts{display:flex;gap:8px;align-items:center;margin-bottom:4px}
#side .copyq{background:var(--surface);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:3px 10px;font:inherit;font-size:12.5px;cursor:pointer}
#side .copyq:hover,#side .copyq:focus-visible{border-color:var(--focus);outline:none}
#side .qsql summary{cursor:pointer;color:var(--muted);font-size:12px}#side .qsql pre{font-size:11.5px;white-space:pre-wrap;word-break:break-word;margin:4px 0 0;user-select:text}
#side .filebtn{display:block;width:100%;text-align:left;margin:4px 0;padding:6px 8px;background:var(--raised);border:1px solid var(--line);border-radius:6px;color:var(--text);font:inherit;font-size:13px;cursor:pointer}
#side .filebtn:hover{border-color:var(--focus)}#side .filebtn b{display:block;color:var(--link);font-weight:600}#side .filebtn span{font-size:11.5px;color:var(--muted);word-break:break-all}#side .filebtn[disabled]{cursor:default;opacity:.7}
/* the folder tree of the Files page, in the left panel, as in an editor: folders first, a chevron for each folder, an icon for each file */
#filesnav .ftree{font-size:13px;padding-left:8px;padding-right:8px}#filesnav .key{display:flex;align-items:center;gap:6px;margin-top:4px}
#filesnav .key::before{content:"";flex:none;width:6px;height:6px;border-radius:50%;background:var(--accent)}
#filesnav #treeQ{width:100%;margin:0 0 6px;padding:5px 8px;border-radius:6px;border:1px solid var(--line);background:var(--raised);color:var(--text);font:inherit;font-size:12.5px;outline:none}
#filesnav #treeQ:focus{border-color:var(--accent)}
#filesnav .ftree summary,#filesnav .ftree .tf,#filesnav .ftree .te{display:flex;align-items:center;gap:6px;padding:2px 6px 2px calc(4px + var(--d) * 14px);border-radius:5px;line-height:20px;white-space:nowrap}
#filesnav .ftree summary{cursor:pointer;list-style:none;color:var(--text)}#filesnav .ftree summary::-webkit-details-marker{display:none}
#filesnav .ftree summary::before{content:"";flex:none;width:6px;height:6px;margin:0 3px;border:solid var(--muted);border-width:0 1.5px 1.5px 0;transform:rotate(-45deg);transition:transform .1s}
#filesnav .ftree details[open] > summary::before{transform:rotate(45deg) translate(-1px,-1px)}
#filesnav .ftree .tf{color:var(--text);text-decoration:none}#filesnav .ftree .tf i{flex:none;width:14px;height:14px;color:var(--muted);display:inline-flex}#filesnav .ftree .tf svg{width:14px;height:14px}
#filesnav .ftree .tf span{overflow:hidden;text-overflow:ellipsis}
#filesnav .ftree .tf.prop::after{content:"";flex:none;width:6px;height:6px;margin-left:auto;border-radius:50%;background:var(--accent)}
#filesnav .ftree summary:hover,#filesnav .ftree .tf:hover{background:var(--hover)}#filesnav .ftree .tf[aria-current=page]{background:var(--sel-bg);color:var(--sel)}
#filesnav .ftree .te{color:var(--muted);font-style:italic;font-size:12px}
#filesnav .ftree .tf:focus-visible,#filesnav .ftree summary:focus-visible{outline:2px solid var(--focus);outline-offset:-2px}
.doc{position:absolute;inset:0;z-index:30;display:flex;flex-direction:column;background:var(--bg)}
.doc header{display:flex;align-items:center;gap:12px;padding:10px 16px;border-bottom:1px solid var(--line);background:var(--surface)}
.doc header div{flex:1;min-width:0}.doc header b{display:block;color:var(--heading);font-size:14px}.doc header span{color:var(--muted);font-size:12px;word-break:break-all}
.doc .tag{flex:none;font-size:11px;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:1px 8px;white-space:nowrap}
.doc .copy{flex:none;font:inherit;font-size:12px;color:var(--text);background:var(--raised);border:1px solid var(--line);border-radius:6px;padding:3px 10px;cursor:pointer}.doc .copy:hover{border-color:var(--focus)}
.doc .trunc{padding:6px 16px;color:var(--warn);font-size:12px;background:var(--warn-bg)}
.doc .code{flex:1;margin:0;overflow:auto;padding:12px 0;font:12.5px/1.55 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--text);counter-reset:l;tab-size:4;scrollbar-width:thin}
.doc .code:focus-visible{outline:2px solid var(--focus);outline-offset:-2px}
.doc .code .l{display:block;padding-right:16px;white-space:pre}.doc .code .l::before{counter-increment:l;content:counter(l);display:inline-block;width:3.5em;margin-right:16px;text-align:right;color:var(--muted);user-select:none}
/* the node menu */
.ctx{position:absolute;z-index:40;min-width:250px;max-width:340px;background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:4px;box-shadow:0 8px 24px #0005;font-size:13px}
.ctx .hd{padding:6px 10px;border-bottom:1px solid var(--line);margin-bottom:4px}.ctx .hd b{display:block;color:var(--heading);word-break:break-word}.ctx .hd span{color:var(--muted);font-size:11.5px}
.ctx [role=menuitem]{display:flex;justify-content:space-between;gap:16px;width:100%;padding:6px 10px;border:0;border-radius:6px;background:none;color:var(--text);font:inherit;text-align:left;cursor:pointer}
.ctx [role=menuitem]:hover,.ctx [role=menuitem]:focus-visible{background:var(--sel-bg);color:var(--sel);outline:none}
.ctx [role=menuitem][aria-disabled=true]{color:var(--muted);cursor:default;background:none}
.ctx .c{color:var(--muted);font-size:12px;white-space:nowrap}.ctx .sep{height:1px;background:var(--line);margin:4px 0}
/* the layout switch and the Focus toggle */
#layout .seg{border:0;padding:0;margin:0;display:flex;gap:4px}#layout .seg legend{padding:0;margin-bottom:4px}
#layout .seg label{flex:1;position:relative;text-align:center;font-size:12.5px;padding:3px 6px;border:1px solid var(--line);border-radius:6px;background:var(--raised);cursor:pointer}
#layout .seg input{position:absolute;opacity:0;width:1px;height:1px;margin:0}
#layout .seg label:has(input:checked){border-color:var(--sel);color:var(--sel);background:var(--sel-bg)}
#layout .seg label:has(input:focus-visible){outline:2px solid var(--focus);outline-offset:1px}
#layout .focusrow{display:flex;align-items:center;gap:8px;margin:8px 0 2px;font-size:13px}#layout .focusrow label{display:flex;align-items:center;gap:6px;cursor:pointer;flex:none}
#layout .focusrow select{margin-top:0;flex:1}#layout .focusrow select:disabled{opacity:.5}
.grp.band rect{opacity:.6}.edge.back{stroke-dasharray:2 4}
"""

# The browser code of the map is in scripts/map/: state.js (the map state, no DOM) and app.js (the DOM adapter that
# draws the page data and wires the controls). The page inlines both, so it stays one self-contained file.
MAP_JS = Path(__file__).resolve().parent / "map"
INCLUDE = "// @include state.js\n"


def map_script() -> str:
    """The script of the page: app.js with state.js inlined at its include line, inside the one closure of app.js."""
    state = (MAP_JS / "state.js").read_text(encoding="utf-8")
    app = (MAP_JS / "app.js").read_text(encoding="utf-8")
    if app.count(INCLUDE) != 1:
        raise SystemExit(f"{MAP_JS / 'app.js'} must have the line {INCLUDE.strip()!r} once.")
    return "\n" + app.replace(INCLUDE, "\n" + state)


# the left panel: the map controls; the main area: the canvas and the inspector (#side)
RAIL = """<div id="hud">
  <div class="panel"><h1 id="title">Pipeline map</h1><div class="sub" id="stats"></div><div class="sub" id="gen"></div></div>
  <div class="panel"><input id="search" type="search" placeholder="Search: T-LOAD-1, a finding, a table…" autocomplete="off"><div id="results"></div></div>
  <div class="panel" id="layout"><fieldset class="seg"><legend class="sub">Layout</legend>
    <label title="One box for each group (current) or component (target)"><input type="radio" name="layout" value="overview">Overview</label>
    <label title="One column for each layer, as MAP places it"><input type="radio" name="layout" value="layers" checked>Layers</label>
    <label title="A layered dependency graph: each box after the boxes that it reads"><input type="radio" name="layout" value="dag">DAG</label></fieldset>
    <fieldset class="seg"><legend class="sub">Lines</legend>
    <label title="Curved lines between the boxes"><input type="radio" name="lines" value="curved" checked>Curved</label>
    <label title="Lines with right angles, each on its own track between the columns"><input type="radio" name="lines" value="right">Right angles</label></fieldset>
    <div class="focusrow"><label title="A click on a box always shows its full upstream and downstream. Tick to limit it to the chosen steps. Esc clears it."><input type="checkbox" id="focus">Limit trace</label>
    <select id="hops" aria-label="Trace steps" disabled><option value="1">1 step</option><option value="2">2 steps</option><option value="3">3 steps</option><option value="all" selected>All steps</option></select></div>
    <div class="sub" id="layoutNote"></div></div>
  <div class="panel" id="paths"><div class="sub">End-to-end paths</div><select id="pathSel"></select></div>
  <details class="panel toggles" id="filters"><summary>Filters<span id="foff"></span></summary><div id="cols"></div><div id="toggles"></div></details>
  <details class="panel" id="obs"><summary style="cursor:pointer;color:var(--muted);font-size:12px">Findings that fired</summary><ul id="obsList"></ul></details>
</div>
<nav id="filesnav" aria-label="Files" hidden></nav>"""
MAIN = """<svg id="map" aria-label="Pipeline map"></svg>
<aside id="side" class="panel"></aside>
<div id="status" class="status" aria-label="What the map shows"></div><div id="announce" class="sr" aria-live="polite"></div>
<div id="ctx" class="ctx" role="menu" aria-label="Node actions" hidden></div>
<section id="doc" class="doc" aria-label="File" hidden></section>
<div id="grip" role="separator" aria-orientation="vertical" aria-label="Resize the side panel" aria-valuemin="300" tabindex="0" title="Drag to resize. Double-click to reset."></div>
<div id="hint">scroll to zoom · drag to pan · click a node · double-click to zoom in · Esc to reset</div>"""


def html_page(data: dict, ws: Workspace) -> str:
    """The HTML of the pipeline map: the frame, the page data as JSON, and the app that draws it."""
    blob = json.dumps(data, ensure_ascii=False, default=str).replace("</", "<\\/")
    app = map_script()
    csp = f"default-src 'none'; script-src {shell.csp_hash(app)} {shell.script_hash()}; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp}"><meta name="referrer" content="no-referrer"><meta name="color-scheme" content="dark light">
<title>{html.escape(data['title'])}</title><style>{shell.CSS}{CSS}</style></head>
<body>
{shell.frame("current", RAIL, MAIN, "Map controls", system=ws.system, pipes=shell.pipelines(ws.dir, ws.system), files=bool(data["files"]))}
<script type="application/json" id="data">{blob}</script>
<script>{app}</script>
</body></html>
"""


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    data = page_data(CardRun(ws))
    page = html_page(data, ws)
    out = ws.file("html")
    out.mkdir(exist_ok=True)
    (out / "pipeline-map.html").write_text(page, encoding="utf-8")
    record_report(ws, "html/pipeline-map.html")
    runs.register(ws.system, ws.dir)               # the pipeline selector of the other runs finds this run
    (out / "topology.html").unlink(missing_ok=True)        # the name before 21 Oct 2026
    tc = data["target"]["counts"]
    print(f"wrote {out / 'pipeline-map.html'} ({len(data['current']['nodes'])} current nodes, {sum(n['type'] == 'component' for n in data['target']['nodes'])} target components, "
          f"{tc['operations']} target dbt operations ({tc['built']} built), {len(data['current']['paths'])} paths)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
