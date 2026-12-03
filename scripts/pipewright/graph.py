"""Read-only views of the current-state model that PLAN and MAP share."""
from __future__ import annotations

from collections import defaultdict

# the layers, from the source of the data to the people who use it. Each view writes the layers it uses into its
# "layers" field, and a reader takes the order from there: the lineage view uses landing to consume, and "other" for
# a node with no layer; the target view uses source to operate.
LAYERS = ("source", "landing", "ingestion", "raw", "transform", "serve", "consume", "operate", "other")
CURRENT_LAYERS = LAYERS[1:7] + ("other",)
TARGET_LAYERS = LAYERS[:8]

CONF_RANK = {"observed": 3, "resolved": 2, "inferred": 1}
RANK_CONF = {v: k for k, v in CONF_RANK.items()}
CODE_TYPES = {"code_file", "dbt_model"}
# data-flow direction of a relation: (upstream end, downstream end)
FLOW = {"writes": ("from", "to"), "reads": ("to", "from"), "points_to": ("to", "from"), "depends_on": ("to", "from")}


class Graph:
    def __init__(self, model: dict):
        self.E = {e["id"]: e for e in model["entities"]}
        self.R = {r["id"]: r for r in model["relations"]}
        self.contains = defaultdict(list)
        self.down = defaultdict(list)
        self.implementers = defaultdict(list)
        self.made_by_code = defaultdict(list)
        for r in model["relations"]:
            if r["type"] == "contains":
                self.contains[r["from"]].append(r["to"])
            elif r["type"] == "implements":
                self.implementers[r["to"]].append(r["from"])
                self.made_by_code[r["from"]].append(r["to"])
            elif r["type"] == "defines":
                self.made_by_code[r["from"]].append(r["to"])
            elif r["type"] in FLOW:
                up, dn = FLOW[r["type"]]
                self.down[r[up]].append((r[dn], CONF_RANK.get(r["confidence"], 1)))

    def scope(self, listed: list[str]) -> dict[str, str]:
        out = {x: "listed" for x in listed if x in self.E}
        stack = list(out)
        while stack:
            n = stack.pop()
            for c in self.contains.get(n, []):
                if c not in out:
                    out[c] = "contained"
                    stack.append(c)
            if self.E[n]["type"] in CODE_TYPES:
                for c in self.made_by_code.get(n, []):
                    if c not in out:
                        out[c] = "code"
        return out

    def downstream(self, start: set[str]) -> dict[str, str]:
        """Entities downstream of start. The confidence is the weakest relation on the strongest path.

        The walk starts in sorted order: the order of a set of strings changes in each process, and the
        order of the result must not.
        """
        best = {s: 3 for s in sorted(start)}
        stack = sorted(start)
        while stack:
            n = stack.pop()
            for m, rank in self.down.get(n, []):
                v = min(best[n], rank)
                if v > best.get(m, 0):
                    best[m] = v
                    stack.append(m)
        return {k: RANK_CONF[v] for k, v in best.items() if k not in start}
