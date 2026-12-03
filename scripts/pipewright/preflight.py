"""The decisions of the preflight, from facts that its adapters gathered (scripts/preflight.py).

No file, database, git or network access: each function takes plain data and returns plain data, so
that a test gives dicts and reads the result. The adapters of scripts/preflight.py gather the facts:
the questions file, the repositories (git), the prior-work search, the database session (pipewright/session.py),
the sample files and the Run (pipewright/run.py).

The interface:
  checks(scope, drafted, facts)              -> (checks, database connections): what check writes to preflight.json
  database_statements(keywords)              -> the seed searches that a database session sends
  database_checks(scope, probes)             -> (connections, checks) from what each database session answered
  role_check(conn, role, rows, err, notes)   -> the check of the assessment role, from its grants
  answer_items(questions, follow_ups, raw)   -> the answers, word for word, with the option of each
  cross_check(answers, pf, questions, ...)   -> the conflicts between the answers and the evidence
  readiness(pf, answers, conflicts)          -> the verdict of each step
  repair_scope(text, root, system, ...)      -> the repaired SCOPE.yml text (comments kept), the target, the notes
  source_status_edit(text, scope, status)    -> SCOPE.yml with the answer of question 1, or None
  popups / follow_up / candidates            -> the pop-ups of the questions
  prefill_proposals(lines, questions, name)  -> proposed answers from the code lines of a repository
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable, Iterable

import yaml

from . import scopeedit, sources
from . import conventions
from .core import Relevance, current_and_target, mask, q_ident, same_path, target_infra, target_repo
from .roles import DESIGN, write_grants

STATUS_TEXT = {"new": "new source", "production": "production pipeline", "poc": "proof of concept"}
STATUS_ALIASES = {"prior_attempt": "poc"}         # the key before 26 Oct 2026
EXISTS = ("poc", "production")                     # the source exists: the follow-up asks which repository holds it
HOLDING = ("undecided", "to_create")       # target.repository status while the run waits in a holding workspace
TF_EXT = (".tf", ".tfvars", ".hcl")
TICKET_COMMENT = "The ticket key of the plan. Branches, commits and pull requests in the target repositories start with it."
REPO_COMMENT = ["The repository that the run builds. The run lives in it: <path>/.modernise/analysis/<system>.",
                "A repository is current or target, not both: do not list it in repositories."]
INFRA_COMMENT = ["The Terraform repository of the target. It can also be in repositories: a shared platform repository.",
                 "ASSESS reads its checked-out branch there as the current state. The target is the ref here."]
# the files that a new repository has before anyone builds in it, and the outputs of the run itself
GREEN_FIELD_RE = re.compile(r"(?i)^(readme(\.\w+)?|license(\.\w+)?|\.gitignore|\.gitattributes|\.github/.*|\.claude/.*|\.modernise/.*)$")
CLIENT_NAME = {"connector": "snowflake-connector-python", "cli": "snow CLI"}


class RepairError(ValueError):
    """The repair cannot make the scope that it means. A person edits SCOPE.yml."""


def chk(cid: str, title: str, status: str, found: str, fix: str = "") -> dict:
    return {"id": cid, "title": title, "status": status, "found": found, "fix": fix}


# ---------------------------------------------------------------- questions and pop-ups


def evidence_text(p: dict) -> str:
    ev = p.get("evidence") or []
    n = sum((p.get("counts") or {}).values()) or len(ev)
    return (f"{n} lines in {p['repo']}" + (f", for example {ev[0]['path']}:{ev[0]['line']}" if ev else "")) if p.get("repo") else ""


def popups(questions: list[dict], prefill: dict | None = None) -> list[list[dict]]:
    """The questions in the form of the AskUserQuestion tool, one list for each pop-up.

    With prefill (preflight.json), a proposed option says "(Recommended)" and gives its evidence. Evidence
    without an option goes into the question. Question 1 has no proposal.
    """
    props = (prefill or {}).get("proposals") or {}
    out: dict[int, list] = {}
    for qn in questions:
        p = props.get(qn["id"]) if qn["id"] != "source_status" else None
        options = []
        for o in qn["options"]:
            mine = bool(p and p.get("option") == o["key"])
            options.append({"label": o["label"] + (" (Recommended)" if mine else ""),
                            "description": (f"Proposed from {evidence_text(p)}. " if mine else "") + o["description"]})
        question = qn["question"] + (f" Evidence: {p['text']} ({evidence_text(p)})." if p and not p.get("option") else "")
        out.setdefault(qn["popup"], []).append({"id": qn["id"], "header": qn["header"], "question": question, "multiSelect": False,
                                                "options": options})
    return [out[k] for k in sorted(out)]


def has_code(g: dict) -> bool:
    return g["files"]["code"] + g["files"]["infra"] > 0


def candidates(prior_work: dict, target_text: str, scope: dict, root) -> list[dict]:
    """The repositories that can hold an existing source, the best first: cited in TARGET.yml as current, in scope, most code.

    target_text is the text of TARGET.yml ("" when there is none); root is the workspace of the run.
    """
    in_scope = {r.get("name") for r in scope.get("repositories") or []}
    out = []
    for g in (prior_work or {}).get("groups") or []:
        name = Path(g["path"]).name
        if not g["git"] or not has_code(g) or same_path(g["path"], root):
            continue
        cited = target_text.count(f"file:{name}:") + target_text.count(f"repo:{name}")
        out.append({"name": name, "path": Path(g["path"]).as_posix(), "in_scope": name in in_scope or g["in_scope"], "cited": cited,
                    "code": g["files"]["code"] + g["files"]["infra"]})
    return sorted(out, key=lambda c: (not c["cited"], not c["in_scope"], -c["code"], c["name"]))


def follow_up(questions: list[dict], follow_ups: list[dict], answer: str | None, cands: list[dict]) -> dict:
    """The follow-up of question 1: asked only when the answer says that the source exists. cands: candidates()."""
    fu = next(x for x in follow_ups if x["id"] == "source_repo")
    q1 = next(x for x in questions if x["id"] == "source_status")
    choice = choice_of(q1, answer)
    if choice == "other":
        return {"ask": False, "reason": "the answer to question 1 is not one of its options. Ask the person which option they mean, "
                "keep their words, and run follow-up again with the option label first"}
    if choice not in fu["when"]:
        return {"ask": False, "reason": f"the answer to question 1 ({choice or 'no answer'}) does not say that the source exists"}
    cands = cands[:2]
    a, b = (cands + [None, None])[:2]
    # a clear first: the only one, the only one that TARGET.yml cites, or in scope with half as much code again as the second
    strong = bool(a) and (b is None or (a["cited"] and not b["cited"]) or (a["in_scope"] and bool(a["cited"]) == bool(b["cited"])
                                                                           and a["code"] >= 1.5 * b["code"]))
    options = []
    for i, c in enumerate(cands):
        bits = (["in scope"] if c["in_scope"] else ["not in scope"]) + [f"{c['code']} code files"]
        if c["cited"]:
            bits.append(f"cited {c['cited']} times in TARGET.yml as current")
        options.append({"label": c["name"] + (" (Recommended)" if i == 0 and strong else ""), "description": f"{'; '.join(bits)}. {c['path']}"})
    options.append({"label": "Not in a repository", "description": "For example notebooks, manual SQL or files on a share only."})
    return {"ask": True, "popup": [{"id": fu["id"], "header": fu["header"], "question": fu["question"], "multiSelect": False, "options": options}]}


# ---------------------------------------------------------------- prefill: proposals from the existing repository

# The option that a line of code shows, for each question with an exclusive answer. A comment line does not count.
PREFILL_RULES = {
    "source_delivery": [
        ("file", re.compile(r"(?i)\bcopy\s+into\b|\bmetadata\$filename\b|\bs3://|\bstorage_integration\b|\bput\s+file://")),
        ("api", re.compile(r"(?i)\brequests\.(get|post)\(|\bhttpx\.|\burllib\.request\b")),
        ("replication", re.compile(r"(?i)\b(fivetran|debezium|airbyte|change_tracking|dms_task)\b"))],
    "change_history": [
        ("incremental", re.compile(r"(?i)\bis_incremental\(\)|\bmerge\s+into\b|\bincremental_strategy\b")),
        ("snapshot_versions", re.compile(r"(?i)\bbatch_id\b|\bdbt_valid_from\b|(?<!\d)(19|20)\d{2}/\d{2}/\d{2}/")),
        ("snapshot_latest", re.compile(r"(?i)\bcreate\s+or\s+replace\s+table\b|\btruncate\s+table\b|\boverwrite\s*=\s*true\b"))],
}
CONSUMER_RULES = {"Neo4j": re.compile(r"(?i)\bneo4j\b"), "Power BI": re.compile(r"(?i)\bpower\s?bi\b"), "Tableau": re.compile(r"(?i)\btableau\b"),
                  "Streamlit": re.compile(r"(?i)\bstreamlit\b"), "Looker": re.compile(r"(?i)\blooker\b")}
DATABASE_RE = re.compile(r"(?i)^\s*database:\s*['\"]?([A-Za-z_][\w$]*)['\"]?\s*$|\buse\s+database\s+([A-Za-z_][\w$]*)")


def prefill_proposals(lines: Iterable[tuple[str, int, str]], questions: list[dict], name: str) -> dict:
    """Proposals for the questions that the code shows, from (relative path, line number, line) of each code line
    of the repository name. The person confirms each one."""
    q = {x["id"]: x for x in questions}
    label = {qid: {o["key"]: o["label"] for o in x["options"]} for qid, x in q.items()}
    hits: dict[tuple, list] = {}
    consumers: dict[str, list] = {}
    dbs: dict[str, list] = {}
    for rel, ln, line in lines:
        for qid, rules in PREFILL_RULES.items():
            for key, rx in rules:
                if rx.search(line):
                    hits.setdefault((qid, key), []).append((rel, ln, line))
        for cname, rx in CONSUMER_RULES.items():
            if rx.search(line):
                consumers.setdefault(cname, []).append((rel, ln, line))
        m = DATABASE_RE.search(line)
        if m and "{" not in line:
            dbs.setdefault((m.group(1) or m.group(2)).upper(), []).append((rel, ln, line))

    def ev(rows):
        return [{"path": r, "line": n, "excerpt": mask(x, 120)} for r, n, x in rows[:3]]
    out = {}
    for qid, rules in PREFILL_RULES.items():
        counts = {label[qid][k]: len(hits.get((qid, k), [])) for k, _ in rules}
        ranked = sorted(((len(hits.get((qid, k), [])), k) for k, _ in rules), reverse=True)
        if not ranked or ranked[0][0] == 0:
            continue
        top = ranked[0][1] if len(ranked) == 1 or ranked[0][0] > ranked[1][0] else None     # a tie proposes no option
        out[qid] = {"repo": name, "option": top, "label": label[qid].get(top), "counts": counts,
                    "text": (f"{label[qid][top]}" if top else "the code shows more than one: " + ", ".join(f"{k} {v}" for k, v in counts.items() if v)),
                    "evidence": ev(hits[(qid, top)] if top else [r for k, _ in rules for r in hits.get((qid, k), [])])}
    if consumers:
        names = sorted(consumers, key=lambda c: -len(consumers[c]))
        out["consumers"] = {"repo": name, "option": "existing", "label": label["consumers"]["existing"],
                            "counts": {c: len(consumers[c]) for c in names}, "text": f"{label['consumers']['existing']}: {', '.join(names)}",
                            "evidence": ev([r for c in names for r in consumers[c]])}
    if dbs:
        out["landing_standards"] = {"repo": name, "option": None, "counts": {d: len(v) for d, v in dbs.items()},
                                    "text": f"the existing pipeline uses the databases {', '.join(sorted(dbs))}. The code does not show a written standard",
                                    "evidence": ev([r for v in dbs.values() for r in v])}
    return out


# ---------------------------------------------------------------- checks that need no person
#
# A repository fact (the adapter repo_facts()) is {"exists": bool} for a folder that is not there, else also
# {"git": bool}, and for a git repository also {"refs": {ref: found}, "head": branch, "files": [tracked files],
# "dbt_project": bool}.


def tool_checks(scope: dict, tools: dict) -> list[dict]:
    """tools: {"python": (major, minor, micro), "git": path or None, "hcl2": version or None,
    "clients": [(connection, client or None, note or None)] for each database of the scope (session.client_for)}."""
    out = []
    v = tuple(tools["python"])
    out.append(chk("python", "Python 3.9 or newer", "ok" if v >= (3, 9) else "fail", f"Python {v[0]}.{v[1]}.{v[2]}, PyYAML present",
                   "" if v >= (3, 9) else "Install Python 3.9 or newer."))
    out.append(chk("git", "git", "ok" if tools["git"] else "fail", tools["git"] or "not found",
                   "" if tools["git"] else "Install git. ASSESS reads repository metadata, and grill-me makes commits."))
    hcl2 = tools["hcl2"]
    from .targetview import HCL2_PIN         # MAP reads the .tf files of the target components with python-hcl2
    out.append(chk("hcl2", "Terraform parser (python-hcl2)", "ok" if hcl2 else "warn",
                   f"python-hcl2 {hcl2} present" if hcl2 else "not installed: the map shows no Terraform objects",
                   "" if hcl2 else f"Run: python -m pip install {HCL2_PIN}"))
    if not scope["databases"]:
        out.append(chk("db_client", "Database client", "ok", "no database in scope: not needed"))
        return out
    found, status = [], "ok"
    for conn, client, note in tools["clients"]:          # the same rule as session.open(), so the check and ASSESS agree
        found.append(f"{conn}: {CLIENT_NAME.get(client, 'no client')}" + (f" ({note})" if note and client else ""))
        status = "fail" if client is None else "warn" if note and status == "ok" else status
    out.append(chk("db_client", "Database client", status, "; ".join(found),
                   "Run: python -m pip install snowflake-connector-python" if status != "ok" else ""))
    return out


def workspace_check(root, top: str) -> dict:
    """top: the top folder of the git repository of the workspace, or ""."""
    if top:
        return chk("workspace_git", "Workspace is a git repository", "ok", top)
    return chk("workspace_git", "Workspace is a git repository", "warn", f"{root} is not in a git repository",
               "grill-me needs git for its checkpoints. Ask the person, then run git init in the workspace.")


def scope_checks(scope: dict, drafted: bool, repos: list[dict], found_roots: list[str]) -> list[dict]:
    """repos: the repository fact of each repository of the scope, in order, with its branches in refs.
    found_roots: the search roots that are folders."""
    out = []
    kws = scope["seeds"]["keywords"]
    found = f"{'drafted now' if drafted else 'SCOPE.yml'}: keywords {kws}, {len(scope['repositories'])} repositories, {len(scope['databases'])} connections"
    if not kws:
        out.append(chk("scope", "Scope", "fail", found, "Add seeds.keywords to SCOPE.yml."))
    elif not scope["repositories"] and not scope["databases"]:
        out.append(chk("scope", "Scope", "warn", found, "ASSESS has nothing to scan. Add a repository or a database, or confirm that the source is new."))
    else:
        out.append(chk("scope", "Scope", "ok", found))
    missing, notgit, nobranch = [], [], []
    for r, f in zip(scope["repositories"], repos):
        if not f["exists"]:
            missing.append(r["name"])
        elif not f["git"]:
            notgit.append(r["name"])
        else:
            nobranch += [f"{r['name']}:{b}" for b in r.get("branches", []) if not f["refs"].get(b)]
    n = len(scope["repositories"])
    if missing:
        out.append(chk("repositories", "Repositories in scope", "fail", f"{n - len(missing)} of {n} found. Missing: {', '.join(missing)}",
                       "Clone the repository, or correct its path in SCOPE.yml."))
    elif notgit or nobranch:
        out.append(chk("repositories", "Repositories in scope", "warn", "; ".join(x for x in (
            f"not git: {', '.join(notgit)}" if notgit else "", f"branch not found: {', '.join(nobranch)}" if nobranch else "") if x),
            "Without git, ASSESS has no commit or branch facts. Fetch the branches that SCOPE.yml names."))
    else:
        out.append(chk("repositories", "Repositories in scope", "ok", f"{n} of {n} found" if n else "none named"))
    roots = scope.get("search_roots", [])
    bad = [r for r in roots if r not in found_roots]
    if not roots:
        out.append(chk("search_roots", "Search roots", "warn", "none", "The prior-work search and the reverse lookup cannot run. Add search_roots to SCOPE.yml."))
    elif bad:
        out.append(chk("search_roots", "Search roots", "warn", f"not found: {', '.join(bad)}", "Correct search_roots in SCOPE.yml."))
    else:
        out.append(chk("search_roots", "Search roots", "ok", ", ".join(roots)))
    return out


def _state(f: dict) -> list[str]:
    return [x for x in f.get("files") or [] if x and not GREEN_FIELD_RE.match(x)]


def target_check(scope: dict, root, system: str, f: dict | None) -> dict:
    """Where the run lives and what it builds: the target repository, its branch, and whether it is green field.

    root is the workspace of the run; f is the repository fact of target.repository.path, with its ref."""
    cid, title = "target_repo", "Target repository"
    t = target_repo(scope)
    both = current_and_target(scope, root)
    if both:
        return chk(cid, title, "fail", f"{', '.join(both)} is in repositories, and it is the target repository or the workspace of the run",
                   "A repository is current or target, not both. Move it from repositories to target.repository in SCOPE.yml. "
                   "ASSESS stops until then.")
    if not t:
        return chk(cid, title, "warn", "SCOPE.yml names no target repository",
                   "Ask the person where the run builds the target: an existing repository, a new one, or not decided. "
                   "Write it as target.repository in SCOPE.yml.")
    if t.get("status") in HOLDING:
        what = "not decided" if t["status"] == "undecided" else f"to be created: {t.get('org')}/{t.get('name')}"
        return chk(cid, title, "warn", f"{what}. The run waits in the holding workspace {root}",
                   f"When the repository exists, move .modernise/analysis/{system} into it, set target.repository in SCOPE.yml, "
                   "and run check again with --target-repo.")
    p = Path(str(t.get("path") or ""))
    if not t.get("path") or not (f or {}).get("exists"):
        return chk(cid, title, "fail", f"not found: {t.get('path') or 'no path'}",
                   "Clone the target repository, or correct target.repository.path in SCOPE.yml.")
    if not same_path(p, root):
        return chk(cid, title, "fail", f"the run is in {root}, not in the target repository {p}",
                   f"Move .modernise/analysis/{system} into {p}, and run check again with --target-repo {p}.")
    if not f["git"]:
        return chk(cid, title, "warn", f"{p} is not a git repository", "Clone the target repository with git, so that the run has its commits.")
    ref = t.get("ref")
    if ref and not f["refs"].get(ref):
        return chk(cid, title, "warn", f"{t['name']}: branch {ref} not found",
                   f"Create the branch for the run (git -C \"{p}\" switch -c {ref}), fetch it, or correct target.repository.ref in SCOPE.yml.")
    files = _state(f)
    state = ("green field: no files yet" if not files else
             f"scaffolded: {len(files)} files" + (", a dbt project" if f.get("dbt_project") else ""))
    return chk(cid, title, "ok", f"{t['name']}" + (f", branch {ref}" if ref else "") + f"; {state}")


def infra_check(scope: dict, f: dict | None, clone_error: str | None = None) -> dict:
    """The Terraform repository of the target. It can also be a current repository: a shared platform repository.

    f is the repository fact of target.infrastructure.path, with its ref; clone_error the error of a clone with --clone."""
    cid, title = "target_infra", "Target infrastructure"
    t = target_infra(scope)
    if not t:
        return chk(cid, title, "warn", "SCOPE.yml names no Terraform repository for the target",
                   "Ask the person if the target needs Terraform (databases, schemas, stages, integrations, roles). Write it as "
                   "target.infrastructure in SCOPE.yml, or {status: none} if the target needs none.")
    if t.get("status") == "none":
        return chk(cid, title, "ok", "none: the target needs no Terraform repository")
    p = Path(str(t.get("path") or ""))
    if not t.get("path"):
        return chk(cid, title, "fail", "no path", "Give target.infrastructure.path, or its url, in SCOPE.yml.")
    if clone_error:
        return chk(cid, title, "fail", f"git clone {t.get('url')} failed: {mask(clone_error)}", "Check the URL and your GitHub access, then run check again.")
    if not (f or {}).get("exists"):
        return chk(cid, title, "fail", f"not found: {p}",
                   f"Run check again with --clone. It clones {t['url']} into {p}." if t.get("url") else
                   "Clone the repository there, or correct target.infrastructure.path in SCOPE.yml.")
    if not f["git"]:
        return chk(cid, title, "warn", f"{p} is not a git repository", "Clone the repository with git, so that the run has its commits.")
    current = next((r for r in scope["repositories"] if r.get("name") == t.get("name") or (r.get("path") and same_path(r["path"], p))), None)
    head = f["head"]
    ref = t.get("ref")
    if ref and not f["refs"].get(ref):
        return chk(cid, title, "warn", f"{t['name']}: branch {ref} not found",
                   f"Create the branch for the run (git -C \"{p}\" switch -c {ref}), fetch it, or correct target.infrastructure.ref in SCOPE.yml.")
    if current and ref and head == ref:
        return chk(cid, title, "warn", f"{t['name']}: the target branch {ref} is checked out, and ASSESS reads the checked-out branch "
                                       "as the current state, so the current state and the target are the same",
                   f"Check out the current branch (for example main) in {p} before ASSESS. Build the target on {ref}.")
    files = _state(f)
    tf = [x for x in files if x.endswith(TF_EXT)]
    state = "green field: no files yet" if not files else f"scaffolded: {len(files)} files, {len(tf)} Terraform files"
    also = f"; also a current repository: ASSESS reads its branch {head or '?'} as the current state" if current else ""
    return chk(cid, title, "ok", f"{t['name']}" + (f", branch {ref}" if ref else "") + f"; {state}{also}")


def ticket_check(scope: dict, root=None) -> dict:
    """The ticket key of the plan: branches, commits and pull requests in the target repositories start with it.

    conventions.yml says whether a ticket is required, its pattern and what the messages call it."""
    cv = conventions.load(scope, root)
    t = scope.get("ticket")
    if not t:
        if not cv.ticket_required:
            return chk("ticket", "Ticket", "ok", "none (the conventions do not require a ticket)")
        return chk("ticket", "Ticket", "warn", f"SCOPE.yml names no {cv.ticket_label}",
                   f"Commits in the target repository need a {cv.ticket_label}. Ask the person for the ticket of the plan, "
                   "and write it as ticket: in SCOPE.yml.")
    if not cv.valid_ticket(t):
        return chk("ticket", "Ticket", "fail", f"{t} is not a {cv.ticket_label}",
                   f"Write the key in SCOPE.yml in the form {cv.ticket_example}, for example ticket: {cv.ticket_example}.")
    return chk("ticket", "Ticket", "ok", str(t))


def proposals(pw: dict) -> list[dict]:
    """The repositories of the prior-work search that name the seeds in code, and are not in scope."""
    return [g for g in pw["groups"] if g["git"] and not g["in_scope"] and has_code(g)]


def prior_checks(pw: dict) -> list[dict]:
    if not pw["searched"]:
        return [chk("prior_work", "Prior-work search", "warn", "not run: no search root", "Add search_roots to SCOPE.yml.")]
    code = [g for g in pw["groups"] if has_code(g)]
    docs = [g for g in pw["groups"] if not has_code(g) and g["files"]["doc"]]
    found = (f"{pw['files_read']} files read. {len(code)} folders name the seeds in code or infrastructure, {len(docs)} in documents only. "
             f"{pw['data_files_total']} data files have a matching path. {len(pw['worktrees_skipped'])} git worktrees skipped.")
    out = [chk("prior_work", "Prior-work search", "ok", found)]
    props = proposals(pw)
    if props:
        out.append(chk("scope_gaps", "Repositories not in scope", "warn", f"{len(props)} repositories with code or infrastructure hits are not in scope: "
                       + ", ".join(g["name"] for g in props[:8]), "Confirm each one with the person. SCOPE.yml lists them as comments when the preflight drafts it."))
    return out


def role_ids(conn: str) -> tuple[str, str]:
    return f"role:{conn}", f"Assessment role for {conn}"


def role_statement(role: str) -> str:
    return f"show grants to role {q_ident(role)}"


def role_check(conn: str, role: str, rows: list[dict], err: str | None, notes: list[str]) -> dict:
    """A role with write or ownership grants can change pipeline objects: ASSESS is then not ready.

    rows, err: the answer to role_statement(role); notes: the notes of the database session."""
    cid, title = role_ids(conn)
    if err:
        return chk(cid, title, "warn", f"the grants of role {role} cannot be read: {mask(err)}",
                   "Ask for a role that can read its own grants, so that preflight can check it.")
    writes, inherited = write_grants(rows)
    notes = list(notes)
    if writes:
        ex = writes[0]
        return chk(cid, title, "fail", f"role {role} has {len(writes)} ownership or write grants, for example {ex.get('privilege')} on "
                                       f"{ex.get('granted_on')} {ex.get('name')}. An assessment with this role can change pipeline objects.",
                   f"Run assessments with a read-only role, for example ACCOUNT_VIEWER_ROLE, and name it as `role:` of this connection in SCOPE.yml. See {DESIGN}.")
    if inherited:
        notes.append(f"role {role} inherits {', '.join(inherited)}. Preflight does not read the grants of those roles")
    return chk(cid, title, "warn" if notes else "ok", f"role {role} has no direct write grants" + "".join(f". {n.rstrip('.')}" for n in notes),
               f"Name the assessment role as `role:` of this connection in SCOPE.yml. See {DESIGN}." if notes else "")


def session_role(context: dict | None) -> str:
    """The role of a database session, from its context: the role whose grants the role check reads."""
    return str((context or {}).get("role") or "").upper()


def database_statements(keywords: list[str]) -> list[tuple[str, str]]:
    """(kind, statement) of each search of the account for objects that name a seed. Metadata only."""
    out = []
    for kw in keywords:
        k = re.sub(r"[^A-Za-z0-9_]", "", kw)
        if not k:
            continue
        out += [("object", f"show objects like '%{k}%' in account"), ("stage", f"show stages like '%{k}%' in account"),
                ("integration", f"show integrations like '%{k}%'")]
    return out


def database_checks(scope: dict, probes: list[dict]) -> tuple[list[dict], list[dict]]:
    """The connections of preflight.json and the database checks, from one probe for each database of the scope.

    A probe is what the database session answered:
      {"refused": message}                  the session refused the role (roles.RoleRefused)
      {"error": message}                    the session cannot be opened
      {"context": {...}, "notes": [...],    the session: its context and notes,
       "grants": (rows, error),             the answer to role_statement(session_role(context)),
       "sources": [...],                    sources.probe() of its databases,
       "searches": [(kind, sql, rows, error)]}   the answer to each of database_statements(keywords)
    """
    rel = Relevance(scope["seeds"]["keywords"])
    conns, out = [], []
    for cfg, pr in zip(scope["databases"], probes):
        c = {"connection": cfg.get("connection"), "databases": cfg.get("databases", []), "ok": False, "objects": [], "errors": []}
        conns.append(c)
        if "refused" in pr:
            c["errors"].append(pr["refused"])
            out.append(chk(*role_ids(c["connection"]), "fail", pr["refused"],
                           f"Connect with the read-only assessment role, and name it as `role:` of this connection in SCOPE.yml. See {DESIGN}."))
            continue
        err = pr.get("error")
        if err or pr.get("context") is None:
            c["errors"].append(err or "no result")
            out.append(chk(f"db:{c['connection']}", f"Connection {c['connection']}", "fail", mask(err or "no result"),
                           "Fix the connection in the Snowflake connections file, or sign in again (see the aws-cli-signin and Snowflake set-up notes)."))
            continue
        ctx = pr["context"]
        c.update(ok=True, account=ctx.get("account"), role=ctx.get("role"))
        rc = role_check(c["connection"], session_role(ctx), *pr["grants"], pr.get("notes") or [])
        c["sources"] = pr["sources"]
        bad = sources.unreadable(c["sources"])
        sc = chk(f"sources:{c['connection']}", f"Sources the role can read ({c['connection']})", "warn" if bad else "ok",
                 sources.summary(c["sources"]),
                 f"A check that needs a source that the role cannot read does not run, and ASSESS records an UNKNOWN. See {DESIGN}." if bad else "")
        in_scope = {d.upper() for d in c["databases"]}
        seen: set[str] = set()
        for kind, sql, rows, serr in pr["searches"]:
            if serr:
                c["errors"].append(f"{sql}: {serr}")
                continue
            for r in rows:
                name = r.get("name") or ""
                if not rel(name):
                    continue
                db, sch = r.get("database_name") or "", r.get("schema_name") or ""
                fq = ".".join(x for x in (db, sch, name) if x)
                if fq in seen:
                    continue
                seen.add(fq)
                sub = str(r.get("type") or "").lower()
                c["objects"].append({"kind": str(r.get("kind")).lower() if kind == "object" else f"{kind} {sub}".strip(), "name": fq, "rows": r.get("rows"),
                                     "created_on": str(r.get("created_on") or "")[:10], "in_scope_db": (db.upper() in in_scope) if db else None,
                                     "url": mask(r.get("url") or "", 120)})
        c["objects"] = sorted(c["objects"], key=lambda o: o["name"])[:300]
        status = "warn" if c["errors"] else "ok"
        out.append(chk(f"db:{c['connection']}", f"Connection {c['connection']}", status,
                       f"account {c['account']}, role {c['role']}. {len(c['objects'])} objects name the seeds"
                       + (f". {len(c['errors'])} statements refused or failed" if c["errors"] else ""),
                       "The role cannot see everything. Check preflight_queries.log, and ask for a role that can read the metadata." if c["errors"] else ""))
        out += [rc, sc]
    return conns, out


def pick_samples(data_files: list[dict], n: int) -> list[str]:
    """One file for each folder and file type, so that five copies of one export do not hide the source format."""
    seen, out = set(), []
    for d in data_files:
        key = (os.path.dirname(d["path"]), os.path.splitext(d["path"])[1].lower())
        if key not in seen:
            seen.add(key)
            out.append(d["path"])
    return out[:n]


def sample_check(samples: list[dict]) -> dict:
    ok = [s for s in samples if s.get("exists")]
    missing = [s["path"] for s in samples if not s.get("exists")]
    if not ok:
        return chk("samples", "Source samples", "warn", "no sample found" + (f"; not found: {', '.join(missing)}" if missing else ""),
                   "For a new source, put the path of one sample file in SCOPE.yml source.samples.")
    desc = "; ".join(f"{Path(s['path']).name}: {s.get('format')}" + (f", root <{s['root']}>" if s.get("root") else "") for s in ok[:5])
    return chk("samples", "Source samples", "warn" if missing else "ok", f"{len(ok)} profiled. {desc}" + (f". Not found: {', '.join(missing)}" if missing else ""),
               "Correct the sample paths in SCOPE.yml." if missing else "")


def target_file_check(name: str, exists: bool) -> dict:
    return (chk("target", "Target file", "ok", name) if exists else
            chk("target", "Target file", "warn", f"no {name}", "MAP writes no target view, and PLAN stops. Write the target after ASSESS."))


def checks(scope: dict, drafted: bool, facts: dict) -> tuple[list[dict], list[dict]]:
    """The checks of preflight.json, in their order, and the database connections.

    facts: {"root", "system", "tools" (tool_checks), "workspace_top" (workspace_check), "repositories" and "search_roots"
    (scope_checks), "target" and "infra" (repository facts), "clone_error", "prior_work" (the prior-work search),
    "db_skipped" (--skip-db), "databases" (database_checks probes), "samples" (sample profiles),
    "target_file" (its name), "target_exists"}.
    """
    out = (tool_checks(scope, facts["tools"]) + [workspace_check(facts["root"], facts["workspace_top"])]
           + scope_checks(scope, drafted, facts["repositories"], facts["search_roots"])
           + [target_check(scope, facts["root"], facts["system"], facts["target"]), infra_check(scope, facts["infra"], facts.get("clone_error")),
              ticket_check(scope, facts["root"])])
    out += prior_checks(facts["prior_work"])
    conns: list[dict] = []
    if facts["db_skipped"]:
        out.append(chk("db", "Database access", "warn", "skipped (--skip-db)", "Run check again without --skip-db before ASSESS."))
    elif scope["databases"]:
        conns, dbc = database_checks(scope, facts["databases"])
        out += dbc
    out.append(sample_check(facts["samples"]))
    out.append(target_file_check(facts["target_file"], facts["target_exists"]))
    return out, conns


# ---------------------------------------------------------------- SCOPE.yml edits (the text keeps its comments)


def repair_scope(text: str, root, system: str, *, ticket: str | None = None, target_ref: str | None = None, target_style: str | None = None,
                 root_git: dict | None = None, infra: str | None = None, infra_ref: str | None = None,
                 infra_entry: Callable[[str | None], dict] | None = None) -> tuple[str, dict | None, dict | None, list[str]]:
    """The repaired SCOPE.yml text, its target.repository and target.infrastructure, and the notes for the person.

    root is the workspace of the run, and root_git its git facts: {"branch": checked-out branch, "url": origin}.
    ticket, target_ref, target_style, infra (a path, a URL or "none") and infra_ref come from the arguments.
    infra_entry(ref) gives target.infrastructure for a path or URL, on the branch ref.
    Raises RepairError when the arguments or the edit do not give the scope that the repair means, and
    scopeedit.EditError for a form of SCOPE.yml that the edit does not know.
    """
    scope = yaml.safe_load(text) or {}
    scope.setdefault("repositories", [])
    new, notes, root_git = text, [], root_git or {}
    cv = conventions.load(scope, root)
    if ticket and not cv.valid_ticket(ticket):
        raise RepairError(f"--ticket {ticket} is not a {cv.ticket_label}. Give it in the form {cv.ticket_example}.")
    if ticket and ticket != scope.get("ticket"):
        new = scopeedit.set_top_key(new, "ticket", ticket, TICKET_COMMENT)
    ticket = ticket or scope.get("ticket")
    if not ticket and cv.ticket_required:
        notes.append(f"SCOPE.yml names no {cv.ticket_label}. Give it with --ticket <{cv.ticket_example}>.")

    target = target_repo(scope)
    moved = current_and_target(scope, root)
    for name in moved:
        r = next(x for x in scope["repositories"] if (x.get("name") or x.get("path")) == name)
        new = scopeedit.remove_list_item(new, "repositories", r["name"])
        if not target and same_path(r["path"], root):       # the workspace is the target repository
            ref = target_ref or root_git.get("branch") or cv.run_branch(ticket, system)
            url = root_git.get("url")
            target = {"style": target_style or "dbt", "name": r["name"], **({"url": url} if url else {}),
                      "path": Path(r["path"]).as_posix(), **({"ref": ref} if ref else {})}
            new = scopeedit.set_target_block(new, "repository", target, REPO_COMMENT)
    if not target:
        notes.append("SCOPE.yml names no target repository. Give it with preflight.py check --target-repo, or write target.repository.")

    have = target_infra(scope)
    if infra:
        ref = infra_ref or (target or {}).get("ref") or cv.run_branch(ticket, system)
        wanted = {"status": "none"} if infra == "none" else infra_entry(ref)
        if wanted != have:
            have = wanted
            new = scopeedit.set_target_block(new, "infrastructure", have, INFRA_COMMENT)
    elif not have:
        notes.append("SCOPE.yml names no Terraform repository for the target. Give it with --target-infra <url or path>, or --target-infra none.")

    for r in scope["repositories"]:
        if (r.get("name") or r.get("path")) not in moved and re.match(r"(?i)\s*target\b", str(r.get("role_hint") or "")):
            notes.append(f"repositories: the role_hint of {r.get('name')} says \"{r['role_hint']}\". A current repository is not "
                         "the target. Correct the role_hint, or move the repository to the target.")

    if new != text:
        loaded = yaml.safe_load(new) or {}                     # the edit must give the scope that the repair means
        names = [x.get("name") for x in loaded.get("repositories") or []]
        if any(n in names for n in moved) or target_repo(loaded) != target \
                or target_infra(loaded) != have or (ticket and loaded.get("ticket") != ticket):
            raise RepairError("The repair did not give the scope that it means. Edit SCOPE.yml by hand.")
    return new, target, have, notes


def source_status_edit(text: str, scope: dict, status: str | None) -> str | None:
    """SCOPE.yml with source_status from the answer to question 1, or None when it has one or the answer is not an option."""
    if status not in STATUS_TEXT or "source_status" in scope:
        return None
    return text + f"\n# From PREFLIGHT.md, question 1. Change it here if the answer changes.\nsource_status: {status}\n"


# ---------------------------------------------------------------- answers, cross-check and readiness


def choice_of(question: dict, answer: str | None) -> str | None:
    """The option key that the answer starts with, 'unknown' for a 'don't know', else 'other'."""
    if not answer or not answer.strip():
        return None
    a = re.sub(r"\(recommended\)", "", answer, flags=re.I).strip().lower().replace("’", "'")
    for o in question["options"]:
        if any(a.startswith(x.lower().replace("’", "'")) for x in [o["label"], *(o.get("aliases") or [])]):
            return o["key"]
    if re.match(r"(don'?t know|do not know|not sure|unknown)\b", a):
        return "unknown"
    return "other"


def answer_items(questions: list[dict], follow_ups: list[dict], raw: dict) -> dict:
    """The answers word for word, with the option of each: question id -> {"answer", "choice"}.

    A question with no answer has answer None. A follow-up is there only when it has an answer."""
    items = {}
    for qn in questions:
        a = raw.get(qn["id"])
        text = a if isinstance(a, str) else None
        items[qn["id"]] = {"answer": text if text and text.strip() else None, "choice": choice_of(qn, text)}
    for fu in follow_ups:
        a = raw.get(fu["id"])
        if isinstance(a, str) and a.strip():
            items[fu["id"]] = {"answer": a, "choice": None}
    return items


def cross_check(answers: dict, pf: dict, questions: list[dict], scope: dict | None = None, root=None,
                branches: dict | None = None) -> list[dict]:
    """Compare the answers with the evidence. A conflict is for the person to settle, not for the agent.

    branches: repository name -> (checked-out branch, default branch), for the repositories of the scope."""
    pw = pf["prior_work"]
    code = [g for g in pw["groups"] if has_code(g)]
    objs = [o for c in pf.get("database", []) for o in c["objects"]]
    db_searched = any(c["ok"] for c in pf.get("database", []))
    found = bool(code or objs)
    evidence = (f"{len(code)} folders with code or infrastructure that names the seeds"
                + (f", and {len(objs)} database objects" if db_searched else ", and the database was not searched"))
    status = (answers.get("source_status") or {}).get("choice")
    status = STATUS_ALIASES.get(status, status)
    out = []
    if not pw["searched"]:
        out.append({"severity": "gap", "text": "The prior-work search did not run, so the source status answer is not checked."})
    elif status == "new" and found:
        out.append({"severity": "conflict", "text": f"The answer says the source is new, but the search found {evidence}. "
                    "Settle this before ASSESS: if the earlier work is real, the run must decide to reuse, replace or retire it."})
    elif status in EXISTS and not found:
        out.append({"severity": "conflict", "text": f"The answer says that {STATUS_TEXT[status]} exists, but the search found nothing ({evidence}). "
                    "The keywords, hints or search roots can be wrong. Correct SCOPE.yml and run check again."})
    elif status in (None, "unknown", "other"):
        out.append({"severity": "note", "text": f"The source status is not stated as one of the options. The evidence: {evidence}."})
    if (answers.get("consumers") or {}).get("choice") == "none_yet" and objs:
        out.append({"severity": "note", "text": f"The answer says no consumer exists, but {len(objs)} database objects name the seeds. "
                    "The ASSESS access history shows if anything reads them."})
    out += source_repo_checks(answers, status, scope, root, branches or {})
    qs = {q["id"]: q for q in questions}
    for qid, p in ((pf.get("prefill") or {}).get("proposals") or {}).items():
        got = (answers.get(qid) or {}).get("choice")
        if p.get("option") and got not in (None, "other", "unknown", p["option"]) and qid in qs:
            said = next((o["label"] for o in qs[qid]["options"] if o["key"] == got), got)
            out.append({"severity": "note", "text": f"{qs[qid]['header']}: the answer is \"{said}\", but the existing repository shows "
                        f"\"{p['label']}\" ({evidence_text(p)}). Check which one is true."})
    return out


def source_repo_checks(answers: dict, status: str | None, scope: dict | None, root, branches: dict) -> list[dict]:
    """The repository that holds an existing source must be a current repository of the scope, on its main branch."""
    if status not in EXISTS or scope is None:
        return []
    a = (answers.get("source_repo") or {}).get("answer")
    if not a:
        return [{"severity": "gap", "text": f"Question 1 says that a {STATUS_TEXT[status]} exists, but no repository is named. "
                 "Ask the follow-up of question 1 (preflight.py follow-up)."}]
    low = re.sub(r"\(recommended\)", "", a, flags=re.I).strip().lower()
    if low.startswith("not in a repository"):
        return []
    repos = scope.get("repositories") or []
    r = next((x for x in repos if x.get("name") and re.match(rf"(.*/)?{re.escape(x['name'].lower())}\b", low)), None)
    t = target_repo(scope) or {}
    if (t.get("name") and low.startswith(t["name"].lower())) or (r and root and same_path(r.get("path") or "", root)):
        return [{"severity": "conflict", "text": f"The answer to the follow-up names the target repository ({a.split()[0]}). The existing "
                 "source is a current repository. A repository is current or target, not both."}]
    if not r:
        return [{"severity": "gap", "text": f"The repository that holds the existing source ({a.split()[0]}) is not in repositories of "
                 "SCOPE.yml. Add it, so that ASSESS reads it."}]
    head, main_branch = branches.get(r["name"]) or ("", "")
    if head and main_branch and head != main_branch:
        return [{"severity": "note", "text": f"{r['name']} has the branch {head} checked out. ASSESS reads the checked-out branch as the "
                 f"current state, not {main_branch}. Check out the branch that you want ASSESS to read."}]
    return []


def verdict(nots, gaps) -> str:
    return "not_ready" if nots else "gaps" if gaps else "ready"


def readiness(pf: dict, answers: dict, conflicts: list[dict]) -> dict:
    """The verdict of each step (ready, gaps or not_ready) and why, from the checks of pf, the answers and the conflicts."""
    st = {c["id"]: c["status"] for c in pf["checks"]}
    title = {c["id"]: c["title"] for c in pf["checks"]}
    choice = {k: (v or {}).get("choice") for k, v in answers.items()}

    def failed(*ids):
        return [title[i] for i in ids if st.get(i) == "fail"]

    def gapped(*ids):
        return [title[i] for i in ids if st.get(i) == "warn"]

    def ids_with(prefix):
        return [i for i in st if i == prefix or i.startswith(prefix + ":")]
    db_ids, roles, source_ids = ids_with("db"), ids_with("role"), ids_with("sources")
    a_not = failed("python", "scope", "repositories", "target_repo", *roles)
    a_gap = failed("db_client", *db_ids) + gapped("scope", "repositories", "search_roots", "scope_gaps", "prior_work", *db_ids, *roles, *source_ids)
    a_gap += [f"{c['severity']}: {c['text'][:90]}" for c in conflicts if c["severity"] == "conflict"]
    if not choice.get("source_status"):
        a_gap.append("open answer: source_status")
    if choice.get("source_status") == "new" and st.get("samples") == "warn":
        a_gap.append("new source with no sample file")
    a_v = verdict(a_not, a_gap)
    r = {"ASSESS": (a_v, a_not + a_gap)}
    m_why = gapped("target")
    r["MAP"] = (verdict(a_v == "not_ready", a_v == "gaps" or m_why), a_not + a_gap + m_why)
    p_not = ["no target file"] if st.get("target") == "warn" else []
    p_gap = [f"open answer: {k}" for k in ("decision_owner", "landing_standards") if choice.get(k) in (None, "unknown", "unassigned", "open")]
    p_gap += ["open: target repository" for _ in gapped("target_repo")]
    p_gap += ["open: target infrastructure" for _ in gapped("target_infra") + failed("target_infra")]
    r["PLAN"] = (verdict(p_not or a_v == "not_ready", p_gap or a_v == "gaps"),
                 (["ASSESS is not ready"] if a_v == "not_ready" else []) + p_not + p_gap)
    g_not = gapped("workspace_git") + failed("git", "ticket")
    g_gap = p_gap + ["no ticket for the commits" for _ in gapped("ticket")]
    plan_not = r["PLAN"][0] == "not_ready"
    r["grill-me"] = (verdict(g_not or plan_not, g_gap), g_not + (["PLAN is not ready"] if plan_not else []) + g_gap)
    r["REPORT"] = (r["PLAN"][0], ["the same as PLAN"])
    return {k: {"verdict": v, "why": why} for k, (v, why) in r.items()}
