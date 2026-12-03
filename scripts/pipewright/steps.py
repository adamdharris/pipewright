"""The summary and the steps of an operation, for the node panel of the pipeline map.

Each step is one relation or one evidence record of the model, in the order that the data
moves: what runs the operation, the code that implements it, what the code reads, what it
writes, and what reads the result next. A step names its source line and its confidence.
Nothing here is inferred beyond the model: a step that the evidence does not hold is not shown.
"""
from __future__ import annotations

from .graph import CONF_RANK
from .links import SCHEDULE_TYPES

MAX_NAMES = 4


DETAIL_ORDER = {"py_env_read": 0, "tf_lambda_env": 1, "tf_local": 2, "s3_write": 3}


def label(e: dict) -> str:
    """A reader's name for an entity: the function or schedule name, not the Terraform address."""
    a = e.get("attrs") or {}
    if a.get("resource_type") == "aws_lambda_function":
        return f"the Lambda function {a.get('function_name') or e['name'].split('.', 1)[-1]}"
    if a.get("resource_type") in SCHEDULE_TYPES:
        return f"the schedule {e['name'].split('.', 1)[-1]}"
    return e["name"]


def names(ids: list[str], E: dict) -> str:
    plain = [label(E[i]) if i in E else i for i in ids]
    # the full name where two objects have the same short name, for example a stage in each database
    full = [E[i]["attrs"].get("fq") or p if i in E and plain.count(p) > 1 else p for i, p in zip(ids, plain)]
    shown = full[:MAX_NAMES]
    more = len(ids) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def cap(s: str) -> str:
    return s[:1].upper() + s[1:]


class Stories:
    """The stories of the operations. The Linker gives the entities, the evidence and the relation indexes."""

    def __init__(self, linker):
        self.E, self.ev, self.linker = linker.E, linker.ev, linker

    def into(self, typ: str, nid: str) -> list[dict]:
        return self.linker.to.get((typ, nid), [])

    def out_of(self, typ: str, nid: str) -> list[dict]:
        return self.linker.of.get((typ, nid), [])

    def ref(self, evidence_id: str, label: str | None = None) -> dict:
        """A step reference: the repository file and line of one evidence record, with its GitHub link."""
        e = self.ev.get(evidence_id) or {}
        parts = (e.get("location") or "").split(":")
        if e.get("source") != "repo" or len(parts) < 3:
            return {"ref": e.get("location") or evidence_id}
        repo, path = parts[0], ":".join(parts[1:-1])
        c = self.linker.code(repo, path, [evidence_id], label=label)
        return {"ref": f"{repo.split('@', 1)[0]}: {path}:{parts[-1]}", "url": c and c["url"]}

    def step(self, text: str, confidence: str = "observed", evidence: str | None = None) -> dict:
        s = {"text": text, "confidence": confidence}
        if evidence:
            s.update(self.ref(evidence))
        return s

    def runners(self, nid: str, seen: set) -> list[dict]:
        """The runs chain into a node, the first runner first."""
        out = []
        for r in self.into("runs", nid):
            if r["from"] in seen or r["from"] not in self.E:
                continue
            seen.add(r["from"])
            src, dst = self.E[r["from"]], self.E[nid]
            a = src["attrs"]
            out += self.runners(src["id"], seen)
            expr = a.get("schedule_expression")
            if a.get("resource_type") in SCHEDULE_TYPES:
                when = f" on {expr}" if expr and "each." not in expr else " (one schedule for each entry of a Terraform for_each list)" if expr else ""
                text = f"{cap(label(src))} starts {label(dst)}{when}."
            elif a.get("resource_type") == "aws_lambda_function":
                text = f"{cap(label(src))} runs this code" + (f" (handler {a['handler']})." if a.get("handler") else ".")
            else:
                text = f"{cap(label(src))} runs {label(dst)}."
            out.append(self.step(text, r["confidence"], (r.get("evidence") or [None])[0]))
        return out

    def write_detail(self, r: dict) -> list[dict]:
        """The evidence of a write relation, as steps: the key, the bucket variable and the Terraform that sets it."""
        out = []
        evs = sorted(r.get("evidence") or [], key=lambda x: DETAIL_ORDER.get((self.ev.get(x) or {}).get("kind"), 9))
        for x in evs:
            e = self.ev.get(x) or {}
            a = e.get("attrs") or {}
            k = e.get("kind")
            if k == "s3_write":
                out.append(self.step(f"The code calls {a.get('call')}() with the key {a.get('key_template') or a.get('key_prefix')}.", "observed", x))
            elif k == "py_env_read":
                out.append(self.step(f"The code reads the bucket name from the environment variable {a.get('env')}.", "observed", x))
            elif k == "tf_lambda_env":
                out.append(self.step(f"Terraform sets {a.get('var')} = {a.get('value')} on the Lambda function {a.get('lambda')}.", "observed", x))
            elif k == "tf_local":
                vals = " or ".join(a.get("values") or [])
                out.append(self.step(f"Terraform gives {e.get('subject')} the value {vals}.", "observed", x))
        return out

    def of(self, node: dict) -> dict | None:
        nid = node["id"]
        if node["type"] != "operation" or nid not in self.E:
            return None
        E, steps = self.E, []
        steps += self.runners(nid, set())
        code = self.into("implements", nid)
        for r in code:
            steps.append(self.step(f"The code in {E[r['from']]['name']} implements it.", r["confidence"], (r.get("evidence") or [None])[0]))
        reads = [r for r in self.out_of("reads", nid) if r["to"] in E]
        if reads:
            steps.append(self.step(f"It reads {names([r['to'] for r in reads], E)}.", min_conf(reads), reads[0]["evidence"][0] if reads[0].get("evidence") else None))
        writes = [r for r in self.out_of("writes", nid) if r["to"] in E]
        for r in writes:
            detail = self.write_detail(r)
            steps += detail
            steps.append(self.step(f"It writes {E[r['to']]['name']}.", r["confidence"], None if detail else (r.get("evidence") or [None])[0]))
        outs = {r["to"] for r in writes}
        nxt = [r for o in outs for r in self.into("points_to", o) + [x for x in self.into("reads", o) if x["from"] != nid]]
        if nxt:
            who = sorted({r["from"] for r in nxt})
            what = "that location" if all(r["type"] == "points_to" for r in nxt) else "the result"
            steps.append(self.step(f"{cap(names(who, E))} {'reads' if len(who) == 1 else 'read'} {what}.", min_conf(nxt)))
        for i, s in enumerate(steps, 1):
            s["n"] = i
        return {"summary": self.summary(nid, code, reads, writes, nxt), "steps": steps}

    def summary(self, nid, code, reads, writes, nxt) -> str:
        E = self.E
        chain, cur = [], nid
        while True:                  # the first runner of each node, up to the start of the chain
            up = next((r["from"] for r in self.into("runs", cur) if r["from"] in E and r["from"] not in chain), None)
            if not up:
                break
            chain.insert(0, up)
            cur = up
        labels = [label(E[x]) for x in chain]
        if not chain:
            parts = ["Nothing in the evidence runs it."]
        elif len(chain) == 1:
            parts = [f"{cap(labels[0])} runs it."]
        else:
            parts = [f"{cap(labels[0])} starts " + ", which starts ".join(labels[1:]) + ", and that runs it."]
        what = f"The code in {names([r['from'] for r in code], E)}" if code else "It"
        if reads:
            parts.append(f"{what} reads {len(reads)} {'object' if len(reads) == 1 else 'objects'}" + (f" and writes {names([r['to'] for r in writes], E)}." if writes else "."))
        elif writes:
            parts.append(f"{what} writes {names([r['to'] for r in writes], E)}.")
        if nxt:
            who = {r["from"] for r in nxt}
            kinds = {E[x]["type"] for x in who}
            word = (kinds.pop().replace("_", " ") if len(kinds) == 1 else "object")
            parts.append(f"{len(who)} {word}{'' if len(who) == 1 else 's'} {'reads' if len(who) == 1 else 'read'} the result.")
        return " ".join(parts)


def min_conf(rels: list[dict]) -> str:
    return min((r["confidence"] for r in rels), key=lambda c: CONF_RANK.get(c, 0), default="observed")
