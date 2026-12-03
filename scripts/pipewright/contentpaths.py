"""Content paths for the pipeline map: how one column moves from the landing to its last tables.

SCOPE.yml names the column, for example:

    content_paths:
      - column: CLAUSE_TEXT
        name: "How the clause text flows"

The path is every node on some route from a landing location to the last tables that hold the
column, without routes through an external system, a role or an integration. The operations that
read a table on the path, but are not on it, are listed as "read next by". Only the model and the database metadata are
used: no table content is read.
"""
from __future__ import annotations

from collections import defaultdict

EXCLUDE = {"external_system", "integration", "role", "database_client"}


def reach(seeds, adj, keep=None) -> set:
    """The seeds and every node that adj leads to from them. keep(node id): follow only the nodes it accepts."""
    seen, todo = set(seeds), list(seeds)
    while todo:
        for j in adj.get(todo.pop(), ()):
            if j not in seen and (keep is None or keep(j)):
                seen.add(j)
                todo.append(j)
    return seen


def content_paths(nodes: list[dict], edges: list[dict], schemas: dict, specs: list[dict]) -> list[dict]:
    ids = {n["id"]: n for n in nodes}
    ok = {i for i, n in ids.items() if n["type"] not in EXCLUDE}
    down, up = defaultdict(list), defaultdict(list)
    for e in edges:
        if e["from"] in ok and e["to"] in ok:
            down[e["from"]].append(e["to"])
            up[e["to"]].append(e["from"])
    starts = sorted(i for i in ok if ids[i]["type"] == "external_location")
    fwd = reach(starts, down)
    columns = {i: {c.upper() for c in (schemas.get(str(ids[i].get("fq") or "").upper()) or {}).get("columns") or []} for i in fwd}
    out = []
    for spec in specs or []:
        col = str(spec.get("column") or "").upper()
        carriers = {i for i in fwd if col in columns[i]}
        if not col or not carriers:
            continue
        sinks = sorted(c for c in carriers if not ((reach([c], down) - {c}) & carriers))
        flow = fwd & reach(sinks, up)
        # where the text leaves the path: the readers of any table on it that are not on it
        readers = sorted({j for c in carriers & flow for j in down.get(c, []) if j not in flow})
        memo: dict[str, list[str]] = {}

        def longest(i, seen=frozenset()):
            if i in memo:
                return memo[i]
            tails = [longest(j, seen | {i}) for j in down.get(i, []) if j in flow and j not in seen]
            best = max((t for t in tails if t), key=len, default=[])
            memo[i] = [i] + best if best or i in sinks else []
            return memo[i]
        steps = max((longest(s) for s in starts if s in flow), key=len, default=[])
        order = {i: k for k, i in enumerate(steps)}
        held = sorted(carriers & flow, key=lambda i: (order.get(i, len(order)), ids[i]["name"]))
        first = held[0] if held else None
        name = spec.get("name") or f"How {col} flows"
        n_ = lambda xs: ", ".join(ids[x].get("fq") or ids[x]["name"] for x in xs)  # noqa: E731
        desc = (f"The text starts in the files of {n_([s for s in starts if s in flow])}. "
                f"{ids[first].get('fq') or ids[first]['name']} is the first table that holds {col}. "
                f"{len(held)} tables hold it, up to {n_(sinks)}."
                + (f" {len(readers)} more {'reader takes' if len(readers) == 1 else 'readers take'} the text off the path." if readers else ""))
        out.append({"name": name, "why": spec.get("why"), "named_in_target": False, "kind": "content", "column": col,
                    "meta": f"Content path for the column {col}, set in SCOPE.yml. From the model and the database metadata: no table content is read.",
                    "description": desc, "steps": steps, "ends": sinks, "carriers": held, "readers": readers,
                    "nodes": sorted(flow | set(readers)), "label": f"{name} ({len(steps)} steps)"})
    return out
