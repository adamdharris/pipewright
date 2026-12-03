// The graph model: pure functions, no DOM. The map uses them, and tests/test_graph_js.py runs them in Node.
// Data flows from "from" to "to" along FLOW. "uses" and "reached_via" give access to a system; they are not data flow.
const FLOW = new Set(["reads", "writes", "lands_in", "flow", "runs"]), ACCESS = new Set(["uses", "reached_via"]);
const OPS = {up: "Upstream of", down: "Downstream of", nbr: "Neighbours of", focus: "Lineage of"};
function graphIndex(v) {
  const byId = new Map(v.nodes.map(n => [n.id, n])), out = new Map(), inn = new Map(), comp = new Map(), parts = new Map();
  for (const n of v.nodes) { out.set(n.id, []); inn.set(n.id, []); }
  for (const e of v.edges) if (byId.has(e.from) && byId.has(e.to)) { out.get(e.from).push(e); inn.get(e.to).push(e); }
  // the target: the objects of each component (and the component itself where it is a box)
  for (const n of v.nodes) if (n.component) { comp.set(n.id, n.component); if (!parts.has(n.component)) parts.set(n.component, []); parts.get(n.component).push(n.id); }
  for (const [c, ps] of parts) if (byId.has(c)) { comp.set(c, c); ps.push(c); }
  return {nodes: v.nodes, edges: v.edges, byId, out, inn, comp, parts};
}
// The start of an exploration: a node ID, or "@layer:<layer>" for all nodes of a layer
const LAYER = "@layer:";
const starts = (G, id) => String(id).startsWith(LAYER) ? G.nodes.filter(n => n.layer === id.slice(LAYER.length)).map(n => n.id) : G.byId.has(id) ? [id] : [];
// f: the filters. A relation counts when its kind (f.rel) and its confidence (f.conf) are on.
const edgeOn = (e, f) => f.rel.has(e.kind) && f.conf.has(e.confidence);
// The nodes that start (an ID or a list of IDs) reaches: "up" against the data flow, "down" with it.
// depth: steps, or Infinity. access: also follow the access relations. The visited set makes cycles safe.
// The result holds the start. A target component is one unit: a relation into it from outside reaches all its objects,
// and a relation between it and the outside counts for each of its objects. Not "runs" down from a sibling: a task does
// not run what the other tasks of its component run. A relation inside the component counts only from the node itself.
function reach(G, f, start, dir, depth = Infinity, access = false) {
  const seen = new Set([].concat(start)); let front = [...seen];
  const up = dir === "up", cOf = id => G.comp ? G.comp.get(id) : undefined, partsOf = c => (G.parts && G.parts.get(c)) || [];
  for (let d = 0; d < depth && front.length; d++) {
    const next = [], add = m => { if (!seen.has(m)) { seen.add(m); next.push(m); } };
    for (const id of front) { const c = cOf(id);
      for (const s of c ? new Set([id, ...partsOf(c)]) : [id]) for (const e of (up ? G.inn : G.out).get(s) || []) {
        if (!edgeOn(e, f) || !(FLOW.has(e.kind) || (access && ACCESS.has(e.kind)))) continue;
        const m = up ? e.from : e.to, cm = cOf(m);
        if (s !== id && (cm === c || (!up && e.kind === "runs" && c !== id))) continue;
        add(m);
        if (!up && cm && cm !== c) for (const p of partsOf(cm)) add(p);
      } }
    front = next;
  }
  return seen;
}
// One step in both directions, on every relation that is on, access relations too
function neighbours(G, f, id) {
  const s = new Set([].concat(id));
  for (const x of [...s]) {
    for (const e of G.out.get(x) || []) if (edgeOn(e, f)) s.add(e.to);
    for (const e of G.inn.get(x) || []) if (edgeOn(e, f)) s.add(e.from);
  }
  return s;
}
// The exploration: null (no limit), or {op: "up" | "down" | "nbr" | "focus", id, depth: n | "all", access}
function scopeNodes(G, f, sc) {
  const st = sc ? starts(G, sc.id) : [];
  if (!st.length) return null;
  const d = sc.depth === undefined || sc.depth === "all" ? Infinity : +sc.depth;
  if (sc.op === "up" || sc.op === "down") return reach(G, f, st, sc.op, d, sc.access);
  if (sc.op === "nbr") return neighbours(G, f, st);
  if (sc.op === "focus") return new Set([...reach(G, f, st, "up", d, sc.access), ...reach(G, f, st, "down", d, sc.access)]);
  return null;
}
// The trace of a click: the full upstream and downstream on the data flow relations (or up to depth steps), and the
// objects that each of those nodes uses (one access step: an integration, a role). A component box brings its objects.
// Null when the node is not in G.
function trace(G, f, id, depth = "all") {
  const lin = scopeNodes(G, f, {op: "focus", id, depth, access: false}); if (!lin) return null;
  if (G.parts && G.comp && G.comp.get(id) === id) for (const p of G.parts.get(id)) lin.add(p);
  for (const x of [...lin]) for (const e of [...(G.out.get(x) || []), ...(G.inn.get(x) || [])])
    if (ACCESS.has(e.kind) && edgeOn(e, f)) lin.add(e.from === x ? e.to : e.from);
  return lin;
}
// What is on the map: a node shows when its column shows, it is in the exploration, it is not hidden, and its kind is
// on (F.show: the Terraform objects and the dbt operations of the target). A relation shows when both ends show and
// it is on. f: {hiddenCols, rel, conf, scope, hidden, show}
const kindOf = n => n.tool === "terraform" ? "terraform" : /^t(op|obj|in):/.test(n.id) ? "dbt" : null;
function visible(G, f) {
  const sc = scopeNodes(G, f, f.scope), nodes = new Set(), cols = new Set(), groups = new Set();
  for (const n of G.nodes) if (!f.hiddenCols.has(n.col) && (!sc || sc.has(n.id)) && !f.hidden.has(n.id)
                              && (!f.show || !kindOf(n) || f.show.has(kindOf(n)))) {
    nodes.add(n.id); cols.add(n.col); groups.add(n.col + "|" + n.group); }
  return {nodes, cols, groups, edges: G.edges.filter(e => nodes.has(e.from) && nodes.has(e.to) && edgeOn(e, f))};
}
// The menu of a node: how many other nodes each action shows
function counts(G, f, id) {
  const st = starts(G, id), k = st.length;
  if (!k) return {up: 0, down: 0, nbr: 0, focus: 0};
  return {up: reach(G, f, st, "up").size - k, down: reach(G, f, st, "down").size - k,
          nbr: neighbours(G, f, st).size - k, focus: scopeNodes(G, f, {op: "focus", id}).size - k};
}
function describe(G, f, vis) {
  const id = f.scope && f.scope.id, n = id && G.byId.get(id);
  const name = n ? n.name : id && id.startsWith(LAYER) && starts(G, id).length ? `the ${id.slice(LAYER.length)} layer` : "";
  return {scope: name ? `${OPS[f.scope.op]} ${name}` : "", shown: vis.nodes.size, total: G.nodes.length, hidden: f.hidden.size};
}
// The layouts of the map (pipewright/layout.py). "layers" is the default and does not go in the URL.
const LAYOUTS = ["overview", "layers", "dag"];   // the order of the buttons: the least detail first
// The exploration in the URL: #current&layout=dag&lines=right&focusmode=1&hops=2&up=<id>&d=2&a=1&hide=<id>,<id>.
// "#current" and "#target" alone still work. A key that is not in the URL is not in the state.
// The Focus toggle is "focusmode": "focus=<id>" is the exploration "Focus on this node".
function encodeState(st) {
  let h = "#" + st.view;
  if (st.layout && st.layout !== "layers") h += "&layout=" + st.layout;
  if (st.lines === "right") h += "&lines=right";   // the default, curved lines, is not in the URL
  if (st.focus) h += "&focusmode=1" + (st.hops !== undefined && st.hops !== "all" ? `&hops=${st.hops}` : "");
  if (st.scope) h += `&${st.scope.op}=${encodeURIComponent(st.scope.id)}`
    + (st.scope.depth !== undefined && st.scope.depth !== "all" ? `&d=${st.scope.depth}` : "") + (st.scope.access ? "&a=1" : "");
  if (st.hidden && st.hidden.size) h += "&hide=" + [...st.hidden].map(encodeURIComponent).join(",");
  return h;
}
function decodeState(hash) {
  const dec = x => { try { return decodeURIComponent(x); } catch (e) { return x; } };
  const [v, ...parts] = String(hash || "").replace(/^#/, "").split("&");
  const st = {view: v === "target" ? "target" : "current", scope: null, hidden: new Set()};
  let depth = "all", access = false;
  for (const p of parts) {
    const i = p.indexOf("="), k = i < 0 ? p : p.slice(0, i), val = i < 0 ? "" : p.slice(i + 1);
    if (k in OPS && val) st.scope = {op: k, id: dec(val)};
    else if (k === "d" && /^\d+$/.test(val)) depth = +val;
    else if (k === "a") access = val === "1";
    else if (k === "hide" && val) val.split(",").forEach(x => st.hidden.add(dec(x)));
    else if (k === "layout" && LAYOUTS.includes(val)) st.layout = val;
    else if (k === "lines" && val === "right") st.lines = val;
    else if (k === "focusmode") st.focus = val === "1";
    else if (k === "hops" && /^[1-3]$/.test(val)) st.hops = +val;   // the steps that the Focus menu offers; other values: all steps
  }
  if (st.scope) Object.assign(st.scope, {depth, access});
  return st;
}
// What a new URL (a hash edit, a link, Back or Forward) changes on the open map. drawn: the state on screen.
// Both states get their defaults first, so "#current" and "#current&layout=layers" are the same state.
// "none": the map shows it already (the page wrote it), so a second apply does nothing. "view": draw the view or the
// layout again, as on load. "state": apply the Focus toggle, the steps and the exploration.
function filled(st) {
  const focus = !!st.focus;
  return {view: st.view === "target" ? "target" : "current", layout: LAYOUTS.includes(st.layout) ? st.layout : "layers",
          lines: st.lines === "right" ? "right" : "curved", focus,
          hops: focus && /^[1-3]$/.test(String(st.hops)) ? +st.hops : "all", scope: st.scope || null, hidden: st.hidden || new Set()};
}
function hashChange(st, drawn) {
  if (!drawn) return "view";
  const a = filled(st), b = filled(drawn);
  if (a.view !== b.view || a.layout !== b.layout || a.lines !== b.lines) return "view";
  return encodeState(a) === encodeState(b) ? "none" : "state";
}
