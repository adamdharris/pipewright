"""The Map layout module: where the pipeline map places the nodes of a view, in each of its three layouts.

    layout(view) -> {"nodes", "edges", "groups", "heads", "layouts": {"layers", "dag", "overview"}}

The one interface. view is a lineage view or a target view: {"view": "lineage" | "target", "layers", "nodes",
"edges"}, and for a target view "flows", the stated flows of TARGET.yml. Callers do not know the columns, the
geometry of a box or the order in a column: they stay in this module.

Layers: one column for each layer.
- Lineage view: two columns for each layer, its operations, then its objects. The groups of a column are in the mean
  order of their nodes, and the nodes move to the mean place of their neighbours (barycentre passes).
- Target view: one column for each layer, or two (operations, then models) for a layer with operations. The groups
  of a layer are in the flow order of their components, the same in both columns. A component with operations leads
  its group, and each model is on the row of the operation that writes it.

DAG: a layered dependency graph, left to right.
- An operation that writes exactly one object, which no other operation writes, is merged with it into one box
  that has the name of the object (merges).
- The rank of a box is its longest path from an input over the data flow (ranks). The back edges that a DFS finds
  break the cycles, and the map marks them. Then each input moves to the rank before its first reader (place_inputs).
- A relation over more than one rank goes through a dummy point in each rank between, so it does not cross a box.
- The order in a rank starts from the Layers order. Barycentre sweeps down and up keep the order with the fewest
  crossings (order). The boxes of one group stay together in a rank, on a band with the group name.
- Target view: a component with dbt models or Terraform objects is the band of its boxes, not a box. A stated flow to
  or from it goes to the first box of the band (a Terraform object off the data flow last), and it is dropped when a
  relation of the boxes of the band already joins the two components.

Overview: one box for each group of the Layers layout, with the relations added up (current view), or only the
target components and their stated flows (target view).

Lines: curved by default. Each layout also has right-angle lines (pipewright/route.py, "right"), and the crossings of each style.

layout changes nothing in the view: the nodes that it returns are copies, with their places (x, y, w, h, col).
The other functions are internal seams for the tests of this module.
"""
from __future__ import annotations

from collections import defaultdict
from statistics import median

from .route import route

_NW, _NH, _GAP, _COLW, _HEAD = 230, 26, 6, 300, 24
DUMMY = 14                                        # the height of a dummy point in a rank
RANKED = {"reads", "writes", "lands_in", "flow"}   # the data flow. "runs" and the access relations do not rank


def merges(nodes: list[dict], edges: list[dict]) -> dict[str, str]:
    """{operation: object} for each operation that writes exactly one object that no other operation writes."""
    typ = {n["id"]: n["type"] for n in nodes}
    outs, ins = defaultdict(set), defaultdict(set)
    for e in edges:
        a, b = e["from"], e["to"]
        if e["kind"] == "writes" and typ.get(a) == "operation" and typ.get(b) not in (None, "operation", "component"):
            outs[a].add(b)
            ins[b].add(a)
    return {a: next(iter(bs)) for a, bs in outs.items() if len(bs) == 1 and len(ins[next(iter(bs))]) == 1}


def back_edges(ids: list[str], pairs: list[tuple[str, str]]) -> set[tuple[str, str]]:
    """The edges that close a cycle: a DFS from each node in the order of ids finds an edge to a node on its stack."""
    succ = defaultdict(list)
    for a, b in pairs:
        succ[a].append(b)
    state, back = {}, set()   # 1: on the stack, 2: done
    for root in ids:
        if root in state:
            continue
        state[root] = 1
        stack = [(root, iter(succ[root]))]
        while stack:
            u, it = stack[-1]
            v = next(it, None)
            if v is None:
                state[u] = 2
                stack.pop()
            elif state.get(v) == 1:
                back.add((u, v))
            elif v not in state:
                state[v] = 1
                stack.append((v, iter(succ[v])))
    return back


def ranks(ids: list[str], pairs: list[tuple[str, str]]) -> tuple[dict[str, int], set[tuple[str, str]]]:
    """The rank of each node: the length of its longest path from a node with no input. Returns (ranks, back edges)."""
    known = set(ids)
    pairs = [(a, b) for a, b in dict.fromkeys(pairs) if a in known and b in known]
    back = back_edges(ids, pairs)
    succ, indeg = defaultdict(list), dict.fromkeys(ids, 0)
    for a, b in pairs:
        if a != b and (a, b) not in back:
            succ[a].append(b)
            indeg[b] += 1
    rank = dict.fromkeys(ids, 0)
    ready = [i for i in ids if not indeg[i]]
    while ready:
        u = ready.pop()
        for v in succ[u]:
            rank[v] = max(rank[v], rank[u] + 1)
            indeg[v] -= 1
            if not indeg[v]:
                ready.append(v)
    return rank, back


def place_inputs(rank: dict[str, int], pairs: list[tuple[str, str]]) -> None:
    """Move each input (a node with outputs and no input) to the rank before its first reader."""
    has_in = {b for a, b in pairs if a != b}
    first: dict[str, int] = {}
    for a, b in pairs:
        if a not in has_in and a != b:
            first[a] = min(first.get(a, rank[b]), rank[b])
    for a, r in first.items():
        rank[a] = max(rank[a], r - 1)


def count_crossings(layers: list[list[str]], segs: list[tuple[str, str]]) -> int:
    """The crossings of the segments between adjacent ranks, for the order of the nodes in each rank."""
    pos = {x: (r, i) for r, layer in enumerate(layers) for i, x in enumerate(layer)}
    by = defaultdict(list)
    for a, b in segs:
        (ra, ia), (rb, ib) = pos[a], pos[b]
        if rb == ra + 1:
            by[ra].append((ia, ib))
        elif ra == rb + 1:
            by[rb].append((ib, ia))
    n = 0
    for es in by.values():
        for i, (a1, b1) in enumerate(es):
            n += sum(1 for a2, b2 in es[i + 1:] if (a1 - a2) * (b1 - b2) < 0)
    return n


def order(layers: list[list[str]], segs: list[tuple[str, str]], group: dict[str, str] | None = None,
          passes: int = 8) -> tuple[list[list[str]], int, int]:
    """Order the nodes of each rank to reduce the crossings. Returns (order, crossings before, crossings after).

    Start from the given order, with the nodes of one group together at the place of the first one. Each pass sorts
    the ranks by the mean position of the neighbours in the rank before (down) or after (up); a group moves as one
    unit. The order with the fewest crossings wins, so the result never has more crossings than the start.
    """
    group = group or {}

    def key(x):
        g = group.get(x)
        return ("g", g) if g is not None else ("n", x)

    def together(layer):
        first: dict = {}
        for x in layer:
            first.setdefault(key(x), len(first))
        return sorted(layer, key=lambda x: (first[key(x)], layer.index(x)))
    cur = [together(layer) for layer in layers]
    before = count_crossings(cur, segs)
    best, low = [list(layer) for layer in cur], before
    up, down = defaultdict(list), defaultdict(list)
    for a, b in segs:
        down[a].append(b)
        up[b].append(a)
    for p in range(passes):
        going_down = p % 2 == 0
        for r in range(1, len(cur)) if going_down else range(len(cur) - 2, -1, -1):
            ref = {x: i for i, x in enumerate(cur[r - 1] if going_down else cur[r + 1])}
            here = {x: i for i, x in enumerate(cur[r])}
            bary = {}
            for x in cur[r]:
                ps = [ref[y] for y in (up if going_down else down)[x] if y in ref]
                bary[x] = sum(ps) / len(ps) if ps else here[x]
            units: dict = {}
            for x in cur[r]:
                units.setdefault(key(x), []).append(x)
            ub = {k: sum(bary[x] for x in xs) / len(xs) for k, xs in units.items()}
            cur[r] = [x for k in sorted(units, key=lambda k: (ub[k], here[units[k][0]]))
                      for x in sorted(units[k], key=lambda x: (bary[x], here[x]))]
        c = count_crossings(cur, segs)
        if c < low:
            low, best = c, [list(layer) for layer in cur]
    return best, before, low


def line_crossings(lines: list[list[tuple[float, float]]]) -> int:
    """The crossings of the drawn relations, each as straight segments through its points. Ends that touch do not count."""
    segs = [(k, p, q) for k, pts in enumerate(lines) for p, q in zip(pts, pts[1:])]

    def side(o, a, b):
        v = (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
        return (v > 1e-9) - (v < -1e-9)
    n = 0
    for i, (ki, p1, q1) in enumerate(segs):
        for kj, p2, q2 in segs[i + 1:]:
            if ki == kj or max(p1[0], q1[0]) < min(p2[0], q2[0]) or max(p2[0], q2[0]) < min(p1[0], q1[0]):
                continue
            if side(p1, q1, p2) * side(p1, q1, q2) < 0 and side(p2, q2, p1) * side(p2, q2, q1) < 0:
                n += 1
    return n


def dag(nodes: list[dict], edges: list[dict], heads: list[dict], target: bool = False) -> dict:
    """The DAG layout of one view. Returns {"pos": {box: [x, y]}, "merge": {object: operation}, "alias": {id: box},
    "members": {component: [boxes]}, "edges", "groups" (the bands), "heads", "ranks", "crossings"}."""
    by = {n["id"]: n for n in nodes}
    merge = merges(nodes, edges)
    alias = dict(merge)
    members: dict[str, list[str]] = defaultdict(list)
    if target:
        comps = {n["id"] for n in nodes if n["type"] == "component"}
        for n in sorted(nodes, key=lambda n: (n.get("y", 0), n["id"])):
            if n["type"] != "component" and n.get("component") in comps and n["id"] not in merge:
                members[n["component"]].append(n["id"])
    members = dict(members)
    boxes = [n for n in nodes if n["id"] not in merge and n["id"] not in members]
    band_of = {m: c for c, ms in members.items() for m in ms}
    model = [(alias.get(e["from"], e["from"]), alias.get(e["to"], e["to"])) for e in edges
             if e["kind"] in RANKED and e["from"] not in members and e["to"] not in members]
    # the bands that relations of their boxes join already: a stated flow between them is not drawn again
    linked = {(band_of.get(a, a), band_of.get(b, b)) for a, b in ((alias.get(e["from"], e["from"]), alias.get(e["to"], e["to"])) for e in edges
              if e["from"] not in members and e["to"] not in members)}
    flowing = {x for p in model for x in p}

    def ends(c, out):   # the models of a band with no relation in from (or out to) the same band
        ms = set(members[c])
        inner = {(a if out else b) for a, b in model if a in ms and b in ms and a != b}
        es = [m for m in members[c] if m not in inner] or members[c]
        return sorted(es, key=lambda m: by[m].get("tool") == "terraform" and m not in flowing)   # a Terraform object off the data flow last
    drawn, pairs, seen = [], [], set()
    for e in edges:
        a, b = alias.get(e["from"], e["from"]), alias.get(e["to"], e["to"])
        ra, rb = [a], [b]
        if a in members or b in members:
            if (a, b) in linked:
                continue   # the relations between the boxes of the two bands show the flow
            ra = ends(a, True) if a in members else ra
            rb = ends(b, False) if b in members else rb
            a, b = ra[0], rb[0]
        k = (a, b, e["kind"], e.get("confidence"))
        if a == b or k in seen or a not in by or b not in by:
            continue
        seen.add(k)
        drawn.append({**e, "from": a, "to": b})
        if e["kind"] in RANKED:
            pairs += [(x, y) for x in ra for y in rb if x != y]
    ids = [n["id"] for n in sorted(boxes, key=lambda n: (n.get("x", 0), n.get("y", 0), n["id"]))]
    rank, back = ranks(ids, pairs)
    place_inputs(rank, [p for p in pairs if p not in back])
    ranked = {x for p in pairs for x in p}
    # A box with only access or "runs" relations goes next to its neighbours: one rank after the box that runs it,
    # else one rank before the box that it runs. Passes repeat until no box moves, so a chain of tasks
    # (LEG_RUN runs LEG_BUILD runs LEG_PUBLISH) keeps its order. A box waits while a box that runs it has no rank yet;
    # when no box can move, the first waiting box uses the boxes that it runs. A box with no relation at all goes to
    # the last rank of the other boxes of its band (for example a service user of a task band), else to rank 0.
    placed = {i for i in ids if i in ranked}
    todo = [i for i in ids if i not in ranked]
    while todo:
        moved = False
        for strict in (True, False):
            for i in list(todo):
                ins = [e["from"] for e in drawn if e["to"] == i and e["from"] in rank and e["from"] != i]
                outs = [e["to"] for e in drawn if e["from"] == i and e["to"] in rank and e["to"] != i]
                src = [rank[x] for x in ins if x in placed]
                dst = [rank[x] for x in outs if x in placed]
                if strict and any(x in todo for x in ins):
                    continue   # the box that runs it is not placed yet
                if src or dst:
                    rank[i] = max(src) + 1 if src else max(0, min(dst) - 1)
                    placed.add(i)
                    todo.remove(i)
                    moved = True
            if moved:
                break
        if not moved:
            break
    for i in todo:
        mates = [rank[m] for m in members.get(band_of.get(i), []) if m in placed and m != i]
        rank[i] = max(mates) if mates else 0
    for e in drawn:
        if (e["from"], e["to"]) in back:
            e["back"] = True
    # the dummy points of the long relations, and the segments between adjacent ranks
    init = {i: (by[i].get("y", 0), by[i].get("x", 0)) for i in ids}
    segs, chains = [], {}
    for k, e in enumerate(drawn):
        a, b = e["from"], e["to"]
        if rank[b] <= rank[a]:
            continue   # a back edge, or a relation in one rank: a curve, not ordered
        prev, chain = a, []
        for r in range(rank[a] + 1, rank[b]):
            d = f"~{k}:{r}"
            rank[d] = r
            t = (r - rank[a]) / (rank[b] - rank[a])
            init[d] = (init[a][0] + (init[b][0] - init[a][0]) * t, 0)
            segs.append((prev, d))
            prev = d
            chain.append(d)
        segs.append((prev, b))
        chains[k] = chain
    layers: list[list[str]] = [[] for _ in range(max(rank.values(), default=-1) + 1)]
    for i in sorted(rank, key=lambda i: init[i]):
        layers[rank[i]].append(i)
    group = {i: by[i]["group"] for i in ids}
    best, _, _ = order(layers, segs, group)
    pred, succ = defaultdict(list), defaultdict(list)
    for a, b in segs:
        pred[b].append(a)
        succ[a].append(b)
    rows = [place_rank(layer, group) for layer in best]
    cy = {}

    def centres(rank_items):
        for it in rank_items:
            for v, o in zip(it["vs"], it["off"]):
                cy[v] = it["top"] + o
    for layer_items in rows:   # down: each item from the top, at the median height of the boxes before it
        y = 0
        for it in layer_items:
            want = it_want(it, pred, cy)
            it["top"] = snap(max(y, want if want is not None else y), it, up=True)
            y = it["top"] + it["h"] + it["sp"]
        centres(layer_items)
    for nb, rs in ((succ, rows[::-1]), (pred, rows)):   # up, then down again: move an item to its neighbours where it fits
        for layer_items in rs:
            for j, it in enumerate(layer_items):
                if nb is succ and it_want(it, pred, cy) is not None and it_want(it, pred, cy) == it["top"]:
                    continue   # it is in line with the boxes before it already
                want = it_want(it, nb, cy)
                if want is None:
                    continue
                lo = layer_items[j - 1]["top"] + layer_items[j - 1]["h"] + layer_items[j - 1]["sp"] if j else 0
                hi = layer_items[j + 1]["top"] - it["sp"] - it["h"] if j + 1 < len(layer_items) else 1e9
                t = snap(want, it)
                t = snap(lo, it, up=True) if t < lo else t
                t = snap(hi, it, up=False) if t > hi else t
                if lo <= t <= hi:
                    it["top"] = t
            centres(layer_items)
    pos, bands = {}, []
    for r, layer_items in enumerate(rows):
        for it in layer_items:
            if it["g"] is not None:
                for v in it["vs"]:
                    pos[v] = [r * _COLW, cy[v] - _NH // 2]
                bands.append({"label": it["g"], "x": r * _COLW - 8, "y": it["top"], "w": _NW + 16, "h": it["h"],
                              "col": by[it["vs"][0]].get("col"), "band": True})
    for k, chain in chains.items():
        if chain:
            drawn[k]["via"] = [p for d in chain for p in ([rank[d] * _COLW, cy[d]], [rank[d] * _COLW + _NW, cy[d]])]
    placed = {i: {"x": p[0], "y": p[1], "w": _NW, "h": _NH} for i, p in pos.items()}
    right = routed(placed, drawn, bands)
    return {"pos": pos, "merge": {o: op for op, o in merge.items()}, "alias": alias, "members": members, "edges": drawn,
            "groups": bands, "heads": [{**h, "draw": False} for h in heads], "ranks": len(best),
            "crossings": drawn_crossings(placed, drawn), "right": right}


# DAG placement on a grid: a band top is a multiple of GRID, so each box centre is on the same lattice (CENTRE mod GRID).
GRID, CENTRE = 4, (_HEAD + _NH // 2) % 4


def place_rank(layer: list[str], group: dict[str, str]) -> list[dict]:
    """The items of one rank: a band for each run of one group (its boxes _NH + _GAP apart), a slot for each dummy point."""
    items: list[dict] = []
    for v in layer:
        g = group.get(v)
        if g is not None and items and items[-1]["g"] == g:
            items[-1]["vs"].append(v)
        else:
            items.append({"g": g, "vs": [v]})
    for it in items:
        n = len(it["vs"])
        if it["g"] is None:
            it.update(h=DUMMY, sp=4, off=[DUMMY // 2])
        else:
            it.update(h=_HEAD + n * (_NH + _GAP) + 4, sp=20, off=[_HEAD + _NH // 2 + j * (_NH + _GAP) for j in range(n)])
    return items


def it_want(it: dict, nb: dict, cy: dict) -> float | None:
    """The top of an item that puts its boxes at the median height of their neighbours (nb), or None."""
    tops = [median(ys) - o for v, o in zip(it["vs"], it["off"]) if (ys := [cy[p] for p in nb[v] if p in cy])]
    return snap(median(tops), it) if tops else None


def snap(t: float, it: dict, up: bool | None = None) -> int:
    """The top on the grid nearest to t (or the first at or above it, or at or below it), so the centre is on the lattice."""
    m = (CENTRE - it["off"][0]) % GRID
    if up is True:
        return int(-(-(t - m) // GRID) * GRID + m)
    if up is False:
        return int(((t - m) // GRID) * GRID + m)
    return int(round((t - m) / GRID) * GRID + m)


def drawn_crossings(boxes: dict[str, dict], edges: list[dict]) -> int:
    """The crossings of the curved lines, each counted as straight segments from the right side of a box to the left
    side of the next, through the dummy points. A DAG back edge with a lane ("lane", set by routed) goes around below
    the boxes on it, as the page draws it."""
    lines = []
    for e in edges:
        a, b = boxes.get(e["from"]), boxes.get(e["to"])
        if a and b:
            p, q = (a["x"] + a.get("w", _NW), a["y"] + a.get("h", _NH) / 2), (b["x"] - 2, b["y"] + b.get("h", _NH) / 2)
            if e.get("back") and e.get("lane") is not None:
                lines.append([p, (p[0], e["lane"]), (q[0], e["lane"]), q])
            else:
                lines.append([p, *[tuple(v) for v in e.get("via") or []], q])
    return line_crossings(lines)


def routed(boxes: dict[str, dict], edges: list[dict], rects: list[dict]) -> dict:
    """The right-angle lines (pipewright/route.py): keep the points in each edge ("pts", "loop", "up", "lane"). Returns
    {"crossings" of these lines, "shift": the columns that move right for them}."""
    rs, shift = route(boxes, edges, rects, _NW)
    for e, r in zip(edges, rs):
        if r:
            e.update(r)
    return {"crossings": line_crossings([r["pts"] for r in rs if r]), "shift": shift}


def overview_groups(nodes: list[dict], edges: list[dict], heads: list[dict]) -> dict:
    """The Overview of the current view: one box for each group of the Layers layout, in its column and in the Layers
    order, and the relations between the boxes added up by kind and confidence."""
    colx = {h["label"]: h["x"] for h in heads}
    boxes: dict[tuple, dict] = {}
    of, types = {}, defaultdict(lambda: defaultdict(int))
    for n in sorted(nodes, key=lambda n: (n["x"], n["y"])):
        k = (n["col"], n["group"])
        b = boxes.setdefault(k, {"id": f"grp:{n['col']}|{n['group']}", "type": "group", "layer": n["layer"], "col": n["col"],
                                 "group": n["group"], "members": [], "status": "missing"})
        b["members"].append(n["id"])
        if n["status"] == "exists":
            b["status"] = "exists"
        types[b["id"]][n["type"]] += 1
        of[n["id"]] = b["id"]
    y: dict[str, int] = defaultdict(int)
    for b in boxes.values():
        b.update(name=f"{len(b['members'])} · {b['group']}", fill_type=max(types[b["id"]], key=types[b["id"]].get),
                 types=dict(types[b["id"]]), x=colx[b["col"]], y=y[b["col"]], w=_NW, h=_NH)
        y[b["col"]] += _NH + _GAP + 12
    agg: dict[tuple, int] = defaultdict(int)
    for e in edges:
        a, b = of.get(e["from"]), of.get(e["to"])
        if a and b and a != b:
            agg[(a, b, e["kind"], e["confidence"])] += 1
    out = [{"from": a, "to": b, "kind": kd, "confidence": c, "n": n} for (a, b, kd, c), n in agg.items()]
    ns = list(boxes.values())
    bs = {b["id"]: b for b in ns}
    return {"nodes": ns, "edges": out, "alias": of, "groups": [], "heads": heads,
            "crossings": drawn_crossings(bs, out), "right": routed(bs, out, [])}


def overview_components(nodes: list[dict], edges: list[dict], heads: list[dict]) -> dict:
    """The Overview of the target view: only the components, one column for each layer, and their flows. The dbt and
    Terraform objects of a component are in its box as counts ("parts"), and their relations to the objects of other
    components are relations between the two components."""
    comps = [n for n in nodes if n["type"] == "component"]
    ids = {c["id"] for c in comps}
    of = {c["id"]: c["id"] for c in comps}
    parts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for n in nodes:
        if n["id"] not in ids and n.get("component") in ids:
            of[n["id"]] = n["component"]
            parts[n["component"]]["terraform" if n.get("tool") == "terraform" else "dbt"] += 1
    cols = [h for h in heads if any(c.get("col") == h["label"] for c in comps)]
    colx = {h["label"]: k * _COLW for k, h in enumerate(cols)}
    y: dict[str, int] = defaultdict(int)
    out = []
    for c in sorted(comps, key=lambda c: (c.get("x", 0), c.get("y", 0))):
        p = dict(parts.get(c["id"], {}))
        h = _NH + 14 if p else _NH   # a second line for the counts
        out.append({**c, "x": colx[c["col"]], "y": y[c["col"]], "h": h, "head": False, "group": c["layer"], **({"parts": p} if p else {})})
        y[c["col"]] += h + _GAP + 12
    seen: dict[tuple, dict] = {}
    for e in edges:
        a, b = of.get(e["from"]), of.get(e["to"])
        if not a or not b or a == b:
            continue
        k = (a, b, e["kind"])
        if k in seen:
            seen[k]["n"] = seen[k].get("n", 1) + 1
        else:
            seen[k] = {**e, "from": a, "to": b}
    es = list(seen.values())
    hs = [{"label": h["label"], "x": colx[h["label"]], "text": h["label"].split(" · ")[0]} for h in cols]
    bs = {c["id"]: c for c in out}
    return {"nodes": out, "edges": es, "groups": [], "heads": hs, "alias": {k: c for k, c in of.items() if k != c},
            "crossings": drawn_crossings(bs, es), "right": routed(bs, es, [])}


def layout(view: dict) -> dict:
    """The three Map layouts of a lineage view or a target view (see the module docstring). Returns the view data of
    the page: {"nodes" (copies, placed in Layers), "edges", "groups", "heads", "layouts"}."""
    nodes, edges = [dict(n) for n in view["nodes"]], view["edges"]
    target = view["view"] == "target"
    if target:
        groups, heads = _target_columns(nodes, edges, view.get("flows") or [], view["layers"])
    else:
        groups, heads = _lineage_columns(nodes, edges, view["layers"])
    return {"nodes": nodes, "edges": edges, "groups": groups, "heads": heads,
            "layouts": _layouts(nodes, edges, heads, target, groups)}


def _lineage_columns(nodes: list[dict], edges: list[dict], layers: list[str]) -> tuple[list[dict], list[dict]]:
    """Place the lineage view in Layers: two columns for each layer (its operations, then its objects), the nodes
    grouped, and ordered by the mean position of their neighbours. Sets x, y, w, h and col of each node."""
    def col_of(n):
        op = n["type"] == "operation"
        return (layers.index(n["layer"]) * 2 + (0 if op else 1), n["layer"] + (" · operations" if op else ""))
    cols = sorted({col_of(n) for n in nodes})
    xs = {c: i * _COLW for i, c in enumerate(cols)}
    nbr = defaultdict(set)
    for e in edges:
        nbr[e["from"]].add(e["to"])
        nbr[e["to"]].add(e["from"])
    order = {n["id"]: i for i, n in enumerate(sorted(nodes, key=lambda n: (n["group"], n["name"])))}
    pos = {}
    for _ in range(6):
        pos, groups = {}, []
        for c in cols:
            members = [n for n in nodes if col_of(n) == c]
            by_g = defaultdict(list)
            for n in members:
                by_g[n["group"]].append(n)
            gscore = {g: sum(order[n["id"]] for n in ns) / len(ns) for g, ns in by_g.items()}
            y = 0
            for g in sorted(by_g, key=gscore.get):
                ns = sorted(by_g[g], key=lambda n: order[n["id"]])
                gy = y
                y += _HEAD
                for n in ns:
                    pos[n["id"]] = (xs[c], y)
                    y += _NH + _GAP
                groups.append({"label": g, "x": xs[c] - 8, "y": gy, "w": _NW + 16, "h": y - gy + 4, "col": c[1]})
                y += 18
        # barycentre: mean y of the neighbours, then re-rank
        bary = {}
        for n in nodes:
            ys = [pos[m][1] for m in nbr[n["id"]] if m in pos]
            bary[n["id"]] = sum(ys) / len(ys) if ys else pos[n["id"]][1]
        order = {i: r for r, i in enumerate(sorted(bary, key=lambda i: (bary[i], i)))}
    for n in nodes:
        n["x"], n["y"], n["w"], n["h"] = pos[n["id"]][0], pos[n["id"]][1], _NW, _NH
        n["col"] = col_of(n)[1]      # the column filter hides a column by this name
    return groups, [{"label": c[1], "x": xs[c]} for c in cols]


def _flow_order(comps: list[dict], flows: list[dict]) -> dict[str, int]:
    """The rank of each target component: a topological order of the stated data flows ("runs" is not a data flow),
    with ties in the order of TARGET.yml. The components with no flow come last. A cycle is broken in the order of TARGET.yml."""
    pos = {c["id"]: k for k, c in enumerate(comps)}
    succ, indeg, linked = defaultdict(set), dict.fromkeys(pos, 0), set()
    for f in flows:
        a, b = f.get("from"), f.get("to")
        if f.get("kind", "flow") != "runs" and a in pos and b in pos and a != b and b not in succ[a]:
            succ[a].add(b)
            indeg[b] += 1
            linked |= {a, b}
    order, done = [], set()
    ready = sorted((i for i in pos if not indeg[i]), key=pos.get)
    while len(order) < len(pos):
        if not ready:
            ready = [min((i for i in pos if i not in done), key=pos.get)]
        i = ready.pop(0)
        if i in done:
            continue
        order.append(i)
        done.add(i)
        for j in succ[i]:
            indeg[j] -= 1
            if not indeg[j] and j not in done:
                ready = sorted(ready + [j], key=pos.get)
    return {i: k for k, i in enumerate(sorted(order, key=lambda i: (i not in linked, order.index(i))))}


def _op_order(ops: list[dict]) -> list[dict]:
    """The operations of one group: a model after the models of the group that it refs, then by name."""
    by = {o["model"]: o for o in ops}
    deps = {m: {r for r in o.get("refs") or [] if r in by and r != m} for m, o in by.items()}
    out, done = [], set()
    while len(out) < len(by):
        todo = sorted(m for m in by if m not in done)
        m = next((x for x in todo if deps[x] <= done), todo[0])   # todo[0] breaks a cycle
        out.append(by[m])
        done.add(m)
    return out


def _target_columns(nodes: list[dict], edges: list[dict], flows: list[dict], layers: list[str]) -> tuple[list[dict], list[dict]]:
    """Place the target view in Layers: one column for each layer, or two (operations, then models) for a layer with
    operations. The components (in the order of TARGET.yml) are ranked by their stated flows. Sets x, y, w, h and col
    of each node.

    The groups of a layer are in the flow order of their components, the same in both columns. A component
    with operations leads its group. Each model is on the row of the operation that writes it. Inputs come after the models.
    """
    rank = _flow_order([n for n in nodes if n["type"] == "component"], flows)
    has_ops = {n["layer"] for n in nodes if n["type"] == "operation"}
    cols = []
    for layer in layers:
        if any(n["layer"] == layer for n in nodes):
            cols += [(layer, 0, layer + " · operations"), (layer, 1, layer)] if layer in has_ops else [(layer, 0, layer)]
    xs = {(c[0], c[1]): k * _COLW for k, c in enumerate(cols)}
    label = {(c[0], c[1]): c[2] for c in cols}
    writes = {e["from"]: e["to"] for e in edges if e["kind"] == "writes"}
    ids = {n["id"]: n for n in nodes}

    def side(n):
        return 0 if n["layer"] not in has_ops or n["type"] in ("component", "operation") else 1

    def grank(ms):
        return min(rank.get(m["id"] if m["type"] == "component" else m.get("component"), len(rank)) for m in ms)
    groups = []
    for layer in dict.fromkeys(c[0] for c in cols):
        by_g = defaultdict(list)
        for n in nodes:
            if n["layer"] == layer:
                by_g[n["group"]].append(n)
        y = 0
        for g in sorted(by_g, key=lambda g: (grank(by_g[g]), g)):
            ms = by_g[g]
            lead = sorted((m for m in ms if m["type"] == "component"), key=lambda m: (rank.get(m["id"], len(rank)), m["name"]))
            infra = sorted((m for m in ms if m.get("tool") == "terraform"), key=lambda m: (m.get("seq", 0), m["name"]))   # under the component
            ops = _op_order([m for m in ms if m["type"] == "operation"])
            left = lead + infra + ops
            right = [None] * len(lead + infra) + [ids.get(writes.get(o["id"])) for o in ops]
            placed = {m["id"] for m in left + right if m}
            rest = sorted((m for m in ms if m["id"] not in placed), key=lambda m: m["name"])
            left += [m for m in rest if side(m) == 0]
            right += [m for m in rest if side(m) == 1]
            rows = max(len(left), len(right))
            for s, ns in ((0, left), (1, right)):
                if not any(ns):
                    continue
                for r, m in enumerate(ns):
                    if m:
                        m.update(x=xs[(layer, s)], y=y + _HEAD + r * (_NH + _GAP), w=_NW, h=_NH, col=label[(layer, s)])
                groups.append({"label": g, "x": xs[(layer, s)] - 8, "y": y, "w": _NW + 16, "h": _HEAD + rows * (_NH + _GAP) + 4, "col": label[(layer, s)]})
            y += _HEAD + rows * (_NH + _GAP) + 18
    return groups, [{"label": c[2], "x": xs[(c[0], c[1])]} for c in cols]


def _layouts(nodes: list[dict], edges: list[dict], heads: list[dict], target: bool = False, groups: list[dict] | None = None) -> dict:
    """The layouts of one view for the page. Layers is the view data itself, which does not change: here it gets the
    crossings of its curved lines, and "right": the right-angle lines ("routes", one for each edge, in order), their
    crossings and the column shift (pipewright/route.py). DAG and Overview keep the right-angle points in their edges."""
    rs, shift = route({n["id"]: n for n in nodes}, edges, groups or [], _NW)
    layers = {"crossings": drawn_crossings({n["id"]: n for n in nodes}, edges),
              "right": {"routes": rs, "crossings": line_crossings([r["pts"] for r in rs if r]), "shift": shift}}
    return {"layers": layers, "dag": dag(nodes, edges, heads, target),
            "overview": (overview_components if target else overview_groups)(nodes, edges, heads)}
