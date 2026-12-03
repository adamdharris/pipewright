#!/usr/bin/env python3
"""The body of the pull request of a debate session: the answers, the dissent, what they unblock, and what needs a person.

usage: render_pr.py <system> [--workspace <dir>] --session S-NNN [--base <git ref>] [--out <file>]

--base   the commit to compare plan.json with, to show which items the answers unblock. Default: the merge base of
         HEAD and the target ref of SCOPE.yml (target.repository.ref, else main). Without git, no difference is shown.
Writes debates/<session>/PR_BODY.md (or --out) and prints the title of the pull request.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import opt, target_repo, workspace_from_args  # noqa: E402
from pipewright.run import Run  # noqa: E402

COMMANDS = [("/pipewright accept T-…", "Optional. The approval of the pull request accepts every proposal."),
            ("/pipewright reject T-… <reason>", "Undo the answer. The item becomes \"discuss\", with the reason."),
            ("/pipewright redo T-… <constraint>", "Debate the item again. Both sides must respect the constraint."),
            ("/pipewright decide T-… <answer>", "You decide. The record names you."),
            ("/pipewright escalate T-… <role or @team>", "A person in that role decides. The item stays blocked.")]


def git(cwd: Path, *args: str) -> str | None:
    p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.stdout.strip() if p.returncode == 0 else None


def plan_at(ws, ref: str | None) -> dict | None:
    """plan.json at a commit, or None."""
    if not ref:
        return None
    top = git(ws.dir, "rev-parse", "--show-toplevel")
    if not top:
        return None
    text = ""
    for f in (ws.file("plan.json"), ws.dir / "plan.json"):   # a commit from before the run folder layout has it at the top
        rel = f.resolve().relative_to(Path(top).resolve()).as_posix()
        text = git(Path(top), "show", f"{ref}:{rel}")
        if text:
            break
    try:
        return json.loads(text) if text else None
    except json.JSONDecodeError:
        return None


def base_ref(ws, scope: dict, given: str | None) -> str | None:
    if given:
        return given
    ref = (target_repo(scope) or {}).get("ref") or "main"
    for r in (f"origin/{ref}", ref):
        mb = git(ws.dir, "merge-base", "HEAD", r)
        if mb:
            return mb
    return None


def unblocked(before: dict | None, after: dict | None) -> list[tuple[str, str, str]]:
    if not before or not after:
        return []
    old = {i["id"]: i["readiness"] for i in before.get("items", [])}
    return [(i["id"], old.get(i["id"], "new"), i["readiness"]) for i in after.get("items", []) if old.get(i["id"]) != i["readiness"]]


def cell(text) -> str:
    return str(text or "").replace("|", "\\|").replace("\n", " ")


def render(ws, scope: dict, session: str, debates: list[dict], diff: list[tuple[str, str, str]], base: str | None) -> tuple[str, str]:
    prop = [d for d in debates if d["action"] == "propose"]
    facts = [d for d in debates if d["action"] == "close"]
    esc = [d for d in debates if d["action"] == "escalate"]
    ticket = scope.get("ticket") or ""
    title = f"{ticket} pipewright debate {session}: {len(prop)} proposals, {len(facts)} facts, {len(esc)} for a person".strip()
    L = [f"## Debate {session} of {ws.system}", "",
         "Agents answered the open items of the plan. Each answer cites the team rules (policy/*.yml), the decision records "
         "or the evidence of the run. A script checked each citation. **Your approval of this pull request decides the proposals.** "
         "Use the commands below to change an answer before you approve.", "",
         "### Answers", "", "| Item | Answer | Action | How | Confidence | Decides |", "|---|---|---|---|---|---|"]
    for d in sorted(debates, key=lambda x: ({"propose": 0, "close": 1, "escalate": 2}.get(x["action"], 3), x["item"])):
        v = d.get("verdict") or {}
        L.append(f"| {d['item']} | {cell(d['recommendation'])} | {d['action']} | {cell(v.get('rule'))} | {v.get('confidence', '')} | {cell(d['decider']['role'])} |")
    dis = [d for d in prop if (d.get("verdict") or {}).get("dissent")]
    if dis:
        L += ["", "### Dissent", "", "The case that lost, in its own words. Read it before you approve."]
        for d in dis:
            x = d["verdict"]["dissent"]
            L += ["", f"**{d['item']}**: {x['option']}"] + [f"- {p}" for p in x["points"]]
    if diff:
        L += ["", "### What the answers change in the plan", "", "| Item | Before | After |", "|---|---|---|"]
        L += [f"| {i} | {a} | {b} |" for i, a, b in diff]
    elif base is None:
        L += ["", "### What the answers change in the plan", "", "No base commit: the difference is not shown."]
    if esc:
        L += ["", "### Needs a person", "", "These items stay blocked. The pull request can merge without them.", "",
              "| Item | Who decides | Why | Recommendation of the debate |", "|---|---|---|---|"]
        for d in esc:
            gh = " ".join(d["decider"].get("github") or [])
            L.append(f"| {d['item']} | {cell(d['decider']['role'])} {gh} | {cell('; '.join(d['reasons']))} | {cell(d['recommendation'])} |")
    L += ["", "### Commands", "", "Write a command as a comment on this pull request.", "", "| Command | Effect |", "|---|---|"]
    L += [f"| `{c}` | {e} |" for c, e in COMMANDS]
    L += ["", "### Test plan", "",
          "- [x] Each citation was checked by `debate.py cite`. Points without a valid citation were removed.",
          "- [x] Each judged item ran twice with the cases in swapped order.",
          "- [x] PLAN and the renderers ran again after the answers.",
          "- [ ] The reviewer read the dissent and the items for a person.",
          "- [ ] This pull request changes only the run folder (`.modernise/analysis/" + ws.system + "/`).", ""]
    rules = sorted({r for d in debates for r in d.get("cited_rules") or []})
    if rules:
        L += [f"Rules cited: {', '.join(rules)}.", ""]
    return title, "\n".join(L)


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    session = opt(argv, "--session")
    if not session:
        raise SystemExit("--session S-NNN is required")
    sd = ws.dir / "debates" / session
    rn = Run(ws)
    debates = list(rn.judged_debates(session).values())
    if not debates:
        raise SystemExit(f"no judged item in {sd}: run debate.py judge first")
    scope = rn.require_scope()
    base = base_ref(ws, scope, opt(argv, "--base"))
    diff = unblocked(plan_at(ws, base), rn.plan or None)
    title, body = render(ws, scope, session, debates, diff, base)
    out = Path(opt(argv, "--out") or sd / "PR_BODY.md")
    out.write_text(body, encoding="utf-8")
    print(title)
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
