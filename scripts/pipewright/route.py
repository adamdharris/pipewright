"""Right-angle routes for the relations of the pipeline map, in each layout (pipewright/layout.py), for the line style
"Right angles". The curved lines (the default) do not use them.

A relation goes from a port on the side of its source box to a port on the side of its target box. In each gap between
two columns it has a "hop": a horizontal stub from one port, a vertical part on a track, and a horizontal stub to the
next port. Between columns it passes on a free height: a dummy point of the DAG layout, or a corridor between the groups
that no other relation uses there.

- Forward: from the right side of the source to the left side of the target.
- Same layer, back one column (Layers: an object that an operation of its own layer reads): from the left side of the
  object to the right side of the operation, in the gap between them. It does not leave the band of the layer.
- Same column: from the left side of the source to the left side of the target, in the gap on the left.
- Back to an earlier layer: up to a lane above all boxes, dotted ("up"). A DAG back edge (a cycle) goes to a lane
  below the boxes that it passes. The relations into one target share one lane.

Ports: one port on a side for each box, direction and kind, so one source has one exit (a trunk) and one target has
one entry for each kind. The ports of the two sides of a gap are at least MIN_TRACK apart in height, so two stubs of
different relations never lie on one line, except a straight line from one port to the port across the gap.

Tracks: a hop goes on the track of its source port, or on the track of its target port when more relations come into
that port in the gap (a trunk near the target). The order of the tracks in a gap starts from their direction; then
each track moves to the place with the fewest crossings, and never to a place where its stub lies on the stub of
another track. Two tracks that do not overlap in height share one x. A gap with too many tracks for TRACK px moves
the columns to its right ("shift"): only for the right-angle lines.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from statistics import median

PAD, MIN_TRACK, TRACK, PORT, LANE = 8, 4, 6, 5, 6   # group margin, min and wanted track spacing, port and lane spacing
UP = 40                                                # the first lane above the boxes (above the column headings)


def _free(blocked: list[tuple[float, float]], want: float, used: set[float], below: float | None = None) -> float:
    """The height nearest to want that no blocked interval covers and no used height is near. below: only under it."""
    spans = sorted(blocked)
    merged: list[list[float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    cands = []
    if below is None:
        edges = [-1e9] + [v for m in merged for v in m] + [1e9]
        ends = [v for m in merged for v in m] or [want]
        for a, b in zip(edges[::2], edges[1::2]):   # the free intervals between the blocked ones
            lo, hi = max(a + 4, min(ends) - 800), min(b - 4, max(ends) + 800)
            y = lo
            while y <= hi:
                cands.append(y)
                y += MIN_TRACK
        if not any(a < want < b for a, b in merged):
            cands.append(want)
    else:
        cands = [below + 16 + LANE * i for i in range(200)]
    ok = [y for y in cands if all(abs(y - u) >= MIN_TRACK for u in used)]
    return min(ok or cands or [want], key=lambda y: (abs(y - want), y))


def _cross(p: dict, q: dict) -> int:
    """The cost when track p is left of track q: each crossing of a stub of one track with the vertical part of a
    relation on the other, and 1000 when a stub of p to the right lies on a stub of q to the left (two relations on
    one line) and the two relations do not share their source or their target."""
    n = 0
    for a, b, side in ((p, q, "R"), (q, p, "L")):
        for sa in a["segs"]:
            for y, s in sa["st"]:
                if s == side:
                    n += sum(1 for sb in b["segs"] if min(sb["st"][0][0], sb["st"][1][0]) < y < max(sb["st"][0][0], sb["st"][1][0]))
    for sp in p["segs"]:
        for y1, s1 in sp["st"]:
            if s1 == "R":
                for sq in q["segs"]:
                    if sp["fr"] != sq["fr"] and sp["to"] != sq["to"]:
                        n += sum(1000 for y2, s2 in sq["st"] if s2 == "L" and abs(y1 - y2) < MIN_TRACK)
    return n


def _order(tracks: list[dict]) -> list[dict]:
    def key(t):
        yi = next((y for y, s in sorted(t["stubs"]) if s == "L"), t["lo"])
        yo = [y for y, s in t["stubs"] if s == "R"] or [yi]
        return (0, -yi, -median(yo)) if median(yo) >= yi else (1, yi, median(yo))
    ts = sorted(tracks, key=key)
    for _ in range(3):   # sifting: move each track to the place where it crosses the fewest other tracks
        for t in list(ts):
            idx = ts.index(t)
            ts.remove(t)
            before = [_cross(u, t) for u in ts]
            after = [_cross(t, u) for u in ts]
            costs = [sum(after)]
            for i in range(len(ts)):
                costs.append(costs[-1] + before[i] - after[i])
            ts.insert(min(range(len(costs)), key=lambda i: (costs[i], abs(i - idx))), t)
    return ts


def _place(ks: list, pref: dict, lo: float, hi: float, cost) -> dict:
    """The heights of the ports of one side of a box, in order, at least PORT apart (less when they do not fit), each
    between lo and hi on a 1 px grid, with the least cost (cost(port, y))."""
    n = len(ks)
    ys = [lo + i for i in range(int(hi - lo) + 1)] or [(lo + hi) / 2]
    sp = PORT if n == 1 or (n - 1) * PORT <= hi - lo else max(1, math.floor((hi - lo) / (n - 1)))
    inf = float("inf")
    best = [[cost(ks[0], y) for y in ys]] + [[inf] * len(ys) for _ in ks[1:]]
    back = [[-1] * len(ys) for _ in ks]
    for j in range(1, n):
        run, arg, p = inf, -1, 0
        for yi, y in enumerate(ys):
            while p < len(ys) and ys[p] <= y - sp + 1e-9:
                if best[j - 1][p] < run:
                    run, arg = best[j - 1][p], p
                p += 1
            if arg >= 0:
                best[j][yi], back[j][yi] = run + cost(ks[j], y), arg
    end = min(range(len(ys)), key=lambda i: best[-1][i])
    if best[-1][end] == inf:
        return {k: pref[k] for k in ks}
    out, yi = {}, end
    for j in range(n - 1, -1, -1):
        out[ks[j]] = ys[yi]
        yi = back[j][yi]
    return out


def route(boxes: dict[str, dict], edges: list[dict], rects: list[dict], nw: float = 230) -> tuple[list[dict | None], list[list[float]]]:
    """Route each relation. boxes: {id: {x, y, w, h, layer}}; edges may have "via" (DAG dummy points: [left, right]
    pairs) and "back" (a DAG back edge). rects: the groups or bands, which a corridor does not cross. Changes nothing in
    its input. Returns (routes, shift): for each edge {"pts": [[x, y], ...], "loop": it uses a lane, "up": the lane is
    above the boxes, "lane": the height of the lane} or None when an end has no box; and [[column x, new x], ...] for
    the columns that move right because a gap needs room for its tracks."""
    cols = sorted({b["x"] for b in boxes.values()} | {p[0] for e in edges for p in (e.get("via") or [])[::2]})
    ci = {x: i for i, x in enumerate(cols)}
    blocked = defaultdict(list)
    for r in list(rects) + list(boxes.values()):
        for x, i in ci.items():
            if r["x"] < x + nw + PAD and r["x"] + r.get("w", nw) > x - PAD:
                blocked[i].append((r["y"] - 3, r["y"] + r.get("h", 26) + 3))
    bottom = {i: max((b for _, b in blocked[i]), default=0) for i in range(len(cols))}
    for e in edges:
        for p in (e.get("via") or [])[::2]:
            bottom[ci[p[0]]] = max(bottom[ci[p[0]]], p[1] + 10)
    top = min([r["y"] for r in list(rects) + list(boxes.values())], default=0)
    cy = {k: b["y"] + b.get("h", 26) / 2 for k, b in boxes.items()}
    col = {k: ci[b["x"]] for k, b in boxes.items()}
    live = [k for k, e in enumerate(edges) if e["from"] in boxes and e["to"] in boxes and e["from"] != e["to"]]

    # 1. the hops of each relation. An end is ("p", port) or ("f", name of a fixed height), and the side of the gap
    # that its stub goes to ("L" or "R"). A port is (box, side of the box, "out" or "in", kind).
    fixed: dict = {}
    hops: list[dict] = []
    plans: dict[int, dict] = {}
    corridors: list[int] = []
    lanes: dict[tuple, list[int]] = defaultdict(list)

    def hop(k, g, s, t):
        plans[k]["hops"].append(len(hops))
        hops.append({"k": k, "g": g, "s": s, "t": t})
    for k in live:
        e = edges[k]
        a, b, kd = e["from"], e["to"], e["kind"]
        ia, ib = col[a], col[b]
        la, lb = boxes[a].get("layer"), boxes[b].get("layer")
        plans[k] = {"hops": [], "lane": None}
        if ib > ia and not e.get("back"):
            mids, via = list(range(ia + 1, ib)), e.get("via") or []
            if mids and len(via) == 2 * len(mids):
                for j in range(len(mids)):
                    fixed[("d", k, j)] = via[2 * j][1]
                ms = [("f", ("d", k, j)) for j in range(len(mids))]
            elif mids:
                ms = [("f", ("c", k))] * len(mids)
                corridors.append(k)
            else:
                ms = []
            seq = [("p", (a, "R", "out", kd))] + ms + [("p", (b, "L", "in", kd))]
            for j in range(len(seq) - 1):
                hop(k, ia + j, (*seq[j], "L"), (*seq[j + 1], "R"))
        elif ib == ia - 1 and la is not None and la == lb and not e.get("back"):
            hop(k, ib, ("p", (a, "L", "out", kd), "R"), ("p", (b, "R", "in", kd), "L"))
        elif ib == ia and not e.get("back"):
            hop(k, ia - 1, ("p", (a, "L", "out", kd), "R"), ("p", (b, "L", "in", kd), "R"))
        else:
            name = ("l", b, "down" if e.get("back") else "up")
            lanes[name].append(k)
            plans[k]["lane"] = name
            hop(k, ia, ("p", (a, "R", "out", kd), "L"), ("f", name, "L"))
            hop(k, ib - 1, ("f", name, "R"), ("p", (b, "L", "in", kd), "R"))

    # 2. the ports: on each side of a box in the order of the heights of their other ends, then apart from the ports
    # and dummy points across the gap
    def far(h, end):   # the height of the other end of a hop, for the order of the ports
        e = edges[h["k"]]
        o = h["t"] if end == "s" else h["s"]
        if o[0] == "f":
            return fixed.get(o[1], cy[e["to"] if end == "s" else e["from"]]) if o[1][0] != "l" else (-1e6 if o[1][2] == "up" else 1e6)
        return cy[o[1][0]]
    faces: dict[tuple, dict] = defaultdict(lambda: defaultdict(list))
    bound = {}
    for h in hops:
        for end in ("s", "t"):
            typ, ref, side = h[end]
            if typ == "p":
                faces[(ref[0], ref[1])][ref].append(far(h, end))
                bound[(ref[0], ref[1])] = (h["g"], side)
    pref = {}
    for (b, _), ps in faces.items():
        ks = sorted(ps, key=lambda p: (median(ps[p]), p[2], p[3]))
        hgt = boxes[b].get("h", 26)
        s = min(PORT, (hgt - 8) / (len(ks) - 1)) if len(ks) > 1 else 0
        for i, p in enumerate(ks):
            pref[p] = cy[b] + (i - (len(ks) - 1) / 2) * s
        faces[(b, _)] = ks
    links, at = set(), defaultdict(list)   # at[(gap, side)]: the fixed heights and faces on that side of the gap
    for h in hops:
        (_, r1, s1), (_, r2, s2) = h["s"], h["t"]
        if s1 != s2:
            links |= {(r1, r2), (r2, r1)}
        for typ, ref, side in (h["s"], h["t"]):
            if typ == "f" and ref[0] == "d":
                at[(h["g"], side)].append(("f", ref))
    for f, (g, side) in bound.items():
        at[(g, side)].append(("face", f))
    py: dict = {}

    def stubs(g, side):   # [(y, ref)] of one side of a gap, from what is placed
        out = []
        for typ, ref in at[(g, side)]:
            if typ == "f":
                out.append((fixed[ref], ref))
            else:
                out += [(py[p], p) for p in faces[ref] if p in py]
        return out

    def place(f):
        g, side = bound[f]
        opp = stubs(g, "R" if side == "L" else "L")
        b = boxes[f[0]]

        def cost(p, y):
            c = abs(y - pref[p])
            for fy, ref in opp:
                d = abs(y - fy)
                if (p, ref) in links:
                    c += -6 if d < 0.5 else 60 if d < MIN_TRACK else 0
                elif d < MIN_TRACK:
                    c += 1000
            return c
        py.update(_place(faces[f], pref, math.ceil(b["y"] + 4), math.floor(b["y"] + b.get("h", 26) - 4), cost))
    order = sorted(bound, key=lambda f: (bound[f][0], bound[f][1], cy[f[0]]))
    for _ in range(2):   # the left side of each gap, then the right side; again with both placed
        for f in order:
            if bound[f][1] == "L":
                place(f)
        for f in order:
            if bound[f][1] == "R":
                place(f)

    # 3. the corridors of the long relations, then the lanes, each on a height that no stub of its gaps uses
    gused: dict[int, list] = defaultdict(list)
    for (g, side), items in at.items():
        gused[g] += stubs(g, side)

    def end_y(end):
        return py[end[1]] if end[0] == "p" else fixed[end[1]]
    for k in sorted(corridors, key=lambda k: (col[edges[k]["from"]], py[(edges[k]["from"], "R", "out", edges[k]["kind"])])):
        e = edges[k]
        ia, ib = col[e["from"]], col[e["to"]]
        own = {(e["from"], "R", "out", e["kind"]), (e["to"], "L", "in", e["kind"])}
        used = {y for g in range(ia, ib) for y, ref in gused[g] if ref not in own}
        # not above the boxes: the column headings and the lanes of the back relations are there
        y = _free([(-1e9, top)] + [s for i in range(ia + 1, ib) for s in blocked[i]], py[(e["from"], "R", "out", e["kind"])], used)
        fixed[("c", k)] = y
        for g in range(ia, ib):
            gused[g].append((y, ("c", k)))
    for n in sorted(lanes, key=lambda n: (n[2], cy[n[1]] if n[2] == "down" else -cy[n[1]])):
        lo, hi = col[n[1]], max(col[edges[k]["from"]] for k in lanes[n])
        gs = range(lo - 1, hi + 1)
        used = {y for g in gs for y, ref in gused[g]}
        if n[2] == "up":
            y = next(y for y in (top - UP - LANE * i for i in range(500)) if all(abs(y - u) >= MIN_TRACK for u in used))
        else:
            y = _free([], 0, used, max(bottom[i] for i in range(lo, hi + 1)))
        fixed[n] = y
        for g in gs:
            gused[g].append((y, n))

    # 4. the tracks: a hop goes on the track of its source port, or of its target port when more relations come in
    fan_s, fan_t = Counter(), Counter()
    for h in hops:
        h["ys"], h["yt"] = end_y(h["s"]), end_y(h["t"])
        h["straight"] = h["s"][2] != h["t"][2] and abs(h["ys"] - h["yt"]) < 0.5
        if not h["straight"]:
            fan_s[(h["g"], h["s"][1])] += h["s"][0] == "p"
            fan_t[(h["g"], h["t"][1])] += h["t"][0] == "p"
    tracks: dict[tuple, dict] = {}
    for h in hops:
        if h["straight"]:
            continue
        e, g, (ts, rs, _), (tt, rt, _) = edges[h["k"]], h["g"], h["s"], h["t"]
        if ts == "p" and (tt != "p" or fan_t[(g, rt)] <= fan_s[(g, rs)]):
            key = ("out", rs)
        elif tt == "p":
            key = ("in", rt)
        else:
            key = ("e", h["k"])
        st = [(h["ys"], h["s"][2]), (h["yt"], h["t"][2])]
        t = tracks.setdefault((g, key), {"gap": g, "stubs": set(), "segs": []})
        t["stubs"] |= set(st)
        t["segs"].append({"st": st, "fr": e["from"], "to": e["to"]})
        h["track"] = (g, key)
    by_gap = defaultdict(list)
    for key, t in tracks.items():
        ys = [y for y, _ in t["stubs"]]
        t.update(lo=min(ys), hi=max(ys), key=key)
        by_gap[t["gap"]].append(t)
    slots = {}
    for g, ts in by_gap.items():
        done: list[dict] = []
        for t in _order(ts):
            t["slot"] = 1 + max((u["slot"] for u in done if u["lo"] - MIN_TRACK < t["hi"] and t["lo"] < u["hi"] + MIN_TRACK), default=-1)
            done.append(t)
        slots[g] = 1 + max(t["slot"] for t in ts)
    # widen a gap that is too narrow, then place the tracks
    shift, extra = {}, 0
    for i, x in enumerate(cols):
        shift[x] = x + extra
        if i + 1 < len(cols):
            room = cols[i + 1] - x - nw - 2 * PAD
            extra += max(0, (slots.get(i, 0) + 1) * TRACK - room)
    xs = [shift[x] for x in cols]

    def tx(key):
        t = tracks[key]
        g, n = t["gap"], slots[t["gap"]]
        if g < 0:
            return xs[0] - PAD - (n - t["slot"]) * TRACK
        left = xs[g] + nw + PAD
        if g + 1 >= len(xs):
            return left + (t["slot"] + 1) * TRACK
        return left + (t["slot"] + 1) * (xs[g + 1] - PAD - left) / (n + 1)

    def port_x(p):
        b = boxes[p[0]]
        x = shift[b["x"]]
        if p[1] == "R":
            return x + b.get("w", nw) + (2 if p[2] == "in" else 0)
        return x - (2 if p[2] == "in" else 0)
    out: list[dict | None] = [None] * len(edges)
    for k, p in plans.items():
        hs = [hops[i] for i in p["hops"]]
        pts = [[port_x(hs[0]["s"][1]), hs[0]["ys"]]]
        for h in hs:
            if not h["straight"]:
                x = tx(h["track"])
                pts += [[x, h["ys"]], [x, h["yt"]]]
        pts.append([port_x(hs[-1]["t"][1]), hs[-1]["yt"]])
        r = {"pts": [[round(x, 1), round(y, 1)] for x, y in pts], "loop": p["lane"] is not None}
        if p["lane"]:
            r.update(up=p["lane"][2] == "up", lane=fixed[p["lane"]])
        out[k] = r
    return out, [[x, nx] for x, nx in shift.items() if nx != x]


def overlaps(edges: list[dict], routes: list[dict | None], gap: float = MIN_TRACK) -> list[tuple[int, int]]:
    """The pairs of relations (indexes) with two parallel segments nearer than gap that overlap in their extent,
    when the two relations share neither their source nor their target (a trunk). 0 pairs is the rule."""
    segs = []
    for k, r in enumerate(routes):
        for p, q in zip((r or {}).get("pts", []), (r or {}).get("pts", [])[1:]):
            if p[0] == q[0] and p[1] != q[1]:
                segs.append((k, 0, p[0], min(p[1], q[1]), max(p[1], q[1])))
            elif p[1] == q[1] and p[0] != q[0]:
                segs.append((k, 1, p[1], min(p[0], q[0]), max(p[0], q[0])))
    segs.sort(key=lambda s: (s[1], s[2]))
    out = set()
    for i, (k1, o1, c1, a1, b1) in enumerate(segs):
        for k2, o2, c2, a2, b2 in segs[i + 1:]:
            if o2 != o1 or c2 - c1 >= gap:
                break
            if k1 == k2 or min(b1, b2) - max(a1, a2) <= 0.5:
                continue
            e1, e2 = edges[k1], edges[k2]
            if e1["from"] != e2["from"] and e1["to"] != e2["to"]:
                out.add((min(k1, k2), max(k1, k2)))
    return sorted(out)
