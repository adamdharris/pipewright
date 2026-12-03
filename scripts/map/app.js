(() => {
// @include state.js

const D = JSON.parse(document.getElementById("data").textContent);
const $ = s => document.querySelector(s), NS = "http://www.w3.org/2000/svg";
const TYPE = {operation:"#cc785c", table:"#3f6fa8", view:"#3d8a5a", stage:"#7a5aa8", external_location:"#a8893a", external_system:"#2f8a8a",
  procedure:"#5b7a3a", function:"#5f5f6a", integration:"#5f5f6a", declared_object:"#6a3a3a", code_file:"#a8506e", dbt_input:"#5f5f6a", component:"#3f6fa8",
  database:"#34607a", schema:"#3a6f8f", file_format:"#6a6a3a", task:"#a8603a", user:"#5a7a6a"};
const INFRA = "#24585c";   // a proposed Terraform object of the target (pipewright/targetview.py)
const EDGE = Object.fromEntries(["reads", "writes", "lands_in", "uses", "reached_via", "flow", "runs"].map(kk => [kk, `var(--e-${kk})`]));   // colours in the CSS of each theme
const TSTAT = {decided:"#2f6b45", proposed:"#6b5a2a", open:"#6b3030"};
// Each label reads along the arrow: "<from> <label> <to>". The data keeps the model names.
const LABEL = {reads:"is read by", writes:"writes to", lands_in:"is read by a stage", uses:"uses", reached_via:"is reached through",
  flow:"flows to (target)", runs:"runs (target)"};
// The neighbours of a selected node, from its point of view: [heading when the node is the "from" end, when it is the "to" end]
const SIDE = {reads:["Read by", "Reads from"], writes:["Writes to", "Written by"], lands_in:["Read by a stage", "Reads files from"],
  uses:["Uses", "Used by"], reached_via:["Reached through", "Gives access to"], flow:["Flows to", "Receives from"], runs:["Runs", "Run by"]};
let view = "current", sel = null, active = null, tab = "overview";   // tab: the side panel tab of a table or view
// The shared filter state. The sidebar, the status bar and the node menu change it only through A, and update() draws it.
// The column filter is hiddenCols[view] and upTo[view] (below). G: the graph index of the view.
const CONF = ["observed", "resolved", "inferred", "stated"];
const F = {rel: new Set(["reads", "writes", "lands_in", "uses", "reached_via", "flow", "runs"]), conf: new Set(CONF), show: new Set(["terraform", "dbt"]), scope: null, hidden: new Set()};
let G = null;
const filt = () => ({...F, scope: F.scope && {...F.scope, id: bx(F.scope.id)}, hidden: new Set([...F.hidden].map(bx)), hiddenCols: hiddenCols[view]});
const svg = $("#map"), vp = document.createElementNS(NS, "g"); svg.appendChild(vp);
const defs = document.createElementNS(NS, "defs"); svg.appendChild(defs);
for (const [k, c] of Object.entries(EDGE)) for (const [id, w] of [["m", 6], ["mr", 5]]) defs.insertAdjacentHTML("beforeend",   // mr: the smaller heads of the right-angle lines
  `<marker id="${id}-${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="${w}" markerHeight="${w}" orient="auto"><path d="M0,0L10,5L0,10z" style="fill:${c}"/></marker>`);
let tx = 0, ty = 0, k = 1;
const apply = () => vp.setAttribute("transform", `translate(${tx},${ty}) scale(${k})`);
function el(tag, attrs, parent) { const e = document.createElementNS(NS, tag); for (const a in attrs) e.setAttribute(a, attrs[a]); (parent || vp).appendChild(e); return e; }
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
// The layout (LAYOUTS): Layers is the view data as MAP placed it. DAG and Overview (pipewright/layout.py) give other places
// and relations for the same nodes; derive() makes them into a view once, and the map draws it as it draws Layers.
// alias: the box that shows a node of the view (a merged operation, or a node in a group box). members: the boxes of
// the band of a target component that is not a box itself.
let layout = "layers", lines = "curved", focusOn = false, hops = "all", drawn = null;   // drawn: the state on screen (filled)
const derived = new Map();
// The lines: "curved" (the default) or "right" (right angles, pipewright/route.py). The right-angle lines move some columns
// right to make room for their tracks (L.right.shift); the curved lines keep the places of the layout.
function derive(v, name, style) {
  const L = (v.layouts || {})[name]; if (!L) return v;
  const R = style === "right" && L.right, m = new Map((R && R.shift) || []), sx = x => m.has(x) ? m.get(x) : x;
  const base = new Map(v.nodes.map(n => [n.id, n])), strip = ({el, ...n}) => n;
  const nodes = name === "layers" ? v.nodes.map(strip) : Object.entries(L.pos || {}).map(([id, p]) => ({...strip(base.get(id)), x: p[0], y: p[1],
    op: L.merge && L.merge[id] ? strip(base.get(L.merge[id])) : undefined})).concat((L.nodes || []).map(strip));
  const edges = name === "layers" ? v.edges.map((e, i) => ({...e, ...(R ? R.routes[i] || {} : {})}))
    : L.edges.map(({pts, loop, up, lane, ...e}) => R ? {...e, pts, loop, up, lane} : e.back && lane !== undefined ? {...e, lane} : e);   // curved: a DAG back edge keeps its lane below
  const lay = name === "layers" ? v : L;
  return {...v, nodes: nodes.map(n => ({...n, x: sx(n.x)})), edges, groups: lay.groups.map(g => ({...g, x: sx(g.x + 8) - 8})),
          heads: lay.heads.map(h => ({...h, x: sx(h.x)})), alias: L.alias || {}, members: L.members || {}};
}
// The data of a view. The target view with a kind turned off in the Show filter is its own view (D.target.variants,
// made by target_variants): the components are boxes again and the flows stay connected.
const showKey = () => ["terraform", "dbt"].filter(k => F.show.has(k) && (k === "terraform" ? D.target.infra : (D.target.counts || {}).operations)).join("|");
const fullShowKey = () => ["terraform", "dbt"].filter(k => k === "terraform" ? D.target.infra : (D.target.counts || {}).operations).join("|");
const viewData = v => v === "target" && D.target.variants && showKey() !== fullShowKey() && D.target.variants[showKey()]
  ? {...D.target, ...D.target.variants[showKey()]} : D[v];
const partsText = n => n.parts ? [["terraform", "Terraform"], ["dbt", "dbt"]].filter(([k]) => n.parts[k]).map(([k, l]) => `${n.parts[k]} ${l}`).join(" · ") : "";
const VV = v => { const key = v + "|" + layout + "|" + lines + (v === "target" ? "|" + showKey() : ""); if (!derived.has(key)) derived.set(key, derive(viewData(v), layout, lines)); return derived.get(key); };
// The path of an orthogonal route: straight segments with a small round corner (radius 4) at each bend.
function orth(pts) {
  let d = `M${pts[0][0]},${pts[0][1]}`;
  for (let i = 1; i < pts.length - 1; i++) { const [ax, ay] = pts[i - 1], [px, py] = pts[i], [bx, by] = pts[i + 1];
    const l1 = Math.hypot(px - ax, py - ay), l2 = Math.hypot(bx - px, by - py), r = Math.min(4, l1 / 2, l2 / 2);
    if (!l1 || !l2) continue;
    d += ` L${px - (px - ax) / l1 * r},${py - (py - ay) / l1 * r} Q${px},${py} ${px + (bx - px) / l2 * r},${py + (by - py) / l2 * r}`; }
  const z = pts[pts.length - 1]; return d + ` L${z[0]},${z[1]}`;
}
const V = () => VV(view), bx = id => (V().alias || {})[id] || id;
const boxes = ids => [...new Set([].concat(ids).flatMap(i => (V().members || {})[i] || [bx(i)]))];
const byId = () => { const v = V(), m = Object.fromEntries(v.nodes.map(n => [n.id, n]));
  for (const [a, b] of Object.entries(v.alias || {})) if (!(a in m) && m[b]) m[a] = m[b]; return m; };

function render() {
  vp.innerHTML = ""; const v = V(), N = byId(); G = graphIndex(v); svg.classList.toggle("right", lines === "right");
  for (const h of v.heads) { if (h.draw === false) continue;   // the DAG layout has no columns: the bands name the groups
    const t = el("text", {x: h.x, y: -16, class: "head"}); t.textContent = h.text || h.label; t.dataset.col = h.label;
    el("title", {}, t).textContent = `${h.label}: right-click for the ${layerOf(h.label)} layer`; }
  for (const g of v.groups) { const gg = el("g", {class: g.band ? "grp band" : "grp"}); gg.dataset.col = g.col; gg.dataset.group = g.label; el("rect", {x: g.x, y: g.y, width: g.w, height: g.h}, gg);
    const t = el("text", {x: g.x + 8, y: g.y + 15}, gg); t.textContent = g.label.length > 38 ? g.label.slice(0, 37) + "…" : g.label; }
  for (const e of v.edges) { const a = N[e.from], b = N[e.to]; if (!a || !b) continue;
    const x1 = a.x + a.w, y1 = a.y + a.h / 2, x2 = b.x - 2, y2 = b.y + b.h / 2, dx = Math.max(40, (x2 - x1) / 2);
    const back = x2 < x1 + 10;
    let d = back ? `M${x1},${y1} C${x1 + 60},${y1} ${x2 - 60},${y2} ${x2},${y2}` : `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`;
    if (e.via) { const pts = [[x1, y1], ...e.via, [x2, y2]]; d = `M${x1},${y1}`;   // a long relation of the DAG layout: through its dummy points
      for (let i = 1; i < pts.length; i++) { const [ax, ay] = pts[i - 1], [px, py] = pts[i], hx = (px - ax) / 2;
        d += ay === py ? ` L${px},${py}` : ` C${ax + hx},${ay} ${px - hx},${py} ${px},${py}`; } }
    if (e.back && e.lane !== undefined && !e.pts) { const L = e.lane;   // a curved DAG back edge: around below the boxes, on its lane
      d = `M${x1},${y1} C${x1 + 50},${y1} ${x1 + 50},${L} ${x1},${L} L${x2},${L} C${x2 - 50},${L} ${x2 - 50},${y2} ${x2},${y2}`; }
    if (e.pts) d = orth(e.pts);   // the right-angle route (pipewright/route.py)
    // one width for all layouts: an Overview relation that adds up n relations, or a trunk, is not thicker (the title gives n)
    e.el = el("path", {d, class: `edge ${e.confidence} k-${e.kind}` + (e.back || e.up ? " back" : ""), style: `stroke:${EDGE[e.kind] || "var(--e-uses)"}`,
      "marker-end": `url(#${lines === "right" ? "mr" : "m"}-${e.kind in EDGE ? e.kind : "flow"})`});
    e.el.dataset.from = e.from; e.el.dataset.to = e.to;
    const tt = el("title", {}, e.el); tt.textContent = `${a.name} ${LABEL[e.kind] || e.kind} ${b.name} (${e.confidence}`
      + (e.n > 1 ? `, ${e.n} relations` : "") + ")" + (e.back ? ". It closes a cycle, so the DAG layout draws it backwards." : "")
      + (e.up ? ". It goes back to an earlier layer, so the map draws it on a lane above the columns." : ""); }
  for (const n of v.nodes) { const prop = view === "target" && n.type !== "component" && n.status === "proposed";
    const g = el("g", {class: "node" + (n.status !== "exists" && view === "current" ? " miss" : "") + (prop ? " proposed" : "") + (prop && n.tool === "terraform" ? " infra" : "") + (n.head ? " lead" : "") + (supportingOnly(n) ? " supporting" : ""), transform: `translate(${n.x},${n.y})`});
    g.dataset.id = n.id;
    // a target component takes the colour of its status; a dbt operation or model of a component is drawn as in the current view
    el("rect", {width: n.w, height: n.h, fill: prop && n.tool === "terraform" ? INFRA : view === "target" && (n.type === "component" || prop) ? (TSTAT[n.status] || "#444") : (TYPE[n.fill_type || n.type] || "#555")}, g);
    const t = el("text", {x: 8, y: 17}, g); const nm = n.name; t.textContent = nm.length > 32 ? nm.slice(0, 31) + "…" : nm;
    if ((n.claims && n.claims.length) || (n.open_items && n.open_items.length)) { const q = el("text", {x: n.w - 14, y: 17, class: "q"}, g); q.textContent = "?"; }
    const parts = partsText(n); if (parts) { const s = el("text", {x: 8, y: 32, class: "parts"}, g); s.textContent = parts; }
    const tip = el("title", {}, g); tip.textContent = `${n.name}\n${n.type} · ${n.layer}` + (n.op ? `\nwritten by ${n.op.name}` : "") + (parts ? `\n${parts}` : ""); n.el = g; }
  columnFilter(); update(); if (active) highlight(active.nodes); else if (sel) select(sel, false);
}
// The column filter: each view keeps the columns that the person hid, and the "show up to" choice.
// The view of the last change leads. The other view takes the same layers when the person moves to it:
// "show up to" goes by the layer order, and a layer is hidden when all its columns in the lead view are hidden.
const LAYER_ORDER = D.layers;   // the one order of the layers (pipewright/graph.py); each view uses part of it
const layerOf = c => String(c).split(" · ")[0];
const hiddenCols = {current: new Set(), target: new Set()}, upTo = {current: "", target: ""};
let leadCols = null;
function syncCols() {
  const from = leadCols; if (!from || from === view) return;
  const fh = VV(from).heads, th = V().heads;
  if (upTo[from] !== "") {
    const k = LAYER_ORDER.indexOf(layerOf(fh[+upTo[from]].label)); let last = -1;
    th.forEach((h, i) => { if (LAYER_ORDER.indexOf(layerOf(h.label)) <= k) last = i; });
    upTo[view] = last >= 0 ? String(last) : ""; hiddenCols[view] = new Set(th.slice(last + 1).map(h => h.label));
  } else if (!hiddenCols[from].size) {      // the lead view shows all its columns: so does this view
    hiddenCols[view] = new Set(); upTo[view] = "";
  } else {
    const has = new Set(fh.map(h => layerOf(h.label)));
    const gone = new Set([...has].filter(l => fh.filter(h => layerOf(h.label) === l).every(h => hiddenCols[from].has(h.label))));
    // a layer that the lead view has takes its state; any other layer keeps its own state
    hiddenCols[view] = new Set(th.map(h => h.label).filter(c => has.has(layerOf(c)) ? gone.has(layerOf(c)) : hiddenCols[view].has(c)));
    upTo[view] = "";
  }
}
function columnFilter() {
  syncCols();
  const off = hiddenCols[view];
  const custom = upTo[view] === "" && off.size;   // for example "Show only this layer" from a heading menu
  $("#cols").innerHTML = "<h3>Nodes</h3>" + `<select id="upto" aria-label="Show the nodes up to one map column">${custom ? '<option value="custom" selected disabled>Custom selection</option>' : ""}<option value="">Show all nodes</option>`
    + V().heads.map((h, i) => `<option value="${i}"${upTo[view] === String(i) ? " selected" : ""}>Show up to ${esc(h.label)}</option>`).join("") + "</select>"
    + V().heads.map(h => `<label><input type="checkbox" value="h:${esc(h.label)}"${off.has(h.label) ? "" : " checked"}>${esc(h.label)}</label>`).join("");
}
$("#cols").addEventListener("change", e => {
  if (e.target.id === "upto") A.upTo(e.target.value);
  else if (e.target.value && e.target.value.startsWith("h:")) A.column(e.target.value.slice(2), e.target.checked);
});
// update(): draw the shared state: show what visible() returns, then the status bar. o.fit: zoom to the result.
// o.push: true adds a browser history step (Back undoes it), false replaces the URL, absent leaves it.
function update(o = {}) {
  const f = filt(), vis = visible(G, f), on = new Set(vis.edges);
  for (const n of V().nodes) if (n.el) { n.el.style.display = vis.nodes.has(n.id) ? "" : "none"; n.el.classList.toggle("anchor", !!F.scope && (bx(F.scope.id) === n.id || F.scope.id === LAYER + n.layer)); }
  document.querySelectorAll("#map text.head").forEach(x => x.style.display = vis.cols.has(x.dataset.col) ? "" : "none");
  document.querySelectorAll("#map .grp").forEach(x => x.style.display = vis.groups.has(x.dataset.col + "|" + x.dataset.group) ? "" : "none");
  for (const e of V().edges) if (e.el) e.el.style.display = on.has(e) ? "" : "none";
  if (sel && !vis.nodes.has(sel)) clear();
  const off = sidebarOff(); $("#foff").textContent = off ? ` · ${off} off` : "";
  status(f, vis);
  if (o.fit) fit([...vis.nodes]);
  drawn = filled(mapState());
  if (o.push !== undefined && !filesOn) { const h = encodeState(mapState()); if (h !== location.hash) history[o.push ? "pushState" : "replaceState"](null, "", h); }
  return vis;
}
const sidebarOff = () => document.querySelectorAll("#toggles input:not(:checked)").length + hiddenCols[view].size;
// The actions: the only code that changes the shared state
const A = {
  upTo(i) { leadCols = view; upTo[view] = i; hiddenCols[view] = new Set(i === "" ? [] : V().heads.slice(+i + 1).map(h => h.label)); columnFilter(); update({fit: true}); },
  column(c, shown) { leadCols = view; if (shown) hiddenCols[view].delete(c); else hiddenCols[view].add(c); upTo[view] = ""; $("#upto").value = ""; update({fit: true}); },
  toggle(value, on) { if (value[0] === "t") clear();   // before the change: clear() works on the boxes on screen
    ({k: F.rel, c: F.conf, t: F.show})[value[0]][on ? "add" : "delete"](value.slice(2));
    if (value[0] === "t") { layoutControls(); render(); }   // another set of boxes: the view of the Show choice
    update({fit: value[0] === "t"}); },
  // a layer from a heading: both of its columns. mode: "upto", "from" or "only"
  layer(mode, layer) { const k = LAYER_ORDER.indexOf(layer), at = h => LAYER_ORDER.indexOf(layerOf(h.label)), heads = V().heads;
    leadCols = view; hiddenCols[view] = new Set(heads.filter(h => mode === "upto" ? at(h) > k : mode === "from" ? at(h) < k : at(h) !== k).map(h => h.label));
    upTo[view] = mode === "upto" ? String(heads.reduce((last, h, i) => at(h) <= k ? i : last, -1)) : ""; if (upTo[view] === "-1") upTo[view] = "";
    columnFilter(); update({fit: true}); },
  showAll() { clear(); leadCols = view; hiddenCols[view] = new Set(); upTo[view] = ""; F.scope = null; F.hidden = new Set(); columnFilter(); update({fit: true, push: true}); },
  explore(op, id) { clear(); F.scope = {op, id, depth: "all", access: false}; update({fit: true, push: true}); },
  depth(d) { if (F.scope) { F.scope.depth = d === "all" ? "all" : +d; update({fit: true, push: false}); } },
  access(on) { if (F.scope) { F.scope.access = on; update({fit: true, push: false}); } },
  hide(id) { if (sel === id) clear(); F.hidden.add(id); update({push: true}); },
  unhide() { F.hidden = new Set(); update({fit: true, push: true}); },
  reset() { clear(); F.scope = null; F.hidden = new Set(); update({fit: true, push: true}); },
  clearFilters() { leadCols = view; hiddenCols[view] = new Set(); upTo[view] = "";
    document.querySelectorAll("#toggles input").forEach(i => { i.checked = true; A.toggle(i.value, true); }); columnFilter(); update({fit: true}); },
};
// The status bar: what the map shows, and the controls of the exploration. #announce tells a screen reader.
function status(f, vis) {
  const d = describe(G, f, vis), sc = F.scope, off = sidebarOff();
  let h = `<b>${esc(d.scope || (d.shown === d.total ? "All nodes" : "Filtered"))}</b>`;
  if (sc && sc.op !== "nbr") h += `<select id="depth" aria-label="Steps">` + [["1", "1 step"], ["2", "2 steps"], ["3", "3 steps"], ["all", "All steps"]]
    .map(([v, l]) => `<option value="${v}"${String(sc.depth) === v ? " selected" : ""}>${l}</option>`).join("") + "</select>"
    + `<label class="acc"><input type="checkbox" id="access"${sc.access ? " checked" : ""}>access relations</label>`;
  h += `<span class="n">${d.shown} of ${d.total} ${view === "current" || V().counts.operations ? "nodes" : "components"}</span>`;
  if (d.hidden) h += `<button type="button" data-act="unhide">${d.hidden} hidden · show</button>`;
  if (off) h += `<button type="button" data-act="filters">${off} ${off === 1 ? "filter" : "filters"} · clear</button>`;
  if (sc || d.hidden) h += `<button type="button" data-act="reset">Reset view</button>`;
  const st = $("#status"); if (st.dataset.h !== h) { st.innerHTML = h; st.dataset.h = h; }
  const say = `${d.scope || "All nodes"}: ${d.shown} of ${d.total} shown`; if ($("#announce").textContent !== say) $("#announce").textContent = say;
  const m = $("#main"); m.dataset.view = view; m.dataset.scope = sc ? `${sc.op}:${sc.id}` : ""; m.dataset.visible = String(d.shown);
}
$("#status").addEventListener("change", e => { if (e.target.id === "depth") A.depth(e.target.value); if (e.target.id === "access") A.access(e.target.checked); });
$("#status").addEventListener("click", e => { const b = e.target.closest("[data-act]"); if (!b) return;
  ({unhide: A.unhide, filters: A.clearFilters, reset: A.reset})[b.dataset.act](); });
// The node menu: right-click a node (Shift+right-click keeps the browser menu). It calls the same actions.
const ctx = $("#ctx"); let ctxFor = null;
function menuItem(act, label, n, why) {
  const off = n === 0;
  return `<button type="button" role="menuitem" data-act="${act}"${off ? ` aria-disabled="true" title="${esc(why)}"` : ""}>${esc(label)}`
    + (n !== undefined ? `<span class="c">${off ? esc(why) : n}</span>` : "") + "</button>";
}
function openMenu(id, x, y) {
  const n = G.byId.get(id); if (!n) return;
  const c = counts(G, filt(), id); ctxFor = id;
  ctx.innerHTML = `<div class="hd"><b>${esc(n.name)}</b><span>${esc(String(n.type).replace(/_/g, " "))} · ${esc(n.layer)}</span></div>`
    + menuItem("up", "Show upstream", c.up, "nothing flows in") + menuItem("down", "Show downstream", c.down, "nothing flows out")
    + menuItem("nbr", "Show direct neighbours", c.nbr, "no relations") + menuItem("focus", "Focus on this node", c.focus, "no lineage")
    + menuItem("details", "View details") + '<div class="sep" role="separator"></div>'
    + menuItem("hide", "Hide node") + menuItem("reset", "Reset view", F.scope || F.hidden.size ? undefined : 0, "nothing to reset");
  showMenu(x, y);
}
function layerMenu(col, x, y) {
  const layer = layerOf(col), id = LAYER + layer, c = counts(G, filt(), id), last = LAYER_ORDER.indexOf(layer) === Math.max(...V().heads.map(h => LAYER_ORDER.indexOf(layerOf(h.label))));
  const first = LAYER_ORDER.indexOf(layer) === Math.min(...V().heads.map(h => LAYER_ORDER.indexOf(layerOf(h.label))));
  const cols = V().heads.filter(h => layerOf(h.label) === layer).length; ctxFor = id;
  ctx.innerHTML = `<div class="hd"><b>${esc(layer.toUpperCase())} layer</b><span>${cols} ${cols === 1 ? "column" : "columns"} · ${starts(G, id).length} nodes</span></div>`
    + menuItem("all", "Show all nodes") + menuItem("upto", "Show up to here", last ? 0 : undefined, "the last layer")
    + menuItem("from", "Show from here onwards", first ? 0 : undefined, "the first layer") + menuItem("only", "Show only this layer")
    + '<div class="sep" role="separator"></div>'
    + menuItem("up", "Show upstream", c.up, "nothing flows in") + menuItem("down", "Show downstream", c.down, "nothing flows out")
    + menuItem("focus", "Focus on this layer", c.focus, "no lineage")
    + '<div class="sep" role="separator"></div>' + menuItem("reset", "Reset view", F.scope || F.hidden.size ? undefined : 0, "nothing to reset");
  showMenu(x, y);
}
function showMenu(x, y) {
  ctx.hidden = false;
  const r = $("#main").getBoundingClientRect(), w = ctx.offsetWidth, h = ctx.offsetHeight;   // keep the menu inside the map
  let left = x - r.left + 2, top = y - r.top + 2;
  if (left + w > r.width - 8) left = Math.max(8, left - w - 4);
  if (top + h > r.height - 8) top = Math.max(8, r.height - h - 8);
  ctx.style.left = left + "px"; ctx.style.top = top + "px";
  (ctx.querySelector('[role=menuitem]:not([aria-disabled])') || ctx.querySelector('[role=menuitem]')).focus();
}
function closeMenu() { if (!ctx.hidden) { ctx.hidden = true; ctxFor = null; } }
function runMenu(act, id) {
  if (act in OPS) A.explore(act, id); else if (act === "details") select(id); else if (act === "hide") A.hide(id); else if (act === "reset") A.reset();
  else if (act === "all") A.showAll(); else if (["upto", "from", "only"].includes(act)) A.layer(act, id.slice(LAYER.length));
}
svg.addEventListener("contextmenu", e => {
  const g = e.target.closest(".node"), hd = e.target.closest("text.head");
  if (e.shiftKey || (!g && !hd)) { closeMenu(); return; }
  e.preventDefault(); if (g) openMenu(g.dataset.id, e.clientX, e.clientY); else layerMenu(hd.dataset.col, e.clientX, e.clientY);
});
ctx.addEventListener("click", e => { const b = e.target.closest("[data-act]"); if (!b || b.getAttribute("aria-disabled")) return; const id = ctxFor; closeMenu(); runMenu(b.dataset.act, id); });
ctx.addEventListener("keydown", e => {
  const items = [...ctx.querySelectorAll("[role=menuitem]")], i = items.indexOf(document.activeElement);
  const go = j => { items[(j + items.length) % items.length].focus(); e.preventDefault(); };
  if (e.key === "ArrowDown") go(i + 1); else if (e.key === "ArrowUp") go(i - 1); else if (e.key === "Home") go(0); else if (e.key === "End") go(items.length - 1);
  else if (e.key === "Escape" || e.key === "Tab") { closeMenu(); e.preventDefault(); }
  else return;
  e.stopPropagation();   // the map does not also take the key
});
document.addEventListener("pointerdown", e => { if (!ctx.hidden && !ctx.contains(e.target)) closeMenu(); });
window.addEventListener("blur", closeMenu);
function fit(ids) {
  const bs = ids && boxes(ids), want = V().nodes.filter(n => !bs || bs.includes(n.id)), shown = want.filter(n => !n.el || n.el.style.display !== "none");
  const ns = shown.length ? shown : want; if (!ns.length) return;   // a filter can hide part of a path: fit the part that shows
  const x0 = Math.min(...ns.map(n => n.x)) - 40, y0 = Math.min(...ns.map(n => n.y)) - 50, x1 = Math.max(...ns.map(n => n.x + n.w)) + 40, y1 = Math.max(...ns.map(n => n.y + n.h)) + 40;
  const top = $("#status").offsetHeight + 24;   // the status bar stays clear of the map
  const W = svg.clientWidth - 40 - ($("#side").classList.contains("open") ? sideW() + 10 : 0), H = svg.clientHeight - top - 20; k = Math.min(1.6, Math.max(0.15, Math.min(W / (x1 - x0), H / (y1 - y0))));
  tx = 20 + (W - (x1 - x0) * k) / 2 - x0 * k; ty = top + (H - (y1 - y0) * k) / 2 - y0 * k; apply();
}
function highlight(ids) {
  const set = new Set(boxes(ids));
  for (const n of V().nodes) n.el.classList.toggle("dim", !set.has(n.id));
  for (const e of V().edges) if (e.el) { const hot = set.has(e.from) && set.has(e.to); e.el.classList.toggle("dim", !hot); e.el.classList.toggle("hot", hot); }
}
function clear() { sel = null; active = null; $("#pathSel").value = ""; for (const n of V().nodes) n.el.classList.remove("dim", "sel");
  for (const e of V().edges) if (e.el) e.el.classList.remove("dim", "hot"); $("#side").classList.remove("open"); }
function select(id, center = true) {
  id = bx(id); const N = byId(), n = N[id];
  if (!n) {   // a target component that the DAG layout draws as the band of its models
    const ms = (V().members || {})[id], c = D[view].nodes.find(x => x.id === id); if (!ms || !c) return;
    const t = new Set(ms); for (const m of ms) for (const x of trace(G, filt(), m, focusOn ? hops : "all") || []) t.add(x);
    sel = null; active = {nodes: [...t]}; highlight([...t]); if (center) fit(ms); return side(c, N); }
  sel = id; active = null;
  // The full trace of the node: all its upstream and downstream. Focus on: only up to the chosen steps.
  const nb = trace(G, filt(), id, focusOn ? hops : "all") || new Set([id]);
  highlight([...nb]); for (const x of V().nodes) x.el.classList.toggle("sel", x.id === id);
  if (center) { const W = svg.clientWidth; tx = W / 2 - (n.x + n.w / 2) * k; ty = svg.clientHeight / 2 - (n.y + n.h / 2) * k; apply(); }
  side(n, N);
}
// Rows and the date of the last change for a data node, after its link in the side panel
const DATA = new Set(["table", "view", "dynamic_table", "stream"]), MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const YEAR = String(D.generated || "").slice(0, 4);
function day(s) { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s || ""); return m ? `${+m[3]} ${MON[+m[2] - 1]}${m[1] !== YEAR ? " " + m[1] : ""}` : ""; }
function rowsText(r) { return r === 0 ? "empty" : r === 1 ? "1 row" : r < 10000 ? r.toLocaleString("en-AU") + " rows"
  : r < 1e6 ? (r / 1e3).toFixed(r < 1e5 ? 1 : 0) + "K rows" : r < 1e9 ? (r / 1e6).toFixed(1) + "M rows" : (r / 1e9).toFixed(1) + "B rows"; }
function mb(b) { b = b || 0; return b >= 1e9 ? (b / 1e9).toFixed(2) + " GB" : b >= 1e6 ? (b / 1e6).toFixed(1) + " MB" : b >= 1e3 ? Math.round(b / 1e3) + " KB" : b + " B"; }
function facts(n) {
  if (n && n.type === "stage" && n.landing) { const l = n.landing, f = (l.files || 0).toLocaleString("en-AU"), d = day(l.newest);
    return [`${l.files === 1 ? "1 file" : f + " files"}${d ? " · last " + d : ""}`,
            `${f} files, ${mb(l.bytes)}; ${String(l.oldest || "").slice(0, 10)} to ${String(l.newest || "").slice(0, 10)} (UTC), from LIST @stage`]; }
  if (!n || !DATA.has(n.type)) return ["", ""];
  const has = n.rows !== null && n.rows !== undefined, d = day(n.last_altered), changed = n.type === "view" ? "defined" : "changed";
  const short = [has ? rowsText(n.rows) : n.type === "view" ? "" : "rows not known", d ? `${changed} ${d}` : ""].filter(Boolean).join(" · ");
  const full = [has ? `${n.rows.toLocaleString("en-AU")} ${n.rows === 1 ? "row" : "rows"} (${n.rows_basis === "profile" ? "data profile, exact" : "table metadata"})` : "",
                n.last_altered ? `${changed} ${String(n.last_altered).slice(0, 10)}` : ""].filter(Boolean).join("; ");
  return [short, full];
}
// The files in a stage, from LIST @stage, and for each folder if code can read it
const MARK = {named: "a path in code names this folder", maybe: "a reference gives no path, so it can read this folder", no: "no code in the evidence can read this folder"};
function landing(l) {
  const fs = l.folders || [];
  let h = `<div class="row">${(l.files || 0).toLocaleString("en-AU")} files · ${esc(mb(l.bytes))}`
    + `${l.days_with_files ? ` · new files on ${l.days_with_files} days` : ""}</div>`
    + `<div class="row"><b>First → last</b>${esc(String(l.oldest || "").slice(0, 10))} → ${esc(String(l.newest || "").slice(0, 10))} (UTC)</div>`;
  if (fs.length) h += `<table class="cols files"><thead><tr><th>Folder</th><th>Files</th><th>Last (UTC)</th><th>Days</th><th>Read</th></tr></thead><tbody>`
    + fs.map(f => `<tr><td>${f.folder === "." ? "<i>top level</i>" : esc(f.folder)}</td><td>${(f.files || 0).toLocaleString("en-AU")}</td><td class="t">${esc(String(f.last || "").slice(0, 10))}</td>`
      + `<td>${f.days ?? ""}</td><td title="${esc(MARK[f.read_by_code] || "")}">${esc(f.read_by_code || "")}</td></tr>`).join("") + "</tbody></table>"
    + (l.folders_total > fs.length ? `<div class="note">${fs.length} of ${l.folders_total} folders, the largest first.</div>` : "");
  return h + '<div class="note">From LIST @stage: names, sizes and dates only, no file content. Read: "named" when a path in code names the folder, '
    + '"maybe" when a reference gives no path, "no" when no code can read it. Point at a mark for its meaning.</div>';
}
const link = (id, label, v) => `<span class="link" data-go="${esc(id)}" data-view="${v || view}">${esc(label)}</span>`;
// A small button after a relation link: it opens the related node in its source system. The name still moves the map.
const openIn = n => { const l = ((n || {}).links || [])[0]; if (!l) return "";
  return `<a class="out" href="${esc(l.url)}" target="_blank" rel="noopener noreferrer" title="${esc(l.label)}" aria-label="${esc(l.label)}">${esc(l.system)} ↗</a>`; };
// The inspector sections fold, as the panels of the left nav do. sec(): one section. o.open: the default (true when absent),
// o.n: the count after the title, o.hint: a short fact that shows when the section is closed.
// The choice of the person wins over the default, also for the next node. The key is the view and the title without the count,
// because the defaults of the two views are not the same (Plan items).
const choice = new Map(), ck = t => view + "|" + t;
function sec(title, body, o = {}) {
  if (!body) return "";
  const open = choice.has(ck(title)) ? choice.get(ck(title)) : o.open !== false;
  return `<details class="sec" data-sec="${esc(title)}"${open ? " open" : ""}><summary>${esc(title)}${o.n !== undefined ? ` (${o.n})` : ""}`
    + (o.hint ? `<span class="hint"> · ${esc(o.hint)}</span>` : "") + `</summary>${body}</details>`;
}
const subh = (t, n) => `<div class="subh">${esc(t)}${n !== undefined ? ` (${n})` : ""}</div>`;
const row = (k, v) => `<div class="row"><b>${esc(k)}</b>${esc(v)}</div>`;
const rows = rs => rs.filter(r => r[1] !== null && r[1] !== undefined && r[1] !== "").map(r => row(r[0], r[1])).join("");
// The target repositories (SCOPE.yml target): a component that only the supporting repository builds shows muted
const repoRole = name => ((D.target.repositories || []).find(r => r.name === name) || {}).role;
function supportingOnly(n) { return (n.repositories || []).length > 0 && n.repositories.every(r => repoRole(r) === "supporting"); }
// The neighbours of a node: upstream is where its data or access comes from, downstream is where it goes
const UP = ["Reads from", "Written by", "Reads files from", "Receives from", "Uses", "Reached through", "Run by"];
const DOWN = ["Read by", "Writes to", "Read by a stage", "Flows to", "Used by", "Gives access to", "Runs"];
const LONG = 8;   // a relation section with more links than this starts closed
// A merged box (DAG layout): the operation that writes the object of the box, as its own section
function opSec(n) {
  const o = n.op; if (!o) return "";
  const ff = o.file && o.file !== n.file ? fileList([o.file]) : null;
  const code = (o.code || []).map(c => `<div class="row">${esc(c.repo)}: ${c.url ? `<a class="ref" href="${esc(c.url)}" target="_blank" rel="noopener noreferrer"><code>${esc(c.path)}</code> ↗</a>` : `<code>${esc(c.path)}</code>`}</div>`).join("");
  const refs = [...(o.refs || []).map(r => `<div class="row"><code>ref('${esc(r)}')</code></div>`),
    ...(o.sources || []).map(x => `<div class="row"><code>source('${x.split(".").map(esc).join("', '")}')</code></div>`)].join("");
  return sec("Operation", `<div class="row"><b>${esc(o.name)}</b><span class="pill ${esc(o.status)}">${esc(o.status)}</span></div>`
    + rows([["Kind", o.op_kind], ["Load mode", o.mode], ["Built by", (o.built_by || []).join("; ")]])
    + (o.story ? `<div class="story">${esc(o.story.summary)}</div>` : "") + (code ? subh("Code", o.code.length) + code : "")
    + (ff ? subh("File") + ff.body : "") + (refs ? subh("Refs", (o.refs || []).length + (o.sources || []).length) + refs : "")
    + '<div class="note">The DAG layout draws the operation and the one object that it writes as one box. Layers shows them apart.</div>');
}
// A group box (Overview of the current view): its nodes by type, and the relations to other groups with their counts
function groupSide(n, N) {
  let h = `<span class="x" id="close">×</span><h2>${esc(n.group)}</h2><div class="meta">${n.members.length} nodes · ${esc(n.col)}</div>`;
  h += `<div class="keys">${rows(Object.entries(n.types).map(([t, k]) => [t.replace(/_/g, " "), k]))}</div>`;
  const B = Object.fromEntries(D[view].nodes.map(x => [x.id, x]));
  h += sec("Nodes", n.members.map(id => `<span class="link" data-go="${esc(id)}" data-view="${view}" data-layout="layers">${esc(B[id].name)}`
    + `<span class="fact"> · ${esc(B[id].type)}</span></span>`).join(""), {n: n.members.length, open: n.members.length <= LONG});
  const rel = (title, out) => { const es = V().edges.filter(e => (out ? e.from : e.to) === n.id);
    return sec(title, es.map(e => link(out ? e.to : e.from, `${N[out ? e.to : e.from].name} · ${(SIDE[e.kind] || [e.kind, e.kind])[out ? 0 : 1].toLowerCase()} · ${e.n}`)).join(""), {n: es.length}); };
  return h + rel("Upstream", false) + rel("Downstream", true) + '<div class="note">A link to a node opens it in the Layers layout.</div>';
}
// The inspector of a node. The order follows the questions of a person: what is it (the header, which does not fold),
// is something wrong, where does it sit, is it verified, what happens to it in the target, and then the reference.
function side(n, N) {
  if (n.type === "group") return sideHtml(groupSide(n, N));
  const cur = view === "current";
  let h = `<span class="x" id="close">×</span><h2>${esc(n.name)}</h2><div class="meta"><span class="pill ${esc(n.status)}">${esc(n.status)}</span>`
    + `${esc(n.type)} · ${esc(n.layer)}${n.op_kind ? " · " + esc(n.op_kind) : ""}${n.op ? " · with its operation" : ""}${cur ? openIn(n) : ""}</div>`;
  const cols = cur && DATA.has(n.type) ? (n.columns || []) : [];
  if (cols.length) {
    const t = tab === "columns" ? "columns" : "overview";
    h += `<div class="tabs" role="tablist">` + [["overview", "Overview"], ["columns", `Columns (${cols.length})`]].map(([k, l]) =>
      `<button type="button" role="tab" data-tab="${k}" aria-selected="${t === k}">${l}</button>`).join("") + "</div>";
    if (t === "columns") return sideHtml(h + columns(n, cols));
  }
  if (cur) {
    if (n.description) h += `<div class="story">${esc(n.description.text)}</div>`
      + `<div class="fact${n.description.basis ? " gen" : ""}"${n.description.basis ? ` title="Basis: ${esc(n.description.basis.join("; "))}"` : ""}>${esc(n.description.source)}</div>`;
    const nrows = n.rows === null || n.rows === undefined ? null : `${n.rows.toLocaleString("en-AU")} (${n.rows_basis === "profile" ? "data profile, exact" : "table metadata"})`;
    const keys = rows([["Full name", n.fq], ["Rows", nrows], ["Last changed", n.last_altered && String(n.last_altered).slice(0, 10)],
      ["Load mode", n.mode], ["Reads in 90 days", n.reads_90d], ["Last read", n.last_read]]);
    if (keys) h += `<div class="keys">${keys}</div>`;
    h += sec("Issues", n.claims.map(c => `<div class="claim"><span class="pill ${c.class}">${c.class}</span>${esc(c.statement)}</div>`).join("")
      + n.findings.map(f => `<div class="claim"><span class="pill FINDING">FINDING</span>${esc(D.claims[f]?.statement)}</div>`).join(""), {n: n.claims.length + n.findings.length});
  }
  // the relations, in two sections
  const groups = {}, shown = new Set();
  for (const e of V().edges) { if (e.from === n.id) (groups[(SIDE[e.kind] || [e.kind])[0]] ||= []).push([e.to, e.confidence]);
                               if (e.to === n.id) (groups[(SIDE[e.kind] || [, e.kind])[1]] ||= []).push([e.from, e.confidence]); }
  const relRow = ([id, c]) => { const [f, full] = cur ? facts(N[id]) : ["", ""];
    if (f) shown.add(N[id].rows_basis === "profile" ? "profile" : "metadata");
    return `<div class="rel"><span class="link" data-go="${esc(id)}" data-view="${view}"${full ? ` title="${esc(full)}"` : ""}>${esc(N[id]?.name)}${c === "observed" ? "" : "  · " + esc(c)}`
      + (f ? `<span class="fact"> · ${esc(f)}</span>` : "") + "</span>" + openIn(N[id]) + "</div>"; };
  const rel = (title, names) => { const gs = Object.keys(groups).filter(g => names.includes(g)).sort((a, b) => names.indexOf(a) - names.indexOf(b));
    const k = gs.reduce((s, g) => s + groups[g].length, 0);
    return sec(title, gs.map(g => subh(g, groups[g].length) + groups[g].map(relRow).join("")).join(""), {n: k, open: k <= LONG}); };
  const other = Object.keys(groups).filter(g => !UP.includes(g) && !DOWN.includes(g));   // a relation kind that the map does not name yet
  const relations = rel("Upstream", [...UP, ...other]) + rel("Downstream", DOWN);
  const tr = traceLinks(n), traces = tr ? sec("Traces", tr.body, tr) : "";
  const fl = fileList(cur ? [...new Set(n.moves.flatMap(t => (D.target.nodes.find(x => x.id === t) || {}).files || []))] : n.files || []);
  if (cur) {
    h += opSec(n) + relations + traces;
    if (n.story) h += sec("What it does", `<div class="story">${esc(n.story.summary)}</div><ol class="steps">`
      + n.story.steps.map(s => `<li>${esc(s.text)}${s.confidence !== "observed" ? ` <span class="conf">${esc(s.confidence)}</span>` : ""}`
        + (s.ref ? `<div class="fact">${s.url ? `<a class="ref" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.ref)} ↗</a>` : esc(s.ref)}</div>` : "") + "</li>").join("") + "</ol>");
    h += sec("Moves to the target", n.moves.length ? n.moves.map(t => link(t, D.target.nodes.find(x => x.id === t)?.name || t, "target")).join("") : '<div class="row">No target component replaces it.</div>',
      n.moves.length > 1 ? {n: n.moves.length} : {});
    h += planItems(n, false) + (fl ? sec("Proposed files", fl.body, {n: fl.n, open: false}) : "");
    if (n.landing) h += sec("Files (stage listing)", landing(n.landing), {open: false, hint: `${(n.landing.files || 0).toLocaleString("en-AU")} files · ${mb(n.landing.bytes)}`});
    const code = n.code.map(c => `<div class="row">${esc(c.repo)}: ${c.url ? `<a class="ref" href="${esc(c.url)}" target="_blank" rel="noopener noreferrer"><code>${esc(c.path)}</code> ↗</a>` : `<code>${esc(c.path)}</code>`}${c.branch ? " @" + esc(c.branch) : ""}</div>`).join("");
    const ls = n.links || [];
    h += sec("Open in", ls.map(l => `<a class="ext" href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.label)} ↗</a><div class="fact">${esc(l.system)}${l.note ? " · " + esc(l.note) : ""}</div>`).join("")
      + (code ? subh("Code", n.code.length) + code : "") + (ls.length ? '<div class="note">A link opens the source system. That system decides your access.</div>' : ""),
      {n: ls.length + n.code.length, open: false, hint: [...new Set(ls.map(l => l.system))].join(", ")});
    const note = shown.size ? `<div class="note">Rows, files and dates come from ${shown.has("profile") ? "the data profile" + (shown.has("metadata") ? " and the database metadata" : "") : "the database metadata"}`
      + ` that ASSESS read on ${esc(day(D.generated) || "?")}. Point at a link to see the exact numbers.</div>` : "";
    h += sec("Details", rows([["Layer basis", n.layer_basis], ["Created", n.created], ["Evidence records", n.evidence]]) + note, {open: false});
  } else if (n.tool === "terraform") {   // a Terraform object of the target, from the .tf files of a component (pipewright/targetview.py)
    const c = D.target.nodes.find(x => x.id === n.component), O = (D.target.infra || {}).objects || {}, A = n.attrs || {}, gs = n.grants || [];
    const why = n.status === "built" ? `ASSESS found the object: ${(n.built_by || []).join("; ")}` : "The Terraform file of the component makes it. ASSESS has not found the object yet.";
    const wh = A.warehouse && O[A.warehouse];
    h += `<div class="keys">${rows([["Status", why], ["Full name", n.fq], ["Terraform", n.address],
      ["Warehouse", A.warehouse && A.warehouse + (wh ? ` (${[(wh.attrs || {}).warehouse_size, wh.status].filter(Boolean).join(", ")})` : "")],
      ...Object.entries(A).filter(([kk]) => kk !== "warehouse" && kk !== "comment" && !(kk === "sql_statement" && n.runs_dbt)).map(([kk, v]) => [kk.replace(/_/g, " "), v])])}</div>`;
    if (A.comment) h += `<div class="story">${esc(A.comment)}</div>`;
    if (n.runs_dbt) h += sec("Runs dbt", rows([["Project", n.runs_dbt.project], ["Args", n.runs_dbt.args]]) + (n.runs_dbt.note ? `<div class="note">${esc(n.runs_dbt.note)}</div>` : "")
      + '<div class="note">A "runs" line goes to each component whose dbt operations this command builds.</div>');
    h += sec("Grants", gs.map(g => `<div class="row" title="${esc(g.address)}">${esc(g.text)}</div>`).join(""), {n: gs.length});
    const roles = [...new Set(gs.map(g => g.text.split(": ").pop()).concat(A.default_role ? [A.default_role] : []))].filter(r => O[r]);
    h += sec("Roles in Terraform", roles.map(r => subh(`${r} · ${O[r].status}`) + (O[r].privileges || []).map(p => `<div class="row">${esc(p)}</div>`).join("")).join(""), {n: roles.length, open: false});
    if (c) h += sec("Component", link(c.id, c.name));
    const ff = fileList([n.file]); if (ff) h += sec("File", (n.line ? `<div class="fact">line ${esc(n.line)}</div>` : "") + ff.body);
    h += relations;
  } else if (n.type !== "component") {   // a dbt operation, model or input of the target, from the files of a component
    const c = D.target.nodes.find(x => x.id === n.component), ff = fileList(n.file ? [n.file] : []);
    const why = n.status === "built" ? `ASSESS found the model: ${(n.built_by || []).join("; ")}`
      : n.status === "proposed" ? "The file of the component shows it. ASSESS has not found the model yet." : "";
    h += `<div class="keys">${rows([["Status", why], ["Materialised", n.materialized], ["Repository", n.repo],
      ["Input", {source: "a dbt source: a raw table", seed: "a dbt seed that the component lists", ref: "a model that no target component lists"}[n.input_kind]]])}</div>`;
    h += opSec(n);
    if (c) h += sec("Component", link(c.id, c.name));
    if (ff) h += sec("File", ff.body);
    h += sec("Refs", [...(n.refs || []).map(r => `<div class="row"><code>ref('${esc(r)}')</code></div>`),
      ...(n.sources || []).map(s => `<div class="row"><code>source('${s.split(".").map(esc).join("', '")}')</code></div>`)].join(""),
      {n: (n.refs || []).length + (n.sources || []).length});
    h += relations;
  } else {   // a target component: the repository that builds it, then its plan items and files, as they are the work
    const built = (n.repositories || []).map(r => r + (repoRole(r) ? ` (${repoRole(r)})` : ""));
    if (built.length) h += `<div class="keys">${rows([["Built in", built.join("; ")]])}</div>`;
    h += planItems(n, true) + (fl ? sec("Proposed files", fl.body, {n: fl.n}) : "") + traces + relations;
    h += sec("Replaces", n.moves_from.map(c => link(c, D.current.nodes.find(x => x.id === c)?.name || c, "current")).join(""), {n: n.moves_from.length, open: n.moves_from.length <= LONG});
  }
  sideHtml(h);
}
// The plan items of a node. A node that no item lists or contains gets the items that change something upstream of it ("affected").
function planItems(n, open) {
  if (!n.items.length) return "";
  const by = {}; for (const i of n.items) { const r = (D.items[i] || {}).readiness; if (r) by[r] = (by[r] || 0) + 1; }
  const up = n.cover === "affected";
  return sec("Plan items", (up ? '<div class="fact">No plan item lists this node. These items change nodes upstream of it.</div>' : "") + n.items.map(i => item(i)).join(""),
    {n: n.items.length, open, hint: (up ? "upstream · " : "") + Object.entries(by).map(([r, k]) => `${k} ${r}`).join(", ")});
}
// sideHtml(): show a panel in the inspector. The card and path panels still use <h3> headings:
// each one and what follows it becomes a section, open by default.
function sideHtml(h) {
  const s = $("#side"); s.innerHTML = h;
  for (const h3 of [...s.querySelectorAll(":scope > h3")]) {
    const key = h3.textContent.replace(/\s*\(\d+[^)]*\)$/, ""), d = document.createElement("details"), sm = document.createElement("summary");
    d.className = "sec"; d.dataset.sec = key; sm.textContent = h3.textContent; d.appendChild(sm);
    while (h3.nextSibling && h3.nextSibling.nodeName !== "H3" && h3.nextSibling.nodeName !== "DETAILS") d.appendChild(h3.nextSibling);
    d.open = choice.has(ck(key)) ? choice.get(ck(key)) : true; h3.replaceWith(d);
  }
  s.classList.add("open");
}
// A click on a summary is the choice of the person. (The toggle event also comes when the page sets "open".)
$("#side").addEventListener("click", e => { const sm = e.target.closest("details.sec > summary"); if (sm) choice.set(ck(sm.parentElement.dataset.sec), !sm.parentElement.open); });
function columns(n, cols) {
  const sc = n.schema || {}, det = sc.details || {}, typed = cols.some(c => det[c]);
  let h = "";
  if (typed) {
    const tt = String(sc.table_type || n.type).toLowerCase().replace(/^base /, ""), isView = tt.includes("view");
    const parts = [tt.charAt(0).toUpperCase() + tt.slice(1), sc.transient ? "transient" : "",
      sc.retention_days !== null && sc.retention_days !== undefined && !isView ? `${sc.retention_days}-day Time Travel` : "",
      isView ? "" : sc.clustering_key ? `clustered by ${sc.clustering_key}` : "no clustering key"].filter(Boolean);
    const nn = cols.filter(c => det[c] && det[c].nullable === false).length;
    h += `<div class="summary">${esc(parts.join(" · "))}<br>${cols.length} columns · ${nn} NOT NULL${sc.comment ? "<br>" + esc(sc.comment) : ""}</div>`;
  }
  if (cols.length > 15) h += `<input id="colq" type="search" placeholder="Filter ${cols.length} columns: name, type or comment" autocomplete="off" aria-label="Filter the columns">`;
  h += `<table class="cols"><thead><tr><th>#</th><th>Column</th>${typed ? "<th>Type</th><th>Null</th>" : ""}</tr></thead><tbody>`
    + cols.map((c, i) => { const d = det[c] || {}, extra = [d.default ? "default " + d.default : "", d.comment || ""].filter(Boolean);
      return `<tr data-col="${esc([c, d.type, d.comment].filter(Boolean).join(" ").toLowerCase())}"><td class="n">${i + 1}</td>`
        + `<td>${esc(c)}${extra.length ? `<div class="sub">${esc(extra.join(" · "))}</div>` : ""}</td>`
        + (typed ? `<td class="t">${esc(d.type || "")}</td><td>${d.nullable === false ? "no" : d.type ? "yes" : ""}</td>` : "") + "</tr>"; }).join("")
    + "</tbody></table>";
  h += `<div class="note">${typed ? "The schema comes from the database metadata (INFORMATION_SCHEMA), in table order."
    : "Column names from the database metadata, in table order. The types are not in this run: run discover_db.py again to add them."}`
    + ` A data profile adds nulls, distinct counts and keys for each column. Drag the left edge of this panel to make it wider.</div>`;
  return h;
}
function item(i) { const it = D.items[i]; if (!it) return `<div class="row">${esc(i)}</div>`;
  const r = it.readiness.split(" ")[0];
  return `<div class="claim"><b class="link inline" data-card="${esc(i)}">${esc(i)}</b> <span class="pill ${r}">${esc(it.readiness)}</span><span class="pill">${esc(it.gap)}</span> phase ${it.phase}${it.phase_title ? ": " + esc(it.phase_title) : ""}<br>${esc(it.target)}<br><span class="sub">Approach: ${esc(it.approach)}</span></div>`; }
// The proposal files of the target components (D.files): a list in the inspector, and a read-only tab for each open file
function fileList(refs) {
  const fs = refs.filter(r => D.files && D.files[r]); if (!fs.length) return null;
  return {n: fs.length, body: fs.map(r => { const f = D.files[r];
    return `<button type="button" class="filebtn" data-file="${esc(r)}"${f.missing ? " disabled" : ""}><b>${esc(f.name)}</b>`
      + `<span>${esc(f.missing ? "not found: " + f.ref : f.folder + " · " + f.dir)}</span></button>`; }).join("")
    + '<div class="note">A file opens on the Files tab, read-only.</div>'};
}
// The Files page (#files&f=<ref>): the left panel shows the files as a folder tree (filesTree), the main area
// shows one file, read-only. The map keeps its state: a map tab returns to it as it was (mapHash).
let filesOn = false, mapHash = "#current";
const fileHash = ref => "#files&f=" + encodeURIComponent(ref);
const proposalRefs = () => Object.keys(D.files).filter(r => !D.files[r].extra);
function filesNav(cur) {
  return `<div class="panel"><h1>Files</h1><div class="sub">${proposalRefs().length} files that show the proposal. Read-only.</div>`
    + `<div class="sub key">named by the proposal</div></div>`
    + `<div class="panel ftree" aria-label="Folders">${filesTree(cur)}</div>`;
}
// The folder tree: the dbt project around the proposal files (what dbt reads), and the other
// proposal files. One branch for each folder of SCOPE.yml, then its subfolders, then the files, as in an editor.
// A branch on the way to a proposal file or to the open file is open; the others are closed. A dot marks a file
// that the proposal names, and its title gives the components. The filter keeps the files whose path has the text.
let treeQ = "";
const CODE_EXT = /\.(sql|py|ya?ml|json|jinja)$/i;
const ICON_CODE = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 4 2 8l4 4M10 4l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
const ICON_FILE = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 1.5h5l3 3v10H4z" fill="none" stroke="currentColor" stroke-width="1.3"/></svg>';
function filesTree(cur) {
  const tree = {dirs: {}, files: []}, at = parts => parts.reduce((n, p) => n.dirs[p] = n.dirs[p] || {dirs: {}, files: []}, tree);
  const split = (folder, dir) => [folder || "?", ...(dir && dir !== "." ? dir.split("/") : [])];
  for (const d of D.dirs || []) { const [folder, rel] = [d.slice(0, d.indexOf(":")), d.slice(d.indexOf(":") + 1)]; at(split(folder, rel)); }
  for (const r of Object.keys(D.files)) { const f = D.files[r]; at(split(f.folder, f.dir)).files.push(r); }
  const comps = r => D.target.nodes.filter(n => (n.files || []).includes(r)).map(n => n.name);
  const has = (n, test) => n.files.some(test) || Object.values(n.dirs).some(c => has(c, test));
  const byName = (a, b) => a.localeCompare(b, undefined, {sensitivity: "base"});
  const leaf = (r, depth) => { const f = D.files[r], c = comps(r);
    return `<a href="${esc(fileHash(r))}" class="tf${f.extra ? "" : " prop"}" data-path="${esc(((f.dir && f.dir !== "." ? f.dir + "/" : "") + f.name).toLowerCase())}" style="--d:${depth}"`
      + `${r === cur ? ' aria-current="page"' : ""} title="${esc(c.length ? "In the proposal: " + c.join("; ") : f.ref)}">`
      + `<i>${CODE_EXT.test(f.name) ? ICON_CODE : ICON_FILE}</i><span>${esc(f.name)}</span></a>`; };
  const walk = (n, depth) => Object.keys(n.dirs).sort(byName).map(k => { const c = n.dirs[k];
      const open = has(c, r => !D.files[r].extra || r === cur);
      const kids = walk(c, depth + 1) + c.files.sort((a, b) => byName(D.files[a].name, D.files[b].name)).map(r => leaf(r, depth + 1)).join("");
      return `<details class="td"${open ? " open" : ""}><summary style="--d:${depth}">${esc(k)}</summary>${kids || `<div class="te" style="--d:${depth + 1}">empty</div>`}</details>`; }).join("");
  return `<input id="treeQ" type="search" placeholder="Filter files" aria-label="Filter files" autocomplete="off" value="${esc(treeQ)}">`
    + `<div class="tt">${walk(tree, 0)}</div>`;
}
function filterTree() {
  const q = treeQ.trim().toLowerCase(), root = $("#filesnav .tt"); if (!root) return;
  root.querySelectorAll(".tf").forEach(a => a.hidden = !!q && !a.dataset.path.includes(q));
  [...root.querySelectorAll("details.td")].reverse().forEach(d => {   // the deepest branches first
    const any = !!d.querySelector(".tf:not([hidden])"); d.hidden = !!q && !any; if (q && any) d.open = true; });
}
function showFiles(ref) {
  const refs = proposalRefs(); if (!refs.length) return;
  if (!filesOn) mapHash = encodeState(mapState());
  if (!D.files[ref]) ref = refs[0];
  filesOn = true; closeMenu();
  document.querySelectorAll(".shell-top nav a").forEach(a => a.dataset.tab === "files" ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  $("#hud").hidden = true; const nav = $("#filesnav"); nav.innerHTML = filesNav(ref); nav.hidden = false;
  const f = D.files[ref];
  let body;
  if (f.missing) body = `<header><div><b>${esc(f.name)}</b><span>${esc(f.ref)}</span></div></header><div class="trunc">The file is not found. Check the path in TARGET.yml.</div>`;
  else { const lines = f.text.split("\n"); if (lines.length > 1 && lines[lines.length - 1] === "") lines.pop();
    body = `<header><div><b>${esc(f.name)}</b><span>${esc(f.ref)}${f.at ? " · " + esc(f.at) : ""}</span></div><span class="tag">read-only · ${f.lines} lines</span>`
      + `<button type="button" class="copy" data-copy-file="${esc(ref)}">Copy</button></header>`
      + (f.truncated ? '<div class="trunc">The file is long. The page shows only its first part.</div>' : "")
      + `<pre class="code" tabindex="0" aria-label="${esc(f.name)}, ${f.lines} lines"><code>${lines.map(l => `<span class="l">${esc(l) || " "}</span>`).join("")}</code></pre>`; }
  $("#doc").innerHTML = body; $("#doc").hidden = false; filterTree();
  $("#filesnav [aria-current=page]")?.scrollIntoView({block: "nearest"});
}
document.addEventListener("input", e => { if (e.target.id === "treeQ") { treeQ = e.target.value; filterTree(); } });
function hideFiles() {
  filesOn = false; $("#doc").hidden = true; $("#filesnav").hidden = true; $("#hud").hidden = false;
  document.querySelectorAll(".shell-top nav a").forEach(a => a.dataset.tab === view ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
}
document.addEventListener("click", e => {
  const fb = e.target.closest("#side .filebtn"); if (fb) { location.hash = fileHash(fb.dataset.file); return; }
  const mt = e.target.closest('.shell-top nav a[data-tab="current"], .shell-top nav a[data-tab="target"]');
  if (mt && filesOn) { e.preventDefault(); location.hash = decodeState(mapHash).view === mt.dataset.tab ? mapHash : "#" + mt.dataset.tab; return; }   // the map as it was
  const cp = e.target.closest("#doc [data-copy-file]"); if (cp) { navigator.clipboard?.writeText(D.files[cp.dataset.copyFile].text); cp.textContent = "Copied"; setTimeout(() => cp.textContent = "Copy", 1500); }
});
function setView(v, then, st) { view = v; sel = null; active = null; closeMenu();
  F.scope = st ? st.scope : null; F.hidden = st ? st.hidden : new Set();   // the exploration holds node IDs of one view
  document.querySelectorAll(".shell-top nav a").forEach(a => a.dataset.tab === v ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  document.querySelectorAll("#pipes .menu a").forEach(a => a.hash = v);   // another pipeline opens in the same view
  $("#side").classList.remove("open"); $("#paths").style.display = v === "current" ? "" : "none"; stats(); layoutControls(); render();
  update({fit: true, push: false}); if (then) select(then); }
function stats() { const c = V().counts;
  $("#stats").textContent = view === "current" ? `${c.nodes} nodes · ${c.edges} edges (${c.edges_by_confidence.observed} observed, ${c.edges_by_confidence.resolved} resolved, ${c.edges_by_confidence.inferred} inferred)`
    : `${c.nodes} components · ${c.flows} stated flows · ${c.current_placed} of ${c.current_nodes} current nodes placed`
      + (c.operations ? ` · ${c.operations} dbt operations (${c.built} built)` : "")
      + (D.target.infra ? ` · ${D.target.infra.counts.objects || 0} Terraform objects (${D.target.infra.counts.built || 0} built)` : "")
      + (D.target.read_at || []).map(r => ` · ${r.name} ${r.read === "git" ? "at " + r.resolved + " (" + r.commit + ")" : "from the working copy"}`).join(""); }
// The layout switch and the Focus toggle (left panel). They work in both views, and the URL keeps them (encodeState).
const mapState = () => ({view, scope: F.scope, hidden: F.hidden, layout, lines, focus: focusOn, hops});
function layoutControls() {
  document.querySelectorAll('#layout input[name="layout"]').forEach(i => i.checked = i.value === layout);
  document.querySelectorAll('#layout input[name="lines"]').forEach(i => i.checked = i.value === lines);
  $("#focus").checked = focusOn; $("#hops").value = String(hops); $("#hops").disabled = !focusOn;
  const L = (viewData(view).layouts || {})[layout], c = L && (lines === "right" && L.right ? L.right.crossings : L.crossings);   // the lines on screen
  $("#layoutNote").textContent = c === undefined ? "" : `${c} ${c === 1 ? "crossing" : "crossings"} of relations`
    + (layout === "dag" ? ` · ${L.ranks} ranks · ${Object.keys(L.merge || {}).length} operations merged with the object that they write` : "");
}
$("#layout").addEventListener("change", e => {
  if (e.target.name === "layout") { clear(); layout = e.target.value; upTo.current = upTo.target = ""; layoutControls(); render(); update({fit: true, push: true}); }
  else if (e.target.name === "lines") { clear(); lines = e.target.value; layoutControls(); render(); update({fit: true, push: true}); }
  else if (e.target.id === "focus") { focusOn = e.target.checked; layoutControls(); if (sel) select(sel, false); update({push: false}); }
  else if (e.target.id === "hops") { hops = e.target.value === "all" ? "all" : +e.target.value; if (sel) select(sel, false); update({push: false}); }
});

document.addEventListener("input", e => { if (e.target.id !== "colq") return; const q = e.target.value.trim().toLowerCase();
  document.querySelectorAll("#side .cols tbody tr").forEach(r => r.hidden = !!q && !r.dataset.col.includes(q)); });
document.addEventListener("click", e => {
  const tb = e.target.closest("#side [data-tab]"); if (tb) { tab = tb.dataset.tab; const N = byId(); if (N[sel]) side(N[sel], N); return; }
  const tp = e.target.closest("#side [data-path]"); if (tp) { if (view !== "current") setView("current"); ps.value = tp.dataset.path; ps.dispatchEvent(new Event("change")); return; }
  const go = e.target.closest("[data-go]"); if (go) { const id = go.dataset.go, v = go.dataset.view;
    if (go.dataset.layout && go.dataset.layout !== layout) { clear(); layout = go.dataset.layout; layoutControls(); if (v === view) { render(); update({fit: true, push: true}); } }
    if (v !== view) setView(v, id); else select(id); return; }
  if (e.target.id === "close") return clear();
  const cd = e.target.closest("[data-card]"); if (cd) { showCard(cd.dataset.card); $("#results").innerHTML = ""; $("#search").value = ""; return; }
  const r = e.target.closest("#results div[data-id]"); if (r) { select(r.dataset.id); $("#results").innerHTML = ""; $("#search").value = ""; return; }
});
svg.addEventListener("click", e => { const n = e.target.closest(".node"); if (n) select(n.dataset.id, false); });
svg.addEventListener("dblclick", e => { zoomAt(e.clientX, e.clientY, 1.6); });
let drag = null;
svg.addEventListener("mousedown", e => { if (e.button !== 0 || e.target.closest(".node")) return; drag = {x: e.clientX - tx, y: e.clientY - ty, moved: false}; svg.classList.add("drag"); });
window.addEventListener("mousemove", e => { if (!drag) return; tx = e.clientX - drag.x; ty = e.clientY - drag.y; drag.moved = true; apply(); });
window.addEventListener("mouseup", e => { if (drag && !drag.moved && !e.target.closest(".node") && e.target.closest("#map")) clear(); drag = null; svg.classList.remove("drag"); });
function zoomAt(cx, cy, f) { const r = svg.getBoundingClientRect(); cx -= r.left; cy -= r.top; const nk = Math.min(4, Math.max(0.1, k * f)); tx = cx - (cx - tx) * nk / k; ty = cy - (cy - ty) * nk / k; k = nk; apply(); }
svg.addEventListener("wheel", e => { e.preventDefault(); closeMenu(); zoomAt(e.clientX, e.clientY, Math.exp(-e.deltaY * 0.0015)); }, {passive: false});
window.addEventListener("keydown", e => { if (e.key !== "Escape") return; if (!ctx.hidden) return closeMenu(); clear(); fit(); });

$("#search").addEventListener("input", e => { const q = e.target.value.trim().toLowerCase(); if (!q) { $("#results").innerHTML = ""; return; }
  const cards = Object.values(D.cards).filter(c => (c.id + " " + c.title).toLowerCase().includes(q))
    .sort((a, b) => (b.id.toLowerCase().startsWith(q)) - (a.id.toLowerCase().startsWith(q))).slice(0, 15)
    .map(c => `<div data-card="${esc(c.id)}" class="card-hit">${esc(c.id)}<span class="kind">${esc(c.kind)}</span></div>`).join("");
  const nodes = D[view].nodes.filter(n => (n.name + " " + (n.fq || "") + " " + n.id).toLowerCase().includes(q)).slice(0, 30)   // a merged node selects its box
    .map(n => `<div data-id="${esc(n.id)}">${esc(n.name)}<span class="kind">${esc(n.type)}</span></div>`).join("");
  $("#results").innerHTML = cards + nodes || '<div class="sub">No match</div>'; });
function linkify(s) { return esc(s).replace(/\b(T-[A-Z]{2,4}-\d+|[FAU]-[a-z0-9_-]+|C-\d+|tn-[a-z-]+)\b/g,
  m => D.cards[m] ? `<span class="link inline" data-card="${m}">${m}</span>` : m); }
function showCard(id) { const c = D.cards[id]; if (!c) return;
  if (view !== "current") setView("current");
  let h = `<span class="x" id="close">×</span><h2>${esc(c.id)}</h2><div class="meta"><span class="pill">${esc(c.kind)}</span></div><div class="claim">${linkify(c.title)}</div>`;
  h += c.facts.map(([k, v]) => `<div class="row"><b>${esc(k)}</b>${linkify(String(v))}</div>`).join("");
  for (const [k, v] of c.lists) h += `<h3>${esc(k)}</h3>` + v.map(x => `<div class="row">${linkify(x)}</div>`).join("");
  const on = D.current.nodes.filter(n => c.links.includes(n.id) || (n.items || []).includes(c.id) || (n.findings || []).includes(c.id)
    || (n.claims || []).some(x => x.id === c.id) || (n.moves || []).includes(c.id)).map(n => n.id);
  const N = byId();
  if (on.length) { h += `<h3>On the map (${on.length})</h3>` + on.map(l => link(l, N[l].name + "  · " + N[l].type, "current")).join(""); highlight(on); }
  else clear();
  sideHtml(h); sel = null; active = on.length ? {nodes: on} : null; }
const tg = $("#toggles");
tg.innerHTML = (D.target.infra || (D.target.counts || {}).operations
    ? "<h3>Show (target view)</h3>"
      + (D.target.infra ? '<label><input type="checkbox" value="t:terraform" checked><span class="box" style="background:#24585c;border:1.5px dashed #7fd6d0"></span>Terraform objects</label>' : "")
      + ((D.target.counts || {}).operations ? '<label><input type="checkbox" value="t:dbt" checked><span class="box" style="background:#6b5a2a;border:1.5px dashed #ffd27a"></span>dbt operations and models</label>' : "")
    : "")
  + "<h3>Relations (read along the arrow)</h3>" + Object.entries(EDGE).map(([kk, c]) => `<label><input type="checkbox" value="k:${kk}" checked><span class="sw" style="background:${c}"></span>${LABEL[kk]}</label>`).join("")
  + "<h3>Confidence</h3>" + [["observed", "solid"], ["resolved", "dashed"], ["inferred", "dotted"], ["stated", "target flows"]].map(([c, d]) => `<label><input type="checkbox" value="c:${c}" checked>${c} <span class="sub">${d}</span></label>`).join("")
  + "<h3>Node types</h3>" + Object.entries(TYPE).filter(([t]) => t !== "component").map(([t, c]) => `<label style="cursor:default"><span class="box" style="background:${c}"></span>${t.replace("_", " ")}</label>`).join("")
  + '<label style="cursor:default"><span class="box" style="background:transparent;border:1.5px dashed var(--miss)"></span>not in the database</label>'
  + '<label style="cursor:default"><span class="box" style="background:#6b5a2a;border:1.5px dashed #ffd27a"></span>proposed dbt model (target)</label>'
  + '<label style="cursor:default"><span class="box" style="background:#24585c;border:1.5px dashed #7fd6d0"></span>proposed Terraform object (target)</label><label style="cursor:default"><span class="box" style="background:transparent;color:var(--warn);border:0;font-weight:700">?</span>open claim or open item</label>';
tg.addEventListener("change", e => { if (e.target.value) A.toggle(e.target.value, e.target.checked); });
// A trace (SCOPE.yml traces): the route of one real object, its facts, the checks of its test and the recorded runs.
// The result and the evidence come first and are open. The route is closed: the map highlights it.
function traceSide(p, N) {
  const t = p.trace, r = (t.runs || []).slice(-1)[0], ok = r && r.result === "passed", runs = t.runs || [];
  let h = `<span class="x" id="close">×</span><h2>${esc(p.name)}</h2><div class="meta">One real object, from S3 to the dbt models (up to ${esc(t.through)}) · ${p.nodes.length} nodes</div>`;
  h += `<div class="claim"><span class="pill ${ok ? "exists" : r ? "UNKNOWN" : ""}">${esc(r ? r.result : "not run")}</span>`
    + (r ? `${esc(r.date)} on ${esc(r.against)}: ${esc(r.failed)} of ${t.checks.length || "?"} checks failed` : "The test has no recorded run.") + "</div>";
  h += sec("The object", Object.entries(t.object).map(([k, v]) => row(k, v)).join(""));
  h += sec("Checks of the test", t.checks.map(([c, e, id]) => `<div class="row">${ok ? '<span class="pass">✓</span>' : ""}<b>${esc(c)}</b>${esc(e)}`
      + (id && N[id] ? `<span class="fact"> · ${esc(N[id].name)}</span>` : "") + "</div>").join(""),
    {n: t.checks.length, hint: ok ? "all passed" : r ? `${r.failed} failed` : "not run"});
  h += sec("Runs", runs.map(x => `<div class="row"><b>${esc(x.date)}</b>${esc(x.result)} on ${esc(x.against)}, ${esc(x.failed)} failed`
    + `<div class="fact">query ${esc(x.query_id || "?")} · approved by ${esc(x.approved_by || "?")}</div></div>`).join("")
    + '<div class="note">The map shows the recorded runs. It does not run the test: each run needs approval.</div>', {n: runs.length});
  const f = t.test && D.files[t.test];
  if (f) h += sec("Test", `<button type="button" class="filebtn" data-file="${esc(t.test)}"${f.missing ? " disabled" : ""}><b>${esc(f.name)}</b><span>${f.missing ? "not found" : "Open the test on the Files tab"}</span></button>`);
  h += sec("In the source", Object.entries(t.source).map(([k, v]) => row(k, v)).join(""), {open: false});
  const w = t.walk || {};
  if (w.routes && w.routes.length) {
    const stop = w.stop_at || "transform";
    let rh = `<div class="subh">Stop layer: ${esc(stop)}</div>`;
    rh += `<table class="cols files"><thead><tr><th>Path</th><th>Table</th><th>Result</th></tr></thead><tbody>`
      + w.routes.map(r => {
        const warn = r.result === "unrouted" || r.result === "ambiguous";
        const tbl = (r.tables || []).join(", ") || "no table";
        return `<tr${warn ? ' style="color:var(--warn)"' : ""}><td><code>${esc(r.path)}</code></td><td>${esc(tbl)}</td><td>${esc(r.result)}</td></tr>`;
      }).join("") + "</tbody></table>";
    h += sec("Routes", rh, {n: w.routes.length});
  }
  h += sec("Route", Object.entries(t.groups).filter(([, ids]) => ids.length).map(([g, ids]) => subh(g, ids.length) + ids.map(id => link(id, N[id].name + "  · " + N[id].type)).join("")).join("")
    + (t.missing.length ? `<div class="note">Not on the map: ${esc(t.missing.join(", "))}.</div>` : ""), {n: p.nodes.length, open: false});
  return h;
}
// The traces that a node is on (current view), or the target components on the route of a trace (target view).
// Returns the body, the count, the default (open when a check reads the node, or in the target) and the hint, or null.
function traceLinks(n) {
  const roleOf = t => ((t.walk || {}).roles || {})[n.id] || (t.target === n.id ? "raw" : null);
  const ts = D.current.paths.map((p, i) => [p, i]).filter(([p]) => p.trace && (view === "current" ? p.nodes.includes(n.id) : roleOf(p.trace)));
  if (!ts.length) return null;
  let checked = 0, results = new Set(), hints = new Set();
  const body = ts.map(([p, i]) => { const t = p.trace, r = (t.runs || []).slice(-1)[0], ok = r && r.result === "passed";
    let h = `<span class="link" data-path="${i}">${esc(p.label)}</span>`;
    if (view === "target") { const [w, hint] = traceWalk(t, n, roleOf(t)); hints.add(hint); return h + w; }
    const cs = t.checks.filter(c => c[2] === n.id), qh = traceQuery(t, n, i);
    h += traceRole(t, n);
    if (!cs.length) return h + '<div class="fact">No check of the test reads this node, so the values of the object here are not verified.</div>' + qh;
    checked += cs.length; results.add(r ? r.result : "not run");
    h += `<div class="fact">${cs.length} of ${t.checks.length} checks read this node · ${r ? `${esc(r.result)} on ${esc(r.against)}, ${esc(r.date)}` : "not run"}</div>`;
    if (r && !ok) h += `<div class="fact">The run does not say which checks failed: ${esc(r.failed)} of ${t.checks.length}.</div>`;
    return h + cs.map(([c, e]) => `<div class="row">${ok ? '<span class="pass">✓</span>' : ""}<b>${esc(c)}</b>${esc(e)}</div>`).join("") + qh; }).join("");
  const hint = view === "target" ? [...hints].join(", ") : !checked ? "on the route, not checked here"
    : `${checked} ${checked === 1 ? "check" : "checks"} ${results.size === 1 && results.has("passed") ? "passed" : [...results].join(", ")}`;
  return {body, n: ts.length, open: view === "target" || checked > 0, hint};
}
// The role of a current node on the route of a trace: where the data of the object comes from, and where it goes next
const names = (ids, N) => { const l = ids.map(([id]) => esc((N[id] || {}).name || id)); return l.length > 4 ? l.slice(0, 3).join(", ") + ` and ${l.length - 3} more` : l.join(", "); };
function traceRole(t, n) {
  const r = (t.roles || {})[n.id]; if (!r) return ""; const N = byId();
  let s = n.type === "operation"
    ? (r.from.length ? `Reads the data of the object from ${names(r.from, N)}.` : "") + (r.to.length ? ` Writes it to ${names(r.to, N)}.` : " Writes nothing on the route.")
    : (r.from.length ? `Gets the data of the object from ${names(r.from, N)}.` : "The route of the object starts here.")
      + (r.to.length ? ` ${names(r.to, N)} ${r.to.length === 1 ? "reads" : "read"} it next.` : " Nothing on the route reads it next.");
  const src = t.source || {};
  if ((n.type === "stage" || n.type === "external_location") && src.file) s += ` The source file of the object is ${esc(src.file)}${src.line ? `, line ${esc(src.line)}` : ""}.`;
  return `<div class="role">${s}</div>`;
}
// The object in a target component, from the dry run of the proposed load (the walk of pipewright/trace.py). Returns [html, hint].
function traceWalk(t, n, role) {
  const w = t.walk || {}, b = esc(w.batch || "?");
  if (role === "raw" && !w.batch) return ['<div class="fact">The test runs here next, on the new raw layer. It has no run here yet.</div>', "runs here next"];
  if (w.error) return [`<div class="fact">${esc(w.error)}</div>`, "dry run failed"];
  const tables = Object.entries(w.tables || {}), mine = f => f.object_file || !f.inbatch.includes("/") || f.inbatch.startsWith((w.object_folder || "\u0000") + "/");
  const others = fs => fs.filter(f => !mine(f)).map(f => esc(f.inbatch));
  if (role === "landing" || role === "stage") {
    const fs = tables.flatMap(([, x]) => x.filter(mine));
    return [`<div class="role">The files of the object in batch ${b}:</div>` + fs.map(f => `<div class="row"><code>${esc(role === "landing" ? (w.landing || "") + f.rel : f.path)}</code>`
      + (f.object_file ? '<span class="fact"> · the source file of the object</span>' : "") + "</div>").join("")
      + (w.object_folder ? `<div class="fact">The tables of each source are in ${esc(w.object_folder)}/, the folder of the source file of the object. This is known for that file only.</div>` : ""), `files of batch ${w.batch}`];
  }
  if (role === "load") {
    return [`<div class="role">The dry run of batch ${b}: what the proposed load does with the files of the object. Nothing runs.</div>`
      + tables.map(([name, fs]) => { const f = fs.find(x => x.object_file) || fs.find(mine) || fs[0];
        return subh(`${name} → ${f.table}`) + fs.filter(mine).map(x => `<div class="row"><code>${esc(x.inbatch)}</code>${x.object_file ? '<span class="fact"> · the source file of the object</span>' : ""}</div>`).join("")
          + (others(fs).length ? `<div class="fact">Also loads ${others(fs).join(", ")}. ${fs.some(x => x.object_file) ? "The row of the object is not in this file."
            : `The rows of the object are probably not there: its source file is in ${esc(w.object_folder || "?")}/. This is not checked for ${esc(name)}.`}</div>` : "")
          + Object.entries(f.added).map(([k, v]) => `<div class="row"><b>${esc(k)}</b>${esc(v)}</div>`).join("")
          + `<details class="qsql"><summary>Show the statements (${f.statements.length})</summary><pre tabindex="0">${esc(f.statements.join(";\n\n") + ";")}</pre></details>`; }).join("")
      + '<div class="note">The mock answers are those of a first load: the file is there, it is not loaded before, and all rows load. The dry run does not check the file format, the column order or the data.</div>',
      `dry run of batch ${w.batch}`];
  }
  if (role === "raw") {
    return [`<div class="role">The rows of the object that the test expects after the load of batch ${b}:</div>`
      + Object.values(w.raw || {}).map(x => `<div class="row"><code>${esc(x.table)} where ${esc(x.filter)}</code></div>`).join("")
      + (w.test_command ? `<div class="subh">The test, after the load</div><code class="filt">${esc(w.test_command)}</code>` : "")
      + `<div class="fact">Not run: the raw tables do not exist yet. The same ${t.checks.length} checks apply. Each run needs approval.</div>`, "runs here next"];
  }
  const T = byId(), on = new Set(Object.keys(w.roles || {}));
  const from = V().edges.filter(e => e.to === n.id && on.has(e.from)).map(e => [e.from]), to = V().edges.filter(e => e.from === n.id && on.has(e.to)).map(e => [e.to]);
  return [`<div class="role">${from.length ? `Gets the data of the object from ${names(from, T)}.` : "On the route of the object."}${to.length ? ` ${names(to, T)} ${to.length === 1 ? "gets" : "get"} it next.` : ""}</div>`
    + '<div class="fact">No check of the test reads this component yet.</div>', "on the route"];
}
// The rows of the object in this table, to see in Snowflake: a read-only query to copy, and a link to Snowsight.
// The person runs the query with their own role. The map runs nothing.
function traceQuery(t, n, i) {
  const q = (t.queries || {})[n.id]; if (!q) return "";
  if (q.error) return `<div class="tq"><div class="fact">No query for this table: ${esc(q.error)}</div></div>`;
  return `<div class="tq"><div class="subh">See the rows in Snowflake</div><code class="filt">where ${esc(q.filter)}</code>`
    + `<div class="acts"><button type="button" class="copyq" data-trace="${i}" data-node="${esc(n.id)}">Copy query</button>`
    + (t.home ? `<a class="out" href="${esc(t.home)}" target="_blank" rel="noopener noreferrer">Snowsight ↗</a>` : "") + "</div>"
    + `<div class="fact">Paste the query in a SQL file in Snowsight and run it with your own role. Read only, up to 100 rows.`
    + `${q.left_out.length ? ` Left out: ${esc(q.left_out.join(", "))}.` : ""}</div>`
    + `<details class="qsql"><summary>Show the query</summary><pre tabindex="0">${esc(q.sql)}</pre></details></div>`;
}
document.addEventListener("click", e => { const b = e.target.closest("#side .copyq"); if (!b) return;
  const q = D.current.paths[+b.dataset.trace].trace.queries[b.dataset.node];
  (navigator.clipboard ? navigator.clipboard.writeText(q.sql) : Promise.reject(new Error("no clipboard"))).then(() => b.textContent = "Copied", () => b.textContent = "Copy failed")
    .finally(() => setTimeout(() => b.textContent = "Copy query", 1500)); });
const ps = $("#pathSel"); ps.innerHTML = '<option value="">— none —</option>' + D.current.paths.map((p, i) => `<option value="${i}">${esc(p.label)}</option>`).join("");
ps.addEventListener("change", () => { if (ps.value === "") return clear(); const p = D.current.paths[+ps.value]; active = p; sel = null;
  highlight(p.nodes); fit(p.nodes); const N = byId();
  if (p.trace) return sideHtml(traceSide(p, N));
  sideHtml(`<span class="x" id="close">×</span><h2>${esc(p.name)}</h2>`
    + `<div class="meta">${esc(p.meta || (p.named_in_target ? "Name from TARGET.yml" : "Name made from the target labels"))}</div>`
    + `<div class="claim">${esc(p.description)}</div>` + (p.why ? `<h3>Why it matters</h3><div class="row">${esc(p.why)}</div>` : "")
    + (p.carriers ? `<h3>Tables that hold ${esc(p.column)} (${p.carriers.length})</h3>` + p.carriers.map(id => `<div class="rel">${link(id, N[id].fq || N[id].name)}${openIn(N[id])}</div>`).join("") : "")
    + (p.readers && p.readers.length ? `<h3>Read next by (${p.readers.length})</h3>` + p.readers.map(id => `<div class="rel">${link(id, N[id].name + "  · " + N[id].type)}${openIn(N[id])}</div>`).join("") : "")
    + (p.ends.length > 1 ? `<h3>Ends (${p.ends.length})</h3>` + p.ends.map(id => link(id, N[id].name + "  · " + N[id].type)).join("") : "")
    + `<h3>Steps of the longest route (${p.steps.length})</h3>` + p.steps.map((id, i) => link(id, `${i + 1}. ${N[id].name}  · ${N[id].type}`)).join("")); });
$("#obsList").innerHTML = D.observations.map(o => `<li><span class="sev ${o[0]}">${o[0]}</span><span class="link inline" data-card="${esc(o[1])}" style="color:inherit">${esc(o[2])}</span></li>`).join("");
$("#title").textContent = D.title; $("#gen").textContent = "ASSESS ran " + (D.generated || "?");
// The side panel width: drag the grip on its left edge, or use the arrow keys on the grip. Double-click resets it.
const SIDE_MIN = 300, SIDE_DEF = 340, grip = $("#grip");
const sideMax = () => Math.max(SIDE_MIN, svg.clientWidth - 120);   // the inspector leaves part of the canvas free
function sideW(w) {
  if (w !== undefined) { w = Math.round(Math.min(sideMax(), Math.max(SIDE_MIN, w)));
    document.documentElement.style.setProperty("--side-w", w + "px"); grip.setAttribute("aria-valuenow", w);
    try { localStorage.setItem("pipewright-side-w", String(w)); } catch (e) {} return w; }
  return parseInt(getComputedStyle(document.documentElement).getPropertyValue("--side-w"), 10) || SIDE_DEF;
}
try { const w = +localStorage.getItem("pipewright-side-w"); if (w) sideW(w); } catch (e) {}
let resizing = false;
grip.addEventListener("mousedown", e => { resizing = true; grip.classList.add("on"); e.preventDefault(); });
window.addEventListener("mousemove", e => { if (resizing) sideW(window.innerWidth - e.clientX - 12); });
window.addEventListener("mouseup", () => { if (resizing) { resizing = false; grip.classList.remove("on"); } });
grip.addEventListener("dblclick", () => sideW(SIDE_DEF));
grip.addEventListener("keydown", e => { const d = {ArrowLeft: 40, ArrowRight: -40}[e.key]; if (d) { sideW(sideW() + d); e.preventDefault(); } });
// Theme: auto (the system setting), light or dark. The report keeps the same setting.
const themes = ["auto", "light", "dark"], tb = $("#theme");
function setTheme(t) { if (t === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.setAttribute("data-theme", t);
  try { localStorage.setItem("pipewright-theme", t); } catch (e) {} tb.textContent = "Theme: " + t; }
let theme = "auto"; try { theme = localStorage.getItem("pipewright-theme") || "auto"; } catch (e) {}
setTheme(theme); tb.addEventListener("click", () => { theme = themes[(themes.indexOf(theme) + 1) % 3]; setTheme(theme); });
// The URL holds the view and the exploration (encodeState). The report links to #current or #target.
function restore() {
  if (/^#files(&|$)/.test(location.hash)) {
    const m = /&f=([^&]*)/.exec(location.hash); let ref = null; try { ref = m && decodeURIComponent(m[1]); } catch (e) {}
    if (!G) { filesOn = true; setView("current"); }
    return showFiles(ref);
  }
  if (filesOn) hideFiles();
  const st = decodeState(location.hash), ch = hashChange(st, G && drawn);   // drawn: set by each redraw (update)
  if (ch === "none") {   // the map shows it: write the clean hash (replaceState fires no event, so no loop)
    const h = encodeState(drawn); if (location.hash !== h) history.replaceState(null, "", h); return; }
  focusOn = !!st.focus; hops = st.hops === undefined ? "all" : st.hops;
  if (ch === "view") { layout = st.layout || "layers"; lines = st.lines || "curved"; upTo.current = upTo.target = ""; layoutControls(); return setView(st.view, null, st); }
  layoutControls(); clear(); F.scope = st.scope; F.hidden = st.hidden; update({fit: true, push: false});
}
// The map opens with all nodes. "Show up to …" in the filters, or a heading menu, shows fewer.
restore();
window.addEventListener("popstate", restore); window.addEventListener("hashchange", restore);
window.addEventListener("resize", () => { closeMenu(); fit(active ? active.nodes : null); });
})();
