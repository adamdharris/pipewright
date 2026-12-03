#!/usr/bin/env python3
"""The deterministic steps of a debate: the agents of the debate skill argue, these steps check and record.

usage: debate.py brief  <system> [--workspace <dir>] [scope] --session S-NNN
       debate.py cite   <system> [--workspace <dir>] --case <case.json>
       debate.py judge  <system> [--workspace <dir>] --item T-TRN-2 --session S-NNN --cases <a.json>,<b.json> --judgements <j1.json>,<j2.json>
       debate.py record <system> [--workspace <dir>] --session S-NNN [--shadow]
       debate.py ratify <system> [--workspace <dir>] --session S-NNN --pr <number> --approver "<name>"
       debate.py shadow <system> [--workspace <dir>]
       debate.py command <system> [--workspace <dir>] --session S-NNN --text "/pipewright reject T-TRN-2 <reason>" --by <login> [--base <git ref>]

Scope is the scope of frontier.py: (none), --item T-TRN-2,T-TRN-3, --phase 3, --all, or --confirm.

brief   --confirm takes the items that a person answered as "proposed", for a shadow run (see record --shadow).
        Writes debates/<session>/briefs/<item>.json for each frontier item: the question, the sources, the policy
        rules, the decision records and conformance results of the item, and the autonomy action (close, propose,
        escalate). At most max_items items to propose (policy/autonomy.yml).
cite    checks each citation of a case: the rule, record or claim exists, the anchor exists, and the quoted words are in
        the source. A point with no valid citation is removed. Writes <case>.checked.json.
judge   merges two judgements of the same two cases (the order of the cases swapped between them). A verdict counts
        when both give the same winner with enough confidence. Otherwise the tie rule decides: the stronger source,
        then the cheaper reversal, then fewer changes. No verdict, or an escalated item, goes to a person.
        Writes debates/<session>/<item>.json.
record  for each judged item of the session: writes a decision record for a proposal, adds the answer to the review
        log as proposed, fact or discuss, locks the policy, and writes the entries file for grill_session.py round.
        --shadow records nothing: it only writes the comparison with the human answers (see shadow).
ratify  after the merge of the pull request: each proposal of the session becomes decided, with the approver and the
        pull request in the review log, the decision record and TARGET.yml.
shadow  compares the debate answers with the answers of people in the review log, and the rate of answers that
        reviewers changed, by area. Writes SHADOW.md.
command applies one /pipewright command of a pull request comment: accept, reject (park as discuss), redo (debate again
        with a constraint), decide (the reviewer decides) or escalate (to a role). reject, redo and escalate put the
        item of TARGET.yml back to its text at --base, and remove the proposed decision record.

An agent never sets "decided". Only ratify does, after a person approves the pull request.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import decision_reviews as DR  # noqa: E402
import sync_policy as SP  # noqa: E402
from pipewright import autonomy as A  # noqa: E402
from pipewright import policy as P  # noqa: E402
from pipewright.core import opt, workspace_from_args, write_json  # noqa: E402
from pipewright.run import Run, TARGET  # noqa: E402
from frontier import frontier  # noqa: E402

COST = {"low": 1, "medium": 2, "high": 3}
AGENT = "agent:debate"
FLAGS = {"--all", "--shadow", "--confirm"}
VALUED = {"--item", "--phase", "--session", "--case", "--cases", "--judgements", "--pr", "--approver", "--workspace", "--text", "--by", "--base"}


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def session_dir(ws, session: str) -> Path:
    if not re.fullmatch(r"S-\d{3}", session or ""):
        raise SystemExit("--session S-NNN is required: start a grill session first (grill_session.py start)")
    return ws.dir / "debates" / session


class Ctx:
    """The artefacts of the run that a debate reads."""

    def __init__(self, ws):
        self.ws = ws
        self.run = Run(ws)
        self.scope = self.run.require_scope()
        self.target = self.run.target
        self.titems = {i["id"]: i for i in self.target.get("items") or []}
        self.docs = {k: (v or {}).get("doc", "") for k, v in (self.target.get("sources") or {}).items()}
        self.policy = P.load(scope=self.scope, root=ws.root)
        self.autonomy = P.merged_autonomy(self.policy, self.scope)
        self.claims = set(self.run.claims)
        self.records = {m.group(1): f for f in sorted((ws.dir / "decisions").glob("D-*.md"))
                        if (m := re.match(r"(D-\d{3})", f.name))}
        self._cache: dict[Path, dict] = {}

    def decided(self) -> set[str]:
        """The decision records whose items are decided in TARGET.yml."""
        names = {Path(str(i.get("record") or "")).name for i in self.titems.values() if i.get("status") == "decided"}
        return {d for d, f in self.records.items() if f.name in names}

    def records_of(self, item: str) -> list[dict]:
        out = []
        for d, f in self.records.items():
            text = self.run.read_text(f)
            row = re.search(r"^\|\s*Plan items\s*\|(.*)\|", text, re.M)
            if row and re.search(rf"\b{re.escape(item)}\b", row.group(1)):
                title = text.splitlines()[0].lstrip("# ").strip()
                out.append({"id": d, "file": f"decisions/{f.name}", "title": title})
        return out

    def sections(self, f: Path) -> dict:
        if f not in self._cache:
            self._cache[f] = P.sections(f.read_text(encoding="utf-8"))
        return self._cache[f]


# ------------------------------------------------------------------ brief


def brief(c: Ctx, entries: list[dict], session: str) -> list[dict]:
    out, proposals = [], 0
    limit = int(c.autonomy.get("max_items", 8))
    conf = c.run.read("conformance.json").get("results", [])
    for e in entries:
        t = c.titems.get(e["item"], {})
        act = A.classify(e, t, c.autonomy, c.scope)
        if act["action"] == A.PROPOSE:
            proposals += 1
            if proposals > limit:
                act = {**act, "action": "deferred", "reasons": [f"more than {limit} items to propose in one run"]}
        rules = c.policy.rules_for([t.get("area")], c.docs, e.get("sources"))
        rids = {r["id"] for r in rules}
        cons = [x for x in c.run.read(session_dir(c.ws, session) / "constraints.json") if x.get("item") == e["item"]]
        out.append({
            "item": e["item"], "session": session, "kind": e["kind"], "phase": e["phase"], "area": t.get("area"),
            "question": e["text"], "target": e["target"], "status": e["status"], "conflict": e.get("conflict"),
            "constraints": cons,
            "sources": {ref: c.docs.get(ref.split("#")[0], "") for ref in e.get("sources") or []},
            "rules": [{k: r.get(k) for k in ("id", "status", "text", "anchor", "url", "defers_to", "matched")}
                      | {"rank": c.policy.rank_of_rule(r["id"])} for r in rules],
            "decisions": c.records_of(e["item"]),
            "conformance": [{k: x.get(k) for k in ("check", "status", "detail", "rules")} for x in conf
                            if set(x.get("rules") or []) & rids],
            "scope": e.get("scope"), "addresses": e.get("addresses"),
            "action": act["action"], "reasons": act["reasons"], "decider": act["decider"],
            "case_format": {"item": e["item"], "side": "A or B", "option": "the answer in one sentence",
                            "points": [{"text": "one argument", "cites": [{"ref": "V-DBT-1 | D-001 | TP#proposed-conventions | F-...", "quote": "optional exact words"}]}],
                            "reversal_cost": "low | medium | high", "changes": "the number of files, objects or decisions that change",
                            "concede": "true only if this side agrees with the other option"},
        })
    return out


# ------------------------------------------------------------------ cite


def check_cite(c: Ctx, cite: dict) -> dict:
    ref = str(cite.get("ref") or "").strip()
    quote = P.norm(str(cite.get("quote") or ""))
    x, _, anchor = ref.partition("#")

    def in_text(text: str) -> bool:
        return not quote or quote in P.norm(text)

    if x in c.policy.rules:
        r = c.policy.rules[x]
        if quote and not in_text(r.get("text") or ""):
            f = P.resolve_doc(r["doc"], c.scope, c.ws.root) if r.get("anchor") else None
            if not f or not in_text(c.sections(f).get(r["anchor"], "")):
                where = f"{r['source']}#{r['anchor']}" if r.get("anchor") else r.get("url", "the source")
                return {"valid": False, "why": f"the quote is not in the text of {x} or in {where}"}
        return {"valid": True, "kind": "rule"}
    if P.DECISION_ID.match(x):
        f = c.records.get(x)
        if not f:
            return {"valid": False, "why": f"no decision record {x}"}
        return {"valid": in_text(c.run.read_text(f)), "kind": "decision", **({} if in_text(c.run.read_text(f)) else {"why": f"the quote is not in {x}"})}
    if x in c.claims:
        return {"valid": True, "kind": "claim"}
    if x in c.docs:
        f = P.resolve_doc(c.docs[x], c.scope, c.ws.root)
        if not f:
            return {"valid": True, "kind": "unverified", "why": f"{x} names no file that the script can read"}
        if anchor and f.suffix.lower() == ".md":
            sec = c.sections(f).get(anchor)
            if sec is None:
                return {"valid": False, "why": f"no section #{anchor} in {f.name}"}
            return {"valid": in_text(sec), "kind": "document", **({} if in_text(sec) else {"why": f"the quote is not in {x}#{anchor}"})}
        return {"valid": in_text(f.read_text(encoding="utf-8", errors="replace")), "kind": "document"}
    return {"valid": False, "why": f"unknown reference {ref!r}"}


def cite(c: Ctx, case: dict) -> dict:
    kept, removed = [], []
    for p in case.get("points") or []:
        cites = [{**x, **check_cite(c, x)} for x in p.get("cites") or []]
        (kept if any(x["valid"] for x in cites) else removed).append({**p, "cites": cites})
    deferred = {rid for p in kept for x in p["cites"] if x.get("valid") for rid in deferred_rules(c, x["ref"])}
    decided = c.decided()
    for p in kept:
        p["rank"] = min(c.policy.rank_of(x["ref"], decided, deferred) if x.get("kind") != "unverified"
                        else (c.policy.autonomy.get("rank") or {}).get("inference", 7) for x in p["cites"] if x["valid"])
    ranks = sorted(p["rank"] for p in kept)
    return {**case, "points": kept, "removed": removed, "checked_at": now(),
            "strength": {"best_rank": ranks[0] if ranks else None, "at_best": ranks.count(ranks[0]) if ranks else 0, "points": len(kept)}}


def deferred_rules(c: Ctx, ref: str) -> set[str]:
    """The rules of the source that a cited rule defers to."""
    r = c.policy.rules.get(ref.split("#")[0])
    to = (r or {}).get("defers_to")
    return {rid for rid, x in c.policy.rules.items() if x["source"] == to} if to else set()


# ------------------------------------------------------------------ judge


def tie_rule(cases: list[dict], judgements: list[dict], order: list[str]) -> tuple[str | None, str]:
    a, b = cases
    for step in order:
        if step == "stronger_source":
            sa, sb = a.get("strength") or {}, b.get("strength") or {}
            ka = (sa.get("best_rank") or 99, -(sa.get("at_best") or 0))
            kb = (sb.get("best_rank") or 99, -(sb.get("at_best") or 0))
            if ka != kb:
                return (a if ka < kb else b)["option"], "stronger source"
        elif step == "cheaper_to_reverse":
            ca, cb = cost(a, judgements, "reversal_cost"), cost(b, judgements, "reversal_cost")
            if ca is not None and cb is not None and ca != cb:
                return (a if ca < cb else b)["option"], "cheaper to reverse"
        elif step == "fewer_changes":
            ca, cb = cost(a, judgements, "changes"), cost(b, judgements, "changes")
            if ca is not None and cb is not None and ca != cb:
                return (a if ca < cb else b)["option"], "fewer changes"
    return None, "no step of the tie rule separates the options"


def cost(case: dict, judgements: list[dict], key: str) -> float | None:
    """The mean value that the judges give an option, else the value that the case gives itself."""
    vals = [j.get(key, {}).get(case["option"]) for j in judgements if isinstance(j.get(key), dict)]
    vals = [COST.get(v, v) if isinstance(v, str) else v for v in vals if v is not None]
    vals = [float(v) for v in vals if isinstance(v, (int, float))]
    if vals:
        return sum(vals) / len(vals)
    v = case.get(key)
    v = COST.get(v, v) if isinstance(v, str) else v
    return float(v) if isinstance(v, (int, float)) else None


def judge(c: Ctx, b: dict, cases: list[dict], judgements: list[dict]) -> dict:
    options = [x["option"] for x in cases]
    minc = float(c.autonomy.get("min_confidence", 0.7))
    if any(x.get("concede") for x in cases) or options[0] == options[1]:
        keep = next((x for x in cases if not x.get("concede")), cases[0])
        winner, rule, conf = keep["option"], "the advocates agree", 1.0
    else:
        wins = [j.get("winner") for j in judgements]
        conf = min(float(j.get("confidence") or 0) for j in judgements) if judgements else 0.0
        if len(judgements) >= 2 and wins[0] in options and len(set(wins)) == 1 and conf >= minc:
            winner, rule = wins[0], "both judges agree"
        else:
            winner, rule = tie_rule(cases, judgements, c.autonomy.get("tie_rule") or [])
            rule = f"tie rule: {rule}"
    action, reasons = b["action"], list(b["reasons"])
    if action == A.PROPOSE and winner is None:
        action, reasons = A.ESCALATE, reasons + ["the debate gave no verdict"]
    if action == A.PROPOSE and all((x.get("strength") or {}).get("points", 0) == 0 for x in cases):
        action, reasons = A.ESCALATE, reasons + ["no point of either case has a valid citation"]
    loser = next((x for x in cases if x["option"] != winner), None)
    win_case = next((x for x in cases if x["option"] == winner), cases[0])
    cited = sorted({x["ref"] for case in cases for p in case["points"] for x in p["cites"] if x.get("valid")})
    return {"item": b["item"], "session": b["session"], "at": now(), "kind": b["kind"], "area": b.get("area"),
            "question": b["question"], "target": b["target"], "action": action, "reasons": reasons, "decider": b["decider"],
            "verdict": {"winner": winner, "rule": rule, "confidence": round(conf, 2),
                        "dissent": {"option": loser["option"], "points": [p["text"] for p in loser["points"][:2]]} if loser and winner else None},
            "recommendation": winner or win_case["option"],
            "cited_rules": [r for r in cited if r.split("#")[0] in c.policy.rules],
            "cites": cited, "cases": cases, "judgements": judgements}


# ------------------------------------------------------------------ record


def slugify(text: str, n: int = 6) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return "-".join(words[:n]) or "decision"


def next_record_id(c: Ctx) -> int:
    return max((int(d[2:]) for d in c.records), default=0) + 1


def write_record(c: Ctx, d: dict, number: int) -> str:
    rid = f"D-{number:03d}"
    name = f"{rid}-{slugify(d['recommendation'])}.md"
    v = d["verdict"]
    lines = [f"# {rid}: {d['recommendation']}", "", "For: the people who build and review the change.", "",
             "| Item | Value |", "|---|---|",
             f"| Date | {dt.date.today():%d %b %Y} |",
             f"| Decided by | Agent debate {d['session']} ({v['rule']}, confidence {v['confidence']}). Status: proposed to {d['decider']['role']} |",
             f"| Plan items | {d['item']} |",
             f"| Sources | {', '.join(d['cites']) or 'none'} |", "",
             "## Context", "", d["question"], "",
             "## Decision", "", d["recommendation"], "",
             "## Consequences", "",
             f"The approval of the pull request by {d['decider']['role']} makes this decision. Until then the status is proposed.", ""]
    if v.get("dissent"):
        lines += ["## Dissent", "", f"The other option: {v['dissent']['option']}", ""] + [f"- {p}" for p in v["dissent"]["points"]] + [""]
    c.run.write_text(f"decisions/{name}", "\n".join(lines))
    return f"decisions/{name}"


def record(c: Ctx, session: str, shadow: bool = False) -> list[dict]:
    sd = session_dir(c.ws, session)
    entries, number = [], next_record_id(c)
    for f, d in c.run.judged_debates(session).items():
        if d.get("recorded") and not shadow:
            continue
        by = f"{AGENT} {session}"
        q, rec = d["question"], d["recommendation"]
        if d["action"] == A.CLOSE:
            verdict, extra = "fact", {"answer": rec}
        elif d["action"] == A.PROPOSE:
            verdict, extra = "proposed", {"answer": rec, "record": None}
        else:
            verdict = "discuss"
            extra = {"note": f"Escalated to {d['decider']['role']}: {'; '.join(d['reasons'])}. Recommendation of the debate: {rec}"}
        entry = {"item": d["item"], "question": q, "recommended": rec, "verdict": verdict, **extra}
        if not shadow:
            if verdict == "proposed":
                entry["record"] = write_record(c, d, number)
                number += 1
            DR.add(c.run, d["item"], verdict, question=q, recommended=rec, answer=entry.get("answer"), by=by,
                   decides=d["decider"]["role"], record=entry.get("record"), note=entry.get("note"))
            c.run.write(f, {**d, "recorded": now(), "record": entry.get("record")})
        entries.append(entry)
    if not shadow and entries:
        pol_now = SP.current(c.policy, c.scope, c.ws.root)
        c.run.write(SP.LOCK, {"locked_at": now(), "rules": {k: v for k, v in pol_now.items() if "hash" in v}})
        c.run.write(sd / "round.json", entries)
    return entries


# ------------------------------------------------------------------ ratify


def set_target_decided(text: str, item: str, record_file: str) -> str:
    """Set status: decided and record: in the block of one item of TARGET.yml. Other lines stay as they are."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, x in enumerate(lines) if re.match(rf"^\s*- id:\s*{re.escape(item)}\s*$", x)), None)
    if start is None:
        raise SystemExit(f"{item} is not in the target file")
    indent = len(lines[start]) - len(lines[start].lstrip()) + 2
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^\s*- id:", lines[i]) or re.match(r"^\S", lines[i])), len(lines))
    block = lines[start:end]
    pad = " " * indent
    st = next((i for i, x in enumerate(block) if re.match(rf"^{pad}status:", x)), None)
    rc = next((i for i, x in enumerate(block) if re.match(rf"^{pad}record:", x)), None)
    rec_line = f'{pad}record: "{record_file}"\n'
    if rc is not None:
        block[rc] = rec_line
    if st is not None:
        block[st] = f"{pad}status: decided\n"
        if rc is None:
            block.insert(st + 1, rec_line)
    else:
        block.insert(1, f"{pad}status: decided\n")
        block.insert(2, rec_line)
    return "".join(lines[:start] + block + lines[end:])


def ratify(c: Ctx, session: str, pr: str, approver: str) -> list[str]:
    session_dir(c.ws, session)
    text = c.run.read_text(TARGET)
    done = []
    for f, d in c.run.judged_debates(session).items():
        if d.get("action") != A.PROPOSE or not d.get("record") or d.get("ratified"):
            continue
        rf = c.ws.dir / d["record"]
        if rf.exists():
            body = c.run.read_text(rf)
            body = re.sub(r"Status: proposed to [^|]*\|", f"Status: decided. Approved by {approver} in pull request #{pr} |", body, count=1)
            c.run.write_text(rf, body)
        DR.add(c.run, d["item"], "decided", question=d["question"], recommended=d["recommendation"], answer=d["recommendation"],
               by=approver, decides=d["decider"]["role"], record=d["record"], note=f"Approved in pull request #{pr}. Debate {session}.")
        text = set_target_decided(text, d["item"], d["record"])
        c.run.write(f, {**d, "ratified": {"pr": pr, "approver": approver, "at": now()}})
        done.append(d["item"])
    if done:
        c.run.write_text(TARGET, text)
    return done


# ------------------------------------------------------------------ pull request commands

COMMAND = re.compile(r"^/pipewright\s+(accept|reject|redo|decide|escalate)\s+(T-[A-Z]{2,4}-\d+)\s*(.*)$", re.I | re.S)


def restore_item(c: Ctx, item: str, base: str | None) -> bool:
    """Put the block of one item of TARGET.yml back to its text at the base commit. Other items stay as they are."""
    import subprocess
    tf = c.run.target_file
    if not base:
        return False
    top = subprocess.run(["git", "-C", str(tf.parent), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if top.returncode:
        return False
    rel = tf.resolve().relative_to(Path(top.stdout.strip()).resolve()).as_posix()
    old = subprocess.run(["git", "-C", top.stdout.strip(), "show", f"{base}:{rel}"], capture_output=True, text=True, encoding="utf-8")
    if old.returncode:
        return False

    def block(text: str) -> tuple[int, int, list[str]] | None:
        lines = text.splitlines(keepends=True)
        s = next((i for i, x in enumerate(lines) if re.match(rf"^\s*- id:\s*{re.escape(item)}\s*$", x)), None)
        if s is None:
            return None
        e = next((i for i in range(s + 1, len(lines)) if re.match(r"^\s*- id:", lines[i]) or re.match(r"^\S", lines[i])), len(lines))
        return s, e, lines

    a, b = block(old.stdout), block(c.run.read_text(TARGET))
    if not a or not b:
        return False
    s, e, lines = b
    c.run.write_text(TARGET, "".join(lines[:s] + a[2][a[0]:a[1]] + lines[e:]))
    return True


def command(c: Ctx, session: str, text: str, by: str, base: str | None = None) -> str:
    """Apply one /pipewright command from a pull request comment. Returns what it did, for the reply comment."""
    m = COMMAND.match(text.strip())
    if not m:
        return "Not a command. Use: /pipewright accept|reject|redo|decide|escalate T-XXX-N [text]"
    verb, item, arg = m.group(1).lower(), m.group(2).upper(), m.group(3).strip()
    sd = session_dir(c.ws, session)
    f = sd / f"{item}.json"
    d = c.run.read(f)
    if not d:
        return f"{item} is not in debate {session}."
    if verb == "accept":
        return f"{item}: noted. The approval of the pull request decides it."
    if verb in ("reject", "redo", "escalate", "decide") and not arg:
        return f"{item}: '{verb}' needs a reason, a constraint, a role or an answer after the item."
    if d.get("record") and verb != "accept":
        rf = c.ws.dir / d["record"]
        if rf.exists():
            c.run.remove(rf)
    if verb == "reject":
        DR.add(c.run, item, "discuss", question=d["question"], recommended=d["recommendation"], by=by,
               decides=d["decider"]["role"], note=f"Rejected in the pull request of debate {session}: {arg}")
        restore_item(c, item, base)
        c.run.write(f, {**d, "action": "rejected", "record": None, "rejected": {"by": by, "reason": arg, "at": now()}})
        return f"{item}: rejected. It is parked as discuss: {arg}"
    if verb == "redo":
        cf = sd / "constraints.json"
        cons = c.run.read(cf)
        cons.append({"item": item, "by": by, "text": arg, "at": now()})
        c.run.write(cf, cons)
        DR.add(c.run, item, "skip", question=d["question"], recommended=d["recommendation"], by=by,
               note=f"Debate again, with the constraint: {arg}")
        restore_item(c, item, base)
        c.run.remove(f)
        return f"{item}: the next debate run asks it again, with the constraint: {arg}"
    if verb == "escalate":
        DR.add(c.run, item, "discuss", question=d["question"], recommended=d["recommendation"], by=by, decides=arg,
               note=f"Escalated in the pull request to {arg}. Recommendation of the debate: {d['recommendation']}")
        restore_item(c, item, base)
        c.run.write(f, {**d, "action": A.ESCALATE, "record": None, "decider": {"role": arg, "github": re.findall(r"@[\w/-]+", arg)},
                       "reasons": d["reasons"] + [f"escalated by {by}"]})
        return f"{item}: escalated to {arg}."
    person = {**d, "recommendation": arg, "session": session,
              "verdict": {**(d.get("verdict") or {}), "rule": f"decided by {by}", "confidence": 1.0}}
    rec = write_record(c, person, next_record_id(c))
    rf = c.ws.dir / rec
    c.run.write_text(rf, re.sub(r"\| Decided by \|[^\n]*", f"| Decided by | {by}, in the pull request of debate {session}. Status: decided |",
                         c.run.read_text(rf), count=1))
    DR.add(c.run, item, "decided", question=d["question"], recommended=d["recommendation"], answer=arg, by=by,
           decides=d["decider"]["role"], record=rec)
    c.run.write_text(TARGET, set_target_decided(c.run.read_text(TARGET), item, rec))
    c.run.write(f, {**person, "action": "decided", "record": rec, "ratified": {"by": by, "at": now()}})
    return f"{item}: decided by {by}: {arg}. Record {rec}. Change the target text of the item in TARGET.yml if the answer changes it."


# ------------------------------------------------------------------ shadow


def same(a: str, b: str) -> bool:
    """A rough test that two answers say the same: half or more of their words are common. A person checks the rest."""
    wa, wb = set(re.findall(r"[a-z0-9_]{3,}", (a or "").lower())), set(re.findall(r"[a-z0-9_]{3,}", (b or "").lower()))
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= 0.5


def shadow(c: Ctx) -> dict:
    reviews = c.run.read("DECISION_REVIEWS.json").get("reviews", {})
    debates = {}
    for d in c.run.judged_debates().values():
        debates[d["item"]] = d
    rows = []
    for item, d in sorted(debates.items()):
        r = reviews.get(item) or {}
        human = [e for e in (r.get("history") or []) + [r] if e and not str(e.get("by") or "").startswith(AGENT)
                 and e.get("verdict") in ("decided", "proposed", "fact")]
        h = human[-1] if human else None
        rows.append({"item": item, "area": d.get("area"), "action": d["action"], "agent": d["recommendation"],
                     "human": (h or {}).get("answer"), "by": (h or {}).get("by"),
                     "result": "no human answer" if not h else ("same" if same(d["recommendation"], h.get("answer")) else "differs: check")})
    by_area: dict[str, dict] = {}
    for x in rows:
        if x["human"] is None or x["action"] != A.PROPOSE:
            continue
        a = by_area.setdefault(x["area"] or "-", {"compared": 0, "changed": 0})
        a["compared"] += 1
        a["changed"] += x["result"] != "same"
    for a in by_area.values():
        a["rate"] = round(a["changed"] / a["compared"], 2) if a["compared"] else 0.0
        a["advice"] = ("escalate this area: add it to autonomy.escalate.areas in SCOPE.yml"
                       if a["compared"] >= 10 and a["rate"] > 0.2 else "keep")
    return {"at": now(), "rows": rows, "by_area": by_area}


def write_shadow(c: Ctx, s: dict) -> Path:
    L = [f"# Shadow comparison: {c.ws.system}", "", "For: the people who decide how much the debate may close.", "",
         f"Made {s['at']}. \"same\" is a word overlap test. A person checks each \"differs\" row.", "",
         "| Item | Area | Action | Debate answer | Human answer | Result |", "|---|---|---|---|---|---|"]
    L += [f"| {x['item']} | {x['area'] or ''} | {x['action']} | {x['agent']} | {x['human'] or ''} | {x['result']} |" for x in s["rows"]]
    L += ["", "## Changed answers by area", "", "| Area | Compared | Changed | Rate | Advice |", "|---|---|---|---|---|"]
    L += [f"| {k} | {v['compared']} | {v['changed']} | {v['rate']} | {v['advice']} |" for k, v in sorted(s["by_area"].items())]
    f = c.ws.path("SHADOW.md")
    c.run.write_text(f, "\n".join(L) + "\n")
    c.run.write("shadow.json", s)
    return f


# ------------------------------------------------------------------ main


def load_json_arg(argv: list[str], name: str) -> list[dict]:
    v = opt(argv, name)
    if not v:
        raise SystemExit(f"{name} is required")
    return [json.loads(Path(p).read_text(encoding="utf-8")) for p in v.split(",")]


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("brief", "cite", "judge", "record", "ratify", "shadow", "command"):
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    pos = [a for i, a in enumerate(rest) if a not in FLAGS and a not in VALUED and not (i and rest[i - 1] in VALUED)]
    ws = workspace_from_args(pos[:1] + (["--workspace", opt(rest, "--workspace")] if opt(rest, "--workspace") else []))
    c = Ctx(ws)
    session = opt(rest, "--session")
    if cmd == "brief":
        rn = c.run
        if not rn.plan:
            raise SystemExit("plan.json not found: run PLAN first")
        items = opt(rest, "--item").upper().split(",") if opt(rest, "--item") else None
        phase = int(opt(rest, "--phase")) if opt(rest, "--phase") else None
        reviews = rn.read("DECISION_REVIEWS.json")
        fr = frontier(rn.plan, rn.target, reviews, phase=phase, everything="--all" in rest, items=items,
                      confirm_only="--confirm" in rest)
        sd = session_dir(ws, session)
        briefs = brief(c, fr["entries"], session)
        for b in briefs:
            rn.write(sd / "briefs" / f"{b['item']}.json", b)
            print(f"{b['action']:>9}  {b['item']} ({b['kind']}, {b['area']}): {len(b['rules'])} rules, {len(b['decisions'])} records. {'; '.join(b['reasons'])}")
        print(f"\n{len(briefs)} briefs in {sd / 'briefs'}. Frontier: {fr['scope']}.")
        return 0
    if cmd == "cite":
        f = Path(opt(rest, "--case") or "")
        if not f.is_file():
            raise SystemExit("--case <file> is required")
        out = cite(c, json.loads(f.read_text(encoding="utf-8")))
        dest = f.with_suffix(".checked.json")
        write_json(dest, out)
        s = out["strength"]
        print(f"{out.get('item')} side {out.get('side')}: kept {s['points']} points, removed {len(out['removed'])}; best rank {s['best_rank']}. Wrote {dest}")
        for p in out["removed"]:
            print(f"  removed: {p['text'][:90]} ({'; '.join(x.get('why', '') for x in p['cites'])})")
        return 0
    if cmd == "judge":
        item = (opt(rest, "--item") or "").upper()
        sd = session_dir(ws, session)
        b = c.run.read(sd / "briefs" / f"{item}.json")
        if not b:
            raise SystemExit(f"no brief for {item} in {sd}: run debate.py brief first")
        cases = load_json_arg(rest, "--cases")
        if len(cases) != 2 or any("strength" not in x for x in cases):
            raise SystemExit("--cases needs two cases that debate.py cite checked (<case>.checked.json)")
        judgements = load_json_arg(rest, "--judgements") if opt(rest, "--judgements") else []
        d = judge(c, b, cases, judgements)
        c.run.write(sd / f"{item}.json", d)
        v = d["verdict"]
        print(f"{item}: {d['action']}. Winner: {v['winner'] or 'none'} ({v['rule']}, confidence {v['confidence']}). Decides: {d['decider']['role']}.")
        return 0
    if cmd == "record":
        entries = record(c, session, shadow="--shadow" in rest)
        if "--shadow" in rest:
            f = write_shadow(c, shadow(c))
            print(f"Shadow mode: nothing recorded. Wrote {f}.")
            return 0
        for e in entries:
            print(f"{e['verdict']:>9}  {e['item']}: {e.get('record') or e.get('note') or e.get('answer')}")
        if entries:
            print(f"\nNext: grill_session.py round {ws.system} --session {session} --entries \"{session_dir(ws, session) / 'round.json'}\"")
        return 0
    if cmd == "ratify":
        pr, approver = opt(rest, "--pr"), opt(rest, "--approver")
        if not pr or not approver:
            raise SystemExit("--pr <number> and --approver \"<name>\" are required")
        done = ratify(c, session, pr, approver)
        print(f"Decided: {', '.join(done) or 'nothing'} (pull request #{pr}, approved by {approver}).")
        return 0
    if cmd == "command":
        text, by = opt(rest, "--text"), opt(rest, "--by")
        if not text or not by:
            raise SystemExit("--text \"/pipewright ...\" and --by <login> are required")
        print(command(c, session, text, by, opt(rest, "--base")))
        return 0
    f = write_shadow(c, shadow(c))
    print(f"Wrote {f}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
