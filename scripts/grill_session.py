#!/usr/bin/env python3
"""Checkpoints and the interview log of a grill-me session. The workspace must be a git repository.

usage: grill_session.py start    <system> [--workspace <dir>] --scope "phase 1" --interviewee "<name or role>" [--can-decide "T-ENV-3,T-OWN-1"] [--new]
       grill_session.py status   <system> [--workspace <dir>]
       grill_session.py note     <system> [--workspace <dir>] --session S-001 --text "..." [--item T-OWN-1]
       grill_session.py round    <system> [--workspace <dir>] --session S-001 --entries <file.json>
       grill_session.py answers  <system> [--workspace <dir>] --file <answers.json> --out <entries.json> [--session S-001 | --can-decide "T-ENV-3"]
       grill_session.py rollback <system> [--workspace <dir>] --session S-001 (--round N | --all) --reason "..." [--yes]
       grill_session.py end      <system> [--workspace <dir>] --session S-001 [--summary "..."]
       grill_session.py log      <system> [--workspace <dir>]

start     commits the current state as the checkpoint of the session, and starts the log.
          If a session for the same scope is still open, it stops and names it. Use --new to start another.
status    shows the open sessions, their last round and their side discussions
note      writes a short summary of a side discussion to the log; it decides nothing
round     writes the questions and answers of one round to the log, and commits all changes of the run folder
answers   checks an answers file that the HTML report downloaded, against the open questions of plan.json,
          and writes the entries of a round to --out. It changes no run file. An answer is "decided" only
          for the items that the session (or --can-decide) can decide; else "proposed". Exit 1 on any error.
rollback  without --yes, shows what would change. With --yes, puts the run folder back to its state before
          round N (or before the session), keeps the interview log, and commits that as a new commit.
          It never deletes history: every earlier state stays in git.
end       writes the summary and commits

Each commit message starts with ticket: of SCOPE.yml, the ticket key of the plan, when the scope names one.

The entries file of a round is a JSON list of objects with: item, question, recommended, answer,
verdict (decided, proposed, discuss or fact), and optional record and note.
Logs: .modernise/analysis/<system>/interviews/S-<NNN>-<date>.md (for people) and S-<NNN>.json (for the script).
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import conventions  # noqa: E402
from pipewright.core import opt, workspace_from_args  # noqa: E402

TRAILER = "\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"


class Git:
    def __init__(self, path: Path, ticket: str | None = None):
        self.path = path
        self.ticket = ticket          # the ticket key of the plan: a commit in the target repository starts with it
        top = self.run("rev-parse", "--show-toplevel", check=False)
        if not top:
            raise SystemExit(f"{path} is not in a git repository. Run 'git init' in the workspace first.")
        self.top = Path(top)
        self.path = self.top          # every path below is relative to the repository root

    def run(self, *args: str, check: bool = True) -> str:
        p = subprocess.run(["git", "-C", str(self.path), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if check and p.returncode != 0:
            raise SystemExit(f"git {' '.join(args)} failed: {p.stderr.strip()}")
        return p.stdout.strip()

    def rel(self, p: Path) -> str:
        return p.resolve().relative_to(self.top.resolve()).as_posix()

    def commit(self, paths: list[Path], message: str) -> str:
        if self.ticket and not message.startswith(self.ticket):
            message = f"{self.ticket} {message}"
        self.run("add", "-A", "--", *[self.rel(p) for p in paths])
        if not self.run("diff", "--cached", "--name-only"):
            self.run("commit", "--allow-empty", "-q", "-m", message + TRAILER)
        else:
            self.run("commit", "-q", "-m", message + TRAILER)
        return self.run("rev-parse", "--short", "HEAD")

    def changed(self, p: Path) -> list[str]:
        out = subprocess.run(["git", "-C", str(self.top), "status", "--porcelain", "-uall", "--", self.rel(p)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        return [l[3:].strip('"') for l in out.splitlines() if l.strip()]      # "XY path": do not strip the status columns


def ticket_of(ws) -> str | None:
    """ticket: of SCOPE.yml, if the run has a scope and the key is valid."""
    try:
        scope = ws.scope()
    except SystemExit:
        return None
    t = scope.get("ticket")
    return str(t) if conventions.load(scope, ws.root).valid_ticket(t) else None


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def paths(run_dir: Path, sid: str) -> tuple[Path, Path]:
    d = run_dir / "interviews"
    d.mkdir(exist_ok=True)
    md = next(iter(sorted(d.glob(f"{sid}-*.md"))), None) or d / f"{sid}-{dt.date.today().isoformat()}.md"
    return d / f"{sid}.json", md


def load(run_dir: Path, sid: str) -> dict:
    j, _ = paths(run_dir, sid)
    if not j.exists():
        raise SystemExit(f"no session {sid} in {run_dir / 'interviews'}")
    return json.loads(j.read_text(encoding="utf-8"))


def save(run_dir: Path, s: dict) -> None:
    j, md = paths(run_dir, s["id"])
    j.write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")
    md.write_text(render(s), encoding="utf-8")


def render(s: dict) -> str:
    L = [f"# {s['id']}: {s['scope']}, {s['started'][:10]}", "", "For: the people who review the decisions of this session.", "",
         "| Item | Value |", "|---|---|", f"| Interviewee | {s['interviewee']} |", f"| Can decide | {s.get('can_decide') or 'not stated'} |",
         f"| Scope | {s['scope']} |", f"| Started | {s['started'][:16].replace('T', ' ')} |", f"| Checkpoint | commit `{s['checkpoint']}` |",
         f"| Status | {s['status']} |", ""]
    for r in s["rounds"]:
        L += [f"## Round {r['n']} (commit `{r.get('commit', '?')}`)", "", f"Time: {r['at'][:16].replace('T', ' ')}.", ""]
        for i, e in enumerate(r["entries"], 1):
            L.append(f"{i}. {e['item']}: {e['question']}")
            if e.get("recommended"):
                L.append(f"   - Recommended: {e['recommended']}")
            L.append(f"   - Answer: {e.get('answer') or '-'}. Verdict: {e['verdict']}." + (f" Record: `{e['record']}`." if e.get("record") else ""))
            if e.get("note"):
                L.append(f"   - Note: {e['note']}")
        if r.get("files"):
            L += ["", "Files changed: " + ", ".join(f"`{f}`" for f in r["files"]) + "."]
        if r.get("rolled_back"):
            L += ["", f"Rolled back: {r['rolled_back']}."]
        L.append("")
    if s.get("notes"):
        L += ["## Side discussions", ""] + [f"- {x['at'][:16].replace('T', ' ')}, before round {x['before_round']}"
                                           + (f", on {x['item']}" if x.get("item") else "") + f": {x['text']}" for x in s["notes"]] + [""]
    if s.get("rollbacks"):
        L += ["## Rollbacks", ""] + [f"- {x['at'][:16].replace('T', ' ')}: {x['what']} (commit `{x['commit']}`). Reason: {x['reason']}" for x in s["rollbacks"]] + [""]
    if s.get("summary"):
        L += ["## Summary", "", s["summary"], ""]
    return "\n".join(L)


def sessions(run_dir: Path) -> list[dict]:
    d = run_dir / "interviews"
    return [json.loads(j.read_text(encoding="utf-8")) for j in sorted(d.glob("S-*.json"))] if d.exists() else []


def start(run_dir: Path, g: Git, scope: str, who: str, can: str | None, new: bool = False) -> dict:
    d = run_dir / "interviews"
    d.mkdir(exist_ok=True)
    same = [x for x in sessions(run_dir) if x["status"] == "open" and x["scope"] == scope]
    if same and not new:
        raise SystemExit(f"{same[-1]['id']} is still open for '{scope}', with {len(same[-1]['rounds'])} rounds. "
                         f"Continue it, close it with 'end', or start another with --new.")
    n = 1 + max([int(p.stem.split("-")[1]) for p in d.glob("S-*.json")] or [0])
    sid = f"S-{n:03d}"
    if g.changed(run_dir):     # keep the state before the session as its own commit
        g.commit([run_dir], f"grill {sid}: state before the session")
    s = {"id": sid, "scope": scope, "interviewee": who, "can_decide": can, "started": now(), "status": "open", "rounds": [], "rollbacks": [], "notes": []}
    s["checkpoint"] = g.run("rev-parse", "--short", "HEAD")
    save(run_dir, s)
    g.commit([run_dir / "interviews"], f"grill {sid} start: {scope} (checkpoint {s['checkpoint']})")
    return s


def add_round(run_dir: Path, g: Git, sid: str, entries: list[dict]) -> dict:
    s = load(run_dir, sid)
    for e in entries:
        for f in ("item", "question", "verdict"):
            if not e.get(f):
                raise SystemExit(f"each entry needs '{f}'")
    r = {"n": len(s["rounds"]) + 1, "at": now(), "entries": entries, "files": [f for f in g.changed(run_dir) if "/interviews/" not in f]}
    s["rounds"].append(r)
    save(run_dir, s)
    counts = {}
    for e in entries:
        counts[e["verdict"]] = counts.get(e["verdict"], []) + [e["item"]]
    msg = f"grill {sid} round {r['n']}: " + "; ".join(f"{v} {', '.join(i)}" for v, i in counts.items())
    r["commit"] = g.commit([run_dir], msg)
    save(run_dir, s)      # a commit cannot hold its own ID: the next commit of the session takes this update of the log
    return r


def note(run_dir: Path, sid: str, text: str, item: str | None = None) -> dict:
    """A side discussion: a summary for the log. It is committed with the next round, rollback or end."""
    s = load(run_dir, sid)
    n = {"at": now(), "before_round": len(s["rounds"]) + 1, "item": item, "text": text}
    s.setdefault("notes", []).append(n)
    save(run_dir, s)
    return n


def rollback(run_dir: Path, g: Git, sid: str, rnd: int | None, reason: str, yes: bool) -> str:
    s = load(run_dir, sid)
    if rnd is None:
        target, what = s["checkpoint"], f"all rounds of {sid}"
    else:
        r = next((x for x in s["rounds"] if x["n"] == rnd), None)
        if not r or not r.get("commit"):
            raise SystemExit(f"{sid} has no round {rnd} with a commit")
        target, what = g.run("rev-parse", "--short", f"{r['commit']}~1"), f"round {rnd} and the rounds after it"
    keep = g.rel(run_dir / "interviews")
    stat = g.run("diff", "--stat", target, "HEAD", "--", g.rel(run_dir), f":(exclude){keep}")
    if not yes:
        return f"Dry run. A rollback of {what} puts {g.rel(run_dir)} back to commit {target}. The interview log stays.\n{stat or 'No file changes.'}"
    g.run("checkout", target, "--", g.rel(run_dir), f":(exclude){keep}")
    # files that the rounds added must go too
    added = g.run("diff", "--name-only", "--diff-filter=A", target, "HEAD", "--", g.rel(run_dir), f":(exclude){keep}").splitlines()
    for f in added:
        (g.top / f).unlink(missing_ok=True)
    for r in s["rounds"]:
        if rnd is None or r["n"] >= rnd:
            r["rolled_back"] = f"{now()[:16].replace('T', ' ')}, {reason}"
    entry = {"at": now(), "what": f"rolled back {what} to commit {target}", "reason": reason, "commit": "?"}
    s["rollbacks"].append(entry)
    save(run_dir, s)
    entry["commit"] = g.commit([run_dir], f"grill {sid} rollback: {what}, to {target}. Reason: {reason}")
    save(run_dir, s)
    return f"Rolled back {what} to commit {target}. Run PLAN and the renderers again.\n{stat}"


def end(run_dir: Path, g: Git, sid: str, summary: str | None) -> str:
    s = load(run_dir, sid)
    s["status"], s["ended"], s["summary"] = "closed", now(), summary or ""
    save(run_dir, s)
    return g.commit([run_dir], f"grill {sid} end: {summary or 'closed'}")    # also takes the last round ID into the log


def answers(rest: list[str]) -> int:
    from pipewright.questions import answer_entries
    from pipewright.run import Run
    ws = workspace_from_args(rest)
    f, out = opt(rest, "--file"), opt(rest, "--out")
    if not f or not out:
        raise SystemExit("give --file <answers.json> and --out <entries.json>")
    can = opt(rest, "--can-decide")
    if "--session" in rest:
        can = load(ws.dir, opt(rest, "--session")).get("can_decide") or can
    try:
        data = json.loads(Path(f).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"{f}: not a JSON file ({e})")
    entries, errs, warns = answer_entries(Run(ws).plan, data, ws.system, {x.strip() for x in (can or "").split(",") if x.strip()})
    for w in warns:
        print("  WARNING", w)
    for e in errs:
        print("  ERROR", e)
    if errs:
        print(f"{len(errs)} errors: nothing written. Fix the file, or answer again on the current report.")
        return 1
    Path(out).write_text(json.dumps(entries, indent=1, ensure_ascii=False), encoding="utf-8")
    counts = {}
    for e in entries:
        counts[e["verdict"]] = counts.get(e["verdict"], 0) + 1
    print(f"wrote {len(entries)} entries to {out}: " + ", ".join(f"{n} {v}" for v, n in counts.items())
          + ". Record each answer (TARGET.yml, decision record, review log) as grill-me says, then run 'round' with this file.")
    return 0


def main(argv: list[str]) -> int:
    if argv and argv[0] == "answers":         # reads plan.json only: no git, no session needed
        return answers(argv[1:])
    if not argv or argv[0] not in ("start", "status", "note", "round", "rollback", "end", "log"):
        raise SystemExit(__doc__)
    cmd, rest = argv[0], argv[1:]
    ws = workspace_from_args(rest)
    g = Git(ws.dir, ticket_of(ws))
    sid = opt(rest, "--session")
    if cmd == "start":
        if not opt(rest, "--scope") or not opt(rest, "--interviewee"):
            raise SystemExit("--scope and --interviewee are required")
        s = start(ws.dir, g, opt(rest, "--scope"), opt(rest, "--interviewee"), opt(rest, "--can-decide"), "--new" in rest)
        print(f"{s['id']} started. Checkpoint: commit {s['checkpoint']}. Log: {paths(ws.dir, s['id'])[1]}")
    elif cmd == "status":
        open_ = [x for x in sessions(ws.dir) if x["status"] == "open"]
        if not open_:
            print("No open session.")
        for x in open_:
            last = x["rounds"][-1] if x["rounds"] else None
            print(f"{x['id']} open: {x['scope']}, {x['interviewee']}, started {x['started'][:16].replace('T', ' ')}, "
                  f"{len(x['rounds'])} rounds" + (f", last round {last['n']} at {last['at'][:16].replace('T', ' ')}" if last else "")
                  + f", {len(x.get('notes', []))} side discussions, checkpoint {x['checkpoint']}")
    elif cmd == "note":
        if not opt(rest, "--text"):
            raise SystemExit("--text is required")
        n = note(ws.dir, sid, opt(rest, "--text"), opt(rest, "--item"))
        print(f"{sid}: side discussion recorded before round {n['before_round']}")
    elif cmd == "round":
        f = opt(rest, "--entries")
        r = add_round(ws.dir, g, sid, json.loads(Path(f).read_text(encoding="utf-8")))
        print(f"{sid} round {r['n']} recorded: commit {r['commit']}. Files: {', '.join(r['files']) or 'none'}")
    elif cmd == "rollback":
        rnd = int(opt(rest, "--round")) if "--round" in rest else None
        if rnd is None and "--all" not in rest:
            raise SystemExit("give --round N or --all")
        print(rollback(ws.dir, g, sid, rnd, opt(rest, "--reason") or "not given", "--yes" in rest))
    elif cmd == "end":
        print(f"{sid} closed: commit {end(ws.dir, g, sid, opt(rest, '--summary'))}")
    else:
        for j in sorted((ws.dir / "interviews").glob("S-*.json")):
            s = json.loads(j.read_text(encoding="utf-8"))
            print(f"{s['id']} ({s['status']}): {s['scope']}, {s['interviewee']}, checkpoint {s['checkpoint']}, "
                  f"{len(s['rounds'])} rounds, {len(s['rollbacks'])} rollbacks")
            for r in s["rounds"]:
                print(f"  round {r['n']} {r.get('commit')}: " + ", ".join(f"{e['item']} {e['verdict']}" for e in r["entries"])
                      + (" (rolled back)" if r.get("rolled_back") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
