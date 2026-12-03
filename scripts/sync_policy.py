#!/usr/bin/env python3
"""Find the policy rules whose source section changed after the last debate, and the target items that they affect.

usage: sync_policy.py <system> [--workspace <dir>] check     list changed, missing and new rules; exit 1 if any changed or is missing
       sync_policy.py <system> [--workspace <dir>] lock      record the hash of the section of each rule (the debate does this)
       sync_policy.py <system> [--workspace <dir>] list [--item T-TRN-2]   list the rules, or the rules of one item

The lock is policy.lock.json in the run folder. A rule is:
  changed   the text of its section is not the same as at the lock
  missing   its document or its anchor is not found: the paper moved, or the policy file is wrong
  new       the lock has no hash for it
  url       a vendor rule: the script does not read the web, so it cannot check it
An item is affected when it cites the document and anchor of a changed rule, or when a debate of the item cited the rule.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipewright import policy as P  # noqa: E402
from pipewright.core import opt, workspace_from_args  # noqa: E402
from pipewright.run import Run  # noqa: E402

LOCK = "policy.lock.json"


def target_of(ws) -> dict:
    rn = Run(ws)
    rn.require_scope()
    return rn.target


def current(pol: P.Policy, scope: dict, root: Path) -> dict:
    """Rule id -> {hash, doc, anchor} now, or {state: missing | url}."""
    out, cache = {}, {}
    for rid, r in sorted(pol.rules.items()):
        if r.get("url") and not r.get("anchor"):
            out[rid] = {"state": "url", "url": r["url"]}
            continue
        f = P.resolve_doc(r["doc"], scope, root)
        if not f:
            out[rid] = {"state": "missing", "why": f"document not found: {r['doc']}"}
            continue
        if f not in cache:
            cache[f] = P.sections(f.read_text(encoding="utf-8"))
        sec = cache[f].get(r["anchor"])
        if sec is None:
            out[rid] = {"state": "missing", "why": f"anchor #{r['anchor']} not found in {f.name}"}
            continue
        out[rid] = {"hash": P.text_hash(sec), "doc": r["doc"], "anchor": r["anchor"]}
    return out


def compare(now: dict, lock: dict) -> dict:
    """{changed, missing, new, url}: lists of rule IDs."""
    old = (lock or {}).get("rules") or {}
    out = {"changed": [], "missing": [], "new": [], "url": []}
    for rid, x in now.items():
        if x.get("state") in ("missing", "url"):
            out[x["state"]].append(rid)
        elif rid not in old:
            out["new"].append(rid)
        elif old[rid].get("hash") != x["hash"]:
            out["changed"].append(rid)
    return out


def affected(pol: P.Policy, target: dict, rule_ids: list[str], debates: dict[str, dict]) -> dict[str, list[str]]:
    """Item -> the changed rules that it depends on."""
    docs = {k: (v or {}).get("doc", "") for k, v in (target.get("sources") or {}).items()}
    out: dict[str, list[str]] = {}
    for it in target.get("items") or []:
        for rid in rule_ids:
            r = pol.rules[rid]
            for ref in it.get("source") or []:
                key, _, anchor = ref.partition("#")
                if pol.for_doc(docs.get(key, "")) == r["source"] and (not anchor or anchor == r.get("anchor")):
                    out.setdefault(it["id"], []).append(rid)
                    break
    for d in debates.values():
        cited = {c.split("#")[0] for c in d.get("cited_rules") or []}
        for rid in rule_ids:
            if rid in cited and d.get("item"):
                out.setdefault(d["item"], []).append(rid)
    return {k: sorted(set(v)) for k, v in sorted(out.items())}


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    cmd = next((a for a in argv[1:] if a in ("check", "lock", "list")), "check")
    rn = Run(ws)
    scope = rn.require_scope()
    pol = P.load(scope=scope, root=ws.root)
    now = current(pol, scope, ws.root)
    if cmd == "lock":
        rn.write(LOCK, {"locked_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                                   "rules": {k: v for k, v in now.items() if "hash" in v}})
        n = sum(1 for v in now.values() if "hash" in v)
        print(f"Locked {n} rules in {ws.path(LOCK)}. Not locked: {len(now) - n} (vendor URLs, or documents not found).")
        return 0
    if cmd == "list":
        item = (opt(argv, "--item") or "").upper()
        target = target_of(ws)
        rules = list(pol.rules.values())
        if item:
            it = next((i for i in target.get("items") or [] if i["id"] == item), None)
            if not it:
                raise SystemExit(f"{item} is not in the target file")
            docs = {k: (v or {}).get("doc", "") for k, v in (target.get("sources") or {}).items()}
            rules = pol.rules_for([it.get("area")], docs, it.get("source"))
        for r in rules:
            where = r.get("url") or f"{r['source']}#{r.get('anchor')}"
            print(f"{r['id']:<8} [{r['status']}, rank {pol.rank_of_rule(r['id'])}{', ' + r['matched'] if r.get('matched') else ''}] {r['text']}  ({where})")
        return 0
    lock = rn.read(LOCK)
    diff = compare(now, lock)
    if not lock:
        print(f"No lock in this run yet: {len(diff['new'])} rules. Run 'sync_policy.py {ws.system} lock' after a debate.")
    for rid in diff["changed"]:
        r = pol.rules[rid]
        print(f"changed  {rid}: {r['source']}#{r['anchor']}")
    for rid in diff["missing"]:
        print(f"missing  {rid}: {now[rid]['why']}")
    if lock and diff["new"]:
        print(f"new      {', '.join(diff['new'])}")
    hit = affected(pol, rn.target, diff["changed"], rn.judged_debates())
    for item, rules in hit.items():
        print(f"stale    {item}: depends on {', '.join(rules)}. Debate it again.")
    if lock and not (diff["changed"] or diff["missing"]):
        print(f"No rule changed after the lock of {lock.get('locked_at')}. Vendor rules not checked: {len(diff['url'])}.")
    return 1 if diff["changed"] or diff["missing"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
