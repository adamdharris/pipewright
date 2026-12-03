#!/usr/bin/env python3
"""PREFLIGHT: check that a run can start, search for prior work, and record the answers of the person.

usage: preflight.py questions [<system> --workspace <dir>]
       preflight.py follow-up <system> --workspace <dir> --answer "<the answer to question 1>"
       preflight.py prefill <system> --workspace <dir> --repo <name or path>
       preflight.py check  <system> [--ticket <KEY-123>]
                           [--target-repo <path or url> [--target-ref <branch>] | --target-repo undecided|new:<org>/<name>]
                           [--target-infra <path or url>|none [--target-infra-ref <branch>]] [--clone] [--clone-root <dir>]
                           [--workspace <dir>] [--title "..."] [--keywords a,b] [--hints h1,h2]
                           [--repo <path>]... [--search-root <dir>]... [--connection <name> --databases D1,D2]
                           [--sample <file>]... [--skip-db]
       preflight.py report <system> [--target-repo <path> | --workspace <dir>] [--answers <file.json>] [--by "<name or role>"]

The run lives in its target repository: <repo>/.modernise/analysis/<system>. --target-repo <path> makes
that repository the workspace. While the target repository is not decided (undecided), or does not exist
yet (new:<org>/<name>), the run waits in a holding workspace: give it with --workspace.
--target-infra names the Terraform repository of the target, for example platform-terraform, or none.
A GitHub URL goes to <clone root>/<organisation>/<name>. The clone root is --clone-root, else the first
search root. Preflight clones a repository that is not there only with --clone.
--ticket is the ticket key of the plan (conventions.yml says whether one is required). The run branch of the
target repositories is then run_branch of conventions.yml, unless --target-ref or --target-infra-ref gives another.

check --repair [--yes] [--ticket <KEY-123>] [--target-infra <path or url>|none] [--base <branch>] [--create-base]
           fixes what has a mechanical fix in an existing SCOPE.yml: it moves the workspace (or the target
           repository) from repositories to target.repository, writes ticket and target.infrastructure from the
           arguments, clones a missing Terraform repository, and creates a missing run branch from --base
           (default main; --create-base first makes the base from the default branch). Without --yes it is a dry
           run: it prints the diff of SCOPE.yml and the git commands, and changes nothing. With --yes it applies
           them and runs the check. It keeps the comments of SCOPE.yml. It does not commit or push, and it does
           not answer a question, add a proposed repository, move a run folder or change the database role.

questions  prints the questions of preflight/questions.yml as JSON, one list for each pop-up. With a system,
           a question that prefill has a proposal for marks the proposed option (Recommended) and gives the evidence.
follow-up  prints the follow-up pop-up of question 1 when the answer says that the source exists (a proof of
           concept or a production pipeline): which repository holds it. The options are the repositories of the
           prior-work search, the best one first. Run check first.
prefill    reads the existing repository and proposes answers to the questions that its code shows: delivery,
           history, consumers and landing. It writes them to preflight.json. A person confirms each one. It never
           proposes an answer to question 1.
check      runs the checks that need no person: tools, workspace, scope, target repository, prior-work search,
           database access, source samples and the target file. If SCOPE.yml does not exist, it writes a draft
           from the arguments (--keywords is then required). It never changes an existing SCOPE.yml.
           Writes .modernise/analysis/<system>/data/preflight.json and preflight_queries.log, and adds the run
           to the run index (pipewright/runs.py).
report     records the answers word for word, compares the source status answer with the prior-work
           search, and writes .modernise/analysis/<system>/PREFLIGHT.md with a verdict for each step.
           A question with no answer becomes an open item. Run check first.
           With no --answers, it uses the answers of the last report again.

The answers file is a JSON object: question id -> the answer as the person gave it.
The database statements are metadata reads only (pipewright/readonly.py). They go through the database session
(pipewright/session.py), and the log is preflight_queries.log.

This script is the command line and the adapters: files of the run (pipewright/run.py), git, the prior-work search,
the samples and the database session. What the facts mean (the checks, the pop-ups, the conflicts, the verdict
of each step and the SCOPE.yml edits) is in pipewright/preflight.py, with no file, database or network access.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    raise SystemExit("FAIL: PyYAML is not installed. Run: python -m pip install pyyaml")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import conventions, packs  # noqa: E402
from pipewright.core import (COMMENT_RE, DEFAULT_EXCLUDES, PLUGIN_ROOT, Relevance, Workspace, clone_path,  # noqa: E402
                        csv_opt, github_repo, is_secret_file, mask, opt, opts, read_json,
                        run_branch, same_path, target_infra, target_repo, workspace_from_args)
from pipewright.run import Run, TARGET  # noqa: E402
from pipewright.gitread import git, git_run  # noqa: E402
from pipewright import runs, scopeedit  # noqa: E402
from pipewright import preflight as pre  # noqa: E402
from pipewright.preflight import (INFRA_COMMENT, REPO_COMMENT, STATUS_ALIASES, TICKET_COMMENT, chk, choice_of,  # noqa: E402,F401
                             evidence_text, has_code, pick_samples, popups, proposals, readiness, ticket_check)

QUESTIONS_FILE = PLUGIN_ROOT / "preflight" / "questions.yml"
SCOPE_FLAGS = ("--title", "--keywords", "--hints", "--repo", "--search-root", "--connection", "--databases", "--ticket",
               "--target-repo", "--target-ref", "--target-style", "--target-infra", "--target-infra-ref")
SKIP_DIRS = {".git", "node_modules", "target", "dbt_packages", ".venv", "venv", "__pycache__", "logs", ".modernise",
             ".publish", ".pytest_cache", ".mypy_cache", ".tox", ".idea", ".vs", "site-packages"}
CODE_EXT = {".sql", ".py", ".yml", ".yaml", ".ipynb", ".tf", ".tfvars", ".hcl", ".toml", ".sh", ".ps1", ".js", ".ts",
            ".java", ".cs", ".scala"}
DOC_EXT = {".md", ".txt", ".rst"}
DATA_EXT = {".xml", ".json", ".jsonl", ".csv", ".tsv", ".parquet", ".avro", ".xlsx", ".zip", ".gz"}
ROLE_ORDER = {"infra": 0, "code": 1, "doc": 2}
LABEL = {"ok": "OK", "warn": "Gap", "fail": "Fail"}
VERDICT = {"ready": "Ready", "gaps": "Ready with gaps", "not_ready": "Not ready"}


# ---------------------------------------------------------------- small helpers


def norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def under(path: str, roots: list[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("\\/") + os.sep) for r in roots)


def load_questions() -> list[dict]:
    return packs.load("preflight/questions.yml")["questions"]


def load_follow_ups() -> list[dict]:
    return packs.load("preflight/questions.yml").get("follow_ups") or []


def repo_facts(path, refs=()) -> dict:
    """The facts of a repository that the checks of pipewright/preflight.py read: the folder, git, the refs, the branch, the files."""
    p = Path(str(path))
    if not p.is_dir():
        return {"exists": False}
    if not git(p, "rev-parse", "--git-dir"):
        return {"exists": True, "git": False}
    return {"exists": True, "git": True, "head": git(p, "branch", "--show-current"),
            "refs": {r: bool(git(p, "rev-parse", "--verify", "--quiet", r) or git(p, "rev-parse", "--verify", "--quiet", f"origin/{r}"))
                     for r in refs if r},
            "files": git(p, "ls-files").splitlines(), "dbt_project": (p / "dbt_project.yml").is_file()}


def target_text(ws: Workspace) -> str:
    rn = Run(ws)
    return rn.read_text(TARGET) if rn.target_file.exists() else ""


def candidates(pf: dict, ws: Workspace, scope: dict) -> list[dict]:
    """The repositories that can hold an existing source, the best first (pipewright/preflight.py candidates)."""
    return pre.candidates(pf.get("prior_work") or {}, target_text(ws), scope, ws.root)


def follow_up_popup(pf: dict, ws: Workspace, scope: dict, answer: str | None) -> dict:
    """The follow-up of question 1: asked only when the answer says that the source exists."""
    return pre.follow_up(load_questions(), load_follow_ups(), answer, candidates(pf, ws, scope))


# ---------------------------------------------------------------- prefill: proposals from the existing repository


def code_lines(root: Path, rel_fn=None):
    """(relative path, line number, line) of each code line that is not a comment, in the working tree of a repository.

    With rel_fn (a Relevance), only the files that name a seed keyword in their path or their text: a script of the
    repository that is about something else (for example a Jira tool) must not give a proposal.
    """
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            p = Path(dirpath) / fn
            rel = p.relative_to(root).as_posix()
            if p.suffix.lower() not in CODE_EXT or is_secret_file(rel):
                continue
            try:
                if p.stat().st_size > 2_000_000:
                    continue
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if rel_fn and not (rel_fn(rel) or rel_fn(text)):
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if line.strip() and not COMMENT_RE.match(line):
                    yield rel, i, line


def prefill_repo(repo: Path, name: str, keywords: list[str] | None = None) -> dict:
    """Proposals for the questions that the code of the existing repository shows. The person confirms each one.
    With keywords, only the files that name a seed keyword count."""
    return pre.prefill_proposals(code_lines(repo, Relevance(keywords) if keywords else None), load_questions(), name)


def prefill(ws: Workspace, argv: list[str]) -> int:
    rn = Run(ws)
    pf = rn.read("preflight.json")
    if not pf:
        raise SystemExit("preflight.json not found: run 'preflight.py check' first")
    v = opt(argv, "--repo")
    if not v:
        raise SystemExit("Give the existing repository with --repo <name or path>: the answer to the follow-up of question 1.")
    scope = rn.require_scope()
    entry = next((r for r in scope["repositories"] if r.get("name") == v), None)
    path = Path(entry["path"]) if entry else Path(v)
    if not path.is_dir():
        raise SystemExit(f"{v}: not a repository of SCOPE.yml, and not a folder")
    name = entry["name"] if entry else path.name
    proposals = prefill_repo(path, name, scope["seeds"]["keywords"])
    pf["prefill"] = {"repo": name, "path": path.resolve().as_posix(), "branch": git(path, "branch", "--show-current") or None,
                     "at": dt.datetime.now().isoformat(timespec="seconds"), "proposals": proposals}
    rn.write("preflight.json", pf)
    print(json.dumps(pf["prefill"], indent=1, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- target repository and workspace


def cli_ticket(argv: list[str]) -> str | None:
    t = opt(argv, "--ticket")
    return t.strip().upper() if t else None


def clone_root(argv: list[str]) -> Path | None:
    r = opt(argv, "--clone-root") or next(iter(opts(argv, "--search-root")), None)
    return Path(r) if r else None


def repo_entry(v: str, argv: list[str], ref: str | None, style: str) -> dict:
    """A target repository from a path or a GitHub URL. A URL goes to <clone root>/<organisation>/<name>."""
    if github_repo(v):
        root = clone_root(argv)
        if root is None:
            raise SystemExit(f"{v} is a URL. Give --clone-root or --search-root: the folder that holds a folder for each organisation.")
        path, url = clone_path(v, root).resolve(), v
    else:
        path = Path(v).resolve()
        url = git(path, "remote", "get-url", "origin") if path.is_dir() else ""
    t = {"style": style, "name": path.name, **({"url": url} if url else {}), "path": path.as_posix()}
    ref = ref or (git(path, "branch", "--show-current") if path.is_dir() else None)
    if ref:
        t["ref"] = ref
    return t


def cli_target(argv: list[str]) -> dict | None:
    """target.repository from --target-repo: a path, a GitHub URL, "undecided", or "new:<org>/<name>"."""
    v = opt(argv, "--target-repo")
    if not v:
        return None
    if v == "undecided":
        return {"status": "undecided"}
    if v.startswith("new:"):
        org, _, name = v[4:].partition("/")
        if not org or not name:
            raise SystemExit("Give a new target repository as new:<org>/<name>, for example new:example-org/legislation-dbt")
        return {"status": "to_create", "name": name, "org": org}
    ref = opt(argv, "--target-ref") or run_branch(cli_ticket(argv), argv[0] if argv else "")
    return repo_entry(v, argv, ref, opt(argv, "--target-style") or "dbt")


def cli_infra(argv: list[str]) -> dict | None:
    """target.infrastructure from --target-infra: a path, a GitHub URL, or "none"."""
    v = opt(argv, "--target-infra")
    if not v:
        return None
    if v == "none":
        return {"status": "none"}
    ref = opt(argv, "--target-infra-ref") or run_branch(cli_ticket(argv), argv[0] if argv else "")
    return repo_entry(v, argv, ref, "terraform")


def clone(t: dict) -> str | None:
    """Clone a target repository that is not on disk, into its path. The error, or None. Only with --clone."""
    p = Path(t["path"])
    p.parent.mkdir(parents=True, exist_ok=True)
    print(f"cloning {t['url']} into {p} ...")
    try:
        r = subprocess.run(["git", "clone", "--quiet", t["url"], str(p)], capture_output=True, encoding="utf-8", errors="replace", timeout=900)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{type(e).__name__}: {e}"
    return None if r.returncode == 0 else (r.stderr or "").strip()[:300] or f"exit {r.returncode}"


def preflight_workspace(argv: list[str]) -> Workspace:
    """The workspace of the run: the target repository, or the holding workspace that --workspace names."""
    system, ws_opt, t = argv[0] if argv else "", opt(argv, "--workspace"), cli_target(argv)
    if t and t.get("path"):
        if ws_opt and not same_path(ws_opt, t["path"]):
            raise SystemExit(f"--workspace {ws_opt} is not the target repository {t['path']}. The run lives in its target repository. "
                             "Give only --target-repo.")
        if not Path(t["path"]).is_dir():
            if not ("--clone" in argv and t.get("url")):
                raise SystemExit(f"The target repository is not at {t['path']}. "
                                 + (f"Run again with --clone to clone {t['url']} there." if t.get("url") else "Clone it there, or give its path."))
            err = clone(t)
            if err:
                raise SystemExit(f"git clone {t['url']} failed: {mask(err)}")
        ws_opt = t["path"]
    elif t and not ws_opt:
        raise SystemExit("The target repository is not there yet, so the run waits in a holding workspace. Give it with --workspace, "
                         "for example <search root>/database-modernisation-workspace.")
    return workspace_from_args([system] + (["--workspace", ws_opt] if ws_opt else []))


def clone_infra(scope: dict, argv: list[str]) -> str | None:
    """With --clone, clone the Terraform repository if it is not there. It runs before the checks, so that they see the clone."""
    t = target_infra(scope) or {}
    if "--clone" in argv and t.get("url") and t.get("path") and not Path(t["path"]).is_dir():
        return clone(t)
    return None


# ---------------------------------------------------------------- scope


def cli_scope(system: str, argv: list[str]) -> dict:
    keywords = csv_opt(argv, "--keywords")
    if not keywords:
        raise SystemExit("No SCOPE.yml and no --keywords. Give the whole-word keywords that name the source, for example --keywords legislation,bill")
    target = cli_target(argv)
    repos = []
    for p in opts(argv, "--repo"):
        path = Path(p).resolve()
        if target and target.get("path") and same_path(path, target["path"]):
            print(f"--repo {path.name} is the target repository, so it is not a current repository.")
            continue
        repos.append({"name": path.name, "path": path.as_posix(), "role_hint": "named at preflight: confirm the role"})
    dbs = []
    if connection := opt(argv, "--connection"):
        dbs.append({"connection": connection, "engine": "snowflake", "databases": csv_opt(argv, "--databases"),
                    "schemas": [], "account_level": True, "role_keywords": [k.upper() for k in keywords]})
    infra = cli_infra(argv)
    return {"system": system, "title": opt(argv, "--title") or system, **({"ticket": cli_ticket(argv)} if cli_ticket(argv) else {}),
            "seeds": {"keywords": keywords, "hints": csv_opt(argv, "--hints")},
            "source": {"samples": []}, "repositories": repos, "databases": dbs,
            "search_roots": [Path(r).resolve().as_posix() for r in opts(argv, "--search-root")],
            "exclude_paths": list(DEFAULT_EXCLUDES),
            "target": {"file": "TARGET.yml", **({"repository": target} if target else {}), **({"infrastructure": infra} if infra else {})}}


def q(v) -> str:
    return json.dumps(v, ensure_ascii=False)          # a JSON string is a valid YAML scalar


def scope_text(scope: dict, proposals: list[dict]) -> str:
    """The draft SCOPE.yml, in the commented form that people edit."""
    s = scope
    L = ["# Scope for one modernisation run. The plugin reads only this file to know the system.",
         f"# Drafted by the preflight on {dt.date.today().isoformat()}. Check every value before ASSESS.",
         f"system: {s['system']}", f"title: {q(s['title'])}",
         f"# {TICKET_COMMENT}", f"ticket: {s['ticket']}" if s.get("ticket") else "# ticket: ABC-123", "",
         "seeds:", "  # Whole-token keywords that mark a file, object or line as relevant.",
         "  # Discovery then follows names that relevant code refers to.",
         f"  keywords: [{', '.join(s['seeds']['keywords'])}]",
         "  # Literal text that names the source, for example a host name. The preflight searches for it.",
         f"  hints: [{', '.join(q(h) for h in s['seeds'].get('hints', []))}]", "",
         "source:", "  # Sample files of the source. The preflight records their format.",
         f"  samples: [{', '.join(q(x) for x in s['source'].get('samples', []))}]", ""]
    if s["repositories"]:
        L.append("repositories:")
        for r in s["repositories"]:
            L += [f"  - name: {r['name']}", f"    path: {r['path']}", f"    role_hint: {q(r['role_hint'])}"]
    else:
        L.append("repositories: []")
    if proposals:
        how = "remove the # in front of its lines" + (", and replace [] above with the entries." if not s["repositories"] else ".")
        L += ["  # Proposed by the preflight: these repositories name the seeds in code or infrastructure.", f"  # To add one, {how}"]
        for g in proposals:
            hint = f"found by preflight: {g['files']['code']} code and {g['files']['infra']} infrastructure files. Confirm the role."
            L += [f"  # - name: {g['name'].split('/')[-1]}", f"  #   path: {Path(g['path']).as_posix()}", f"  #   role_hint: {q(hint)}"]
    L.append("")
    if s["databases"]:
        L.append("databases:")
        for d in s["databases"]:
            L += [f"  - connection: {d['connection']}", f"    engine: {d.get('engine', 'snowflake')}",
                  f"    databases: [{', '.join(d.get('databases', []))}]", "    schemas: []",
                  "    # role: ACCOUNT_VIEWER_ROLE    # the read-only assessment role",
                  f"    account_level: {str(d.get('account_level', True)).lower()}",
                  f"    role_keywords: [{', '.join(d.get('role_keywords', []))}]",
                  "    # The other roles of the pipeline, for example a loader role. write-access-outside-pipeline-roles does not report them.",
                  *([f"    pipeline_roles: [{', '.join(str(r) for r in d['pipeline_roles'])}]"] if d.get("pipeline_roles")
                    else ["    # pipeline_roles: [RAW_LOADER_ROLE]    # or {role: RAW_LOADER_ROLE, why: the only writer on RAW_DB}"])]
    else:
        L.append("databases: []")
    L += ["", "# Folders searched for prior work and for objects that no scoped repo explains (reverse lookup).",
          f"search_roots: [{', '.join(s.get('search_roots', []))}]", "",
          f"exclude_paths: [{', '.join(s.get('exclude_paths', DEFAULT_EXCLUDES))}]", "",
          "target:", f"  file: {(s.get('target') or {}).get('file', 'TARGET.yml')}", *(f"  # {c}" for c in REPO_COMMENT)]
    t = target_repo(s)
    if t:
        L += ["  repository:"] + [f"    {k}: {q(v) if k == 'url' else v}" for k, v in t.items()]
    else:
        L += ["  # repository: {name: <name>, path: <path>, ref: <branch>}, or {status: undecided}"]
    L += [f"  # {c}" for c in INFRA_COMMENT]
    i = target_infra(s)
    if i:
        L += ["  infrastructure:"] + [f"    {k}: {q(v) if k == 'url' else v}" for k, v in i.items()]
    else:
        L += ["  # infrastructure: {style: terraform, name: <name>, url: <url>, path: <path>, ref: <branch>}, or {status: none}"]
    L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------- checks that need no person


def tool_facts(scope: dict) -> dict:
    """The tools of this computer, for pipewright/preflight.py tool_checks."""
    from pipewright.targetview import load_hcl2   # MAP reads the .tf files of the target components with it
    hcl2 = load_hcl2()
    clients = []
    if scope["databases"]:
        from pipewright import session                # imported here: it is needed only when a database is in scope
        clients = [(cfg.get("connection"), *session.client_for(cfg)) for cfg in scope["databases"]]
    v = sys.version_info
    return {"python": (v.major, v.minor, v.micro), "git": shutil.which("git"),
            "hcl2": getattr(hcl2, "__version__", "?") if hcl2 else None, "clients": clients}


def tool_checks(scope: dict) -> list[dict]:
    return pre.tool_checks(scope, tool_facts(scope))



def file_role(rel: str, ext: str, infra_re: re.Pattern | None = None) -> str:
    """doc, infra or code. infra_re: the infrastructure folders of conventions.yml."""
    if ext in DOC_EXT:
        return "doc"
    if ext in (".tf", ".tfvars", ".hcl") or (infra_re or conventions.load().infra_re).search(rel):
        return "infra"
    return "code"


def search_prior_work(scope: dict, skip: list[Path]) -> dict:
    """Search the search roots and the scoped repositories for the seeds. Group the hits by repository.

    Code and documents are searched by content. Data files are matched by their path only.
    A git worktree is skipped: it is the same repository as its main checkout.
    """
    keywords, hints = scope["seeds"]["keywords"], [h.lower() for h in scope["seeds"].get("hints", []) if h]
    rel = Relevance(keywords)
    infra_re = conventions.load(scope).infra_re
    roots = [os.path.abspath(r) for r in scope.get("search_roots", []) if Path(r).is_dir()]
    scoped = [norm(r["path"]) for r in scope["repositories"] if Path(r["path"]).is_dir()]
    roots += [os.path.abspath(r["path"]) for r in scope["repositories"] if Path(r["path"]).is_dir() and not under(norm(r["path"]), [norm(x) for x in roots])]
    skip_n = [norm(p) for p in skip]
    groups: dict[str, dict] = {}
    data_files: list[dict] = []
    worktrees: set[str] = set()
    files_read = 0

    def match(text: str) -> str | None:
        term = rel.find(text)
        if term or not hints:
            return term
        low = text.lower()
        return next((h for h in hints if h in low), None)

    for root in roots:
        group_of: dict[str, tuple[str, bool]] = {}
        for dirpath, dirnames, filenames in os.walk(root):
            if os.path.isdir(os.path.join(dirpath, ".git")):
                g = (dirpath, True)
            else:
                parent = os.path.dirname(dirpath)
                pg = group_of.get(parent)
                g = pg if pg and pg[1] else (root, False) if dirpath == root else (dirpath, False) if parent == root else pg or (root, False)
            group_of[dirpath] = g
            keep = []
            for n in dirnames:
                p = os.path.join(dirpath, n)
                if n in SKIP_DIRS or under(norm(p), skip_n):
                    continue
                if os.path.isfile(os.path.join(p, ".git")):
                    worktrees.add(p)
                    continue
                keep.append(n)
            dirnames[:] = keep
            gpath, is_git = g
            for fn in filenames:
                f = os.path.join(dirpath, fn)
                relpath = os.path.relpath(f, gpath).replace("\\", "/")
                ext = os.path.splitext(fn)[1].lower()
                if is_secret_file(relpath):
                    continue
                hit = None
                if ext in DATA_EXT:
                    if match(relpath):
                        hit = {"role": "data", "path": relpath}
                        data_files.append({"path": Path(f).as_posix(), "group": gpath})
                elif ext in CODE_EXT or ext in DOC_EXT:
                    try:
                        if os.path.getsize(f) > 2_000_000:
                            continue
                        with open(f, encoding="utf-8", errors="replace") as fh:
                            text = fh.read()
                    except OSError:
                        continue
                    files_read += 1
                    term = match(text)
                    if not term:
                        continue
                    lines = [(i, l) for i, l in enumerate(text.splitlines(), 1) if match(l)]
                    code = [x for x in lines if not COMMENT_RE.match(x[1])]
                    ln, line = (code or lines or [(0, "")])[0]
                    hit = {"role": file_role(relpath, ext, infra_re), "path": relpath, "line": ln, "excerpt": mask(line, 160), "term": term}
                if not hit:
                    continue
                grp = groups.setdefault(gpath, {"name": os.path.relpath(gpath, root).replace("\\", "/") if gpath != root else os.path.basename(root),
                                                "path": gpath, "git": is_git, "in_scope": norm(gpath) in scoped,
                                                "files": {"code": 0, "infra": 0, "doc": 0, "data": 0}, "locations": []})
                grp["files"][hit["role"]] += 1
                if len(grp["locations"]) < 60:
                    grp["locations"].append(hit)
    for g in groups.values():
        g["locations"] = sorted(g["locations"], key=lambda h: ROLE_ORDER.get(h["role"], 3))[:8]
        if g["git"]:
            g["branch"] = git(Path(g["path"]), "rev-parse", "--abbrev-ref", "HEAD")
            g["last_commit"] = git(Path(g["path"]), "log", "-1", "--format=%cs")
    ordered = sorted(groups.values(), key=lambda g: (-(g["files"]["code"] + g["files"]["infra"]), -g["files"]["doc"], g["name"]))
    return {"searched": bool(roots), "roots": roots, "terms": {"keywords": keywords, "hints": hints}, "files_read": files_read,
            "groups": ordered, "data_files": data_files[:50], "data_files_total": len(data_files),
            "worktrees_skipped": sorted(os.path.basename(w) for w in worktrees)}


def role_check(conn: str, role: str, db) -> dict:
    """A role with write or ownership grants can change pipeline objects (pipewright/preflight.py). db: the database session."""
    rows, err = db.query(pre.role_statement(role))
    return pre.role_check(conn, role, rows, err, db.notes)


def db_probe(cfg: dict, keywords: list[str], logfile: Path, connect) -> dict:
    """What one database session answers to the preflight: its context, the grants of its role, its sources and the searches.

    The statements go through the session (pipewright/session.py): metadata only, logged in logfile.
    """
    from pipewright import sources
    from pipewright.roles import RoleRefused
    try:
        sess = connect(cfg, logfile)                      # the role check of the session reads the context
    except RoleRefused as e:
        return {"refused": str(e)}
    except (Exception, SystemExit) as e:
        return {"error": " ".join(str(e).split())[:300]}
    if sess.context is None:
        return {"context": None}
    grants = sess.query(pre.role_statement(pre.session_role(sess.context)))
    notes = list(sess.notes)
    return {"context": sess.context, "grants": grants, "notes": notes, "sources": sources.probe(sess, cfg.get("databases", [])),
            "searches": [(kind, sql, *sess.query(sql)) for kind, sql in pre.database_statements(keywords)]}


def db_checks(scope: dict, logfile: Path, connect=None) -> tuple[list[dict], list[dict]]:
    """Test each connection, then search the account for objects that name the seeds. Metadata only.

    connect(cfg, logfile) opens the database session: session.open, unless a test gives its own.
    """
    from pipewright import session                # imported here: it is needed only when a database is in scope
    connect = connect or session.open
    return pre.database_checks(scope, [db_probe(cfg, scope["seeds"]["keywords"], logfile, connect) for cfg in scope["databases"]])


def profile_sample(path: Path) -> dict:
    """Record the format of one sample file from its first 64 KB. The file is not parsed."""
    p = {"path": path.as_posix(), "exists": path.is_file()}
    if not p["exists"]:
        return p
    with path.open("rb") as f:
        head = f.read(65536)
    p["bytes"] = path.stat().st_size
    ext = path.suffix.lower()
    if head.startswith(b"PAR1"):
        p["format"] = "parquet"
        return p
    if head.startswith(b"PK"):
        p["format"] = "zip"
        return p
    if head.startswith(b"\x1f\x8b"):
        p["format"] = "gzip"
        return p
    if head.startswith(b"\xef\xbb\xbf"):
        enc, head = "utf-8 with BOM", head[3:]
    elif head.startswith((b"\xff\xfe", b"\xfe\xff")):
        p.update(encoding="utf-16", format=ext.lstrip(".") or "unknown")
        return p
    else:
        try:
            head.decode("utf-8")
            enc = "utf-8"
        except UnicodeDecodeError as e:
            enc = "utf-8" if e.start > len(head) - 4 else "not utf-8"
    p["encoding"] = enc
    text = head.decode("utf-8", errors="replace")
    body = text.lstrip()
    if ext == ".xml" or body.startswith("<"):
        p["format"] = "xml"
        clean = re.sub(r"(?s)<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^>]*>", "", text)
        m = re.search(r"<([A-Za-z_][\w.:-]*)([^>]*)>", clean)
        if m:
            p["root"] = m.group(1)
            ns = re.search(r'xmlns(?::\w+)?\s*=\s*"([^"]*)"', m.group(2))
            p["namespace"] = ns.group(1) if ns else None
    elif body.startswith(("{", "[")):
        p["format"] = "jsonl" if ext == ".jsonl" else "json"
        p["top"] = "object" if body.startswith("{") else "array"
    elif ext in (".csv", ".tsv"):
        first = text.splitlines()[0] if text else ""
        sep = "\t" if ext == ".tsv" else ","
        p.update(format=ext.lstrip("."), columns=len(first.split(sep)), header=mask(first, 200))
    else:
        p["format"] = ext.lstrip(".") or "unknown"
    return p


def check(ws, argv: list[str]) -> int:
    if "--repair" in argv:
        return repair(ws, argv)
    rn = Run(ws)
    scope_file = ws.dir / "SCOPE.yml"
    drafted = not scope_file.exists()
    if drafted:
        scope = cli_scope(ws.system, argv)
    else:
        scope = rn.scope
        scope["seeds"]["hints"] = scope["seeds"].get("hints") or []
        scope["source"] = scope.get("source") or {}
        scope["source"]["samples"] = scope["source"].get("samples") or []
        if any(f in argv for f in SCOPE_FLAGS):
            print("SCOPE.yml exists: the scope arguments are not used. Edit SCOPE.yml to change the scope.")
    clone_error = clone_infra(scope, argv)
    t, i = target_repo(scope) or {}, target_infra(scope) or {}
    facts = {"root": ws.root, "system": ws.system, "tools": tool_facts(scope), "workspace_top": git(ws.root, "rev-parse", "--show-toplevel"),
             "repositories": [repo_facts(r["path"], r.get("branches", [])) for r in scope["repositories"]],
             "search_roots": [r for r in scope.get("search_roots", []) if Path(r).is_dir()],
             "target": repo_facts(t["path"], [t.get("ref")]) if t.get("path") and t.get("status") not in pre.HOLDING else None,
             "infra": repo_facts(i["path"], [i.get("ref")]) if i.get("path") and i.get("status") != "none" else None,
             "clone_error": clone_error,
             "db_skipped": "--skip-db" in argv}
    print("searching for prior work ...")
    pw = facts["prior_work"] = search_prior_work(scope, [ws.root, PLUGIN_ROOT])
    if not facts["db_skipped"] and scope["databases"]:
        print("testing the database connections ...")
        log, keywords = ws.path("preflight_queries.log"), scope["seeds"]["keywords"]
        from pipewright import session                # imported here: it is needed only when a database is in scope
        facts["databases"] = [db_probe(cfg, keywords, log, session.open) for cfg in scope["databases"]]
    paths = [*scope["source"].get("samples", []), *opts(argv, "--sample")]
    samples = [profile_sample(Path(p)) for p in dict.fromkeys(paths)]
    samples += [profile_sample(Path(d)) for d in pick_samples(pw["data_files"], max(0, 5 - len(samples)))]
    tfile = ws.target_file(scope)
    facts.update(samples=samples, target_file=tfile.name, target_exists=tfile.exists())
    checks, conns = pre.checks(scope, drafted, facts)
    if drafted:
        rn.write_text("SCOPE.yml", scope_text(scope, proposals(pw)))
        print(f"wrote a draft scope: {scope_file}")
    old = rn.read("preflight.json")
    out = {"system": ws.system, "title": scope.get("title", ws.system), "checked_at": dt.datetime.now().isoformat(timespec="seconds"),
           "workspace": str(ws.root), "scope_drafted": drafted, "has_databases": bool(scope["databases"]),
           "db_skipped": "--skip-db" in argv, "checks": checks, "prior_work": pw, "database": conns, "samples": samples}
    for k in ("answers", "conflicts", "readiness"):          # a new check keeps the answers of an earlier report
        if k in old:
            out[k] = old[k]
    rn.write("preflight.json", out)
    runs.register(ws.system, ws.dir)                          # the other runs, and compare_runs.py, find this run
    for c in checks:
        print(f"  {LABEL[c['status']]:<5} {c['title']}: {c['found'][:150]}")
    print(f"wrote {ws.file('preflight.json')}. Next: ask the questions, then run 'preflight.py report'.")
    return 0


# ---------------------------------------------------------------- repair


def has_branch(p: Path, b: str) -> str | None:
    """The ref of branch b in the repository: the local branch, else the remote one, else None."""
    for ref in (f"refs/heads/{b}", f"refs/remotes/origin/{b}"):
        if git(p, "rev-parse", "--verify", "--quiet", ref):
            return ref.removeprefix("refs/heads/").removeprefix("refs/remotes/")
    return None


def default_branch(p: Path) -> str:
    return git(p, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").removeprefix("origin/") or "main"


def branch_action(t: dict, base: str, create_base: bool) -> tuple[str, object] | None:
    """Create the run branch of a target repository from base, without a checkout. None when the branch is there."""
    p, ref = Path(t["path"]), t["ref"]
    if p.is_dir() and has_branch(p, ref):
        return None
    make_base = create_base and not (p.is_dir() and has_branch(p, base))
    what = (f"git -C \"{p}\" branch {base} <default branch>; " if make_base else "") + f"git -C \"{p}\" branch --no-track {ref} {base}"

    def run() -> str | None:
        if has_branch(p, ref):
            return None
        start = has_branch(p, base)
        if not start:
            if not create_base:
                return f"{t['name']}: the base branch {base} is not there. Give --create-base, or another --base."
            r = git_run(p, "branch", base, default_branch(p))
            if not r.ok:
                return r.error
            start = base
        r = git_run(p, "branch", "--no-track", ref, start)
        return None if r.ok else r.error
    return what, run


def repair_plan(ws: Workspace, text: str, argv: list[str]) -> tuple[str, list[tuple[str, object]], list[str]]:
    """The repaired SCOPE.yml text (pipewright/preflight.py repair_scope), the actions (what, run), and the notes for the person.
    It changes nothing."""
    scope = yaml.safe_load(text) or {}
    v = opt(argv, "--target-infra")
    roots = [] if (opt(argv, "--clone-root") or opt(argv, "--search-root")) else ["--clone-root", *(scope.get("search_roots") or [])[:1]]
    try:
        new, target, infra, notes = pre.repair_scope(
            text, ws.root, ws.system, ticket=cli_ticket(argv), target_ref=opt(argv, "--target-ref"), target_style=opt(argv, "--target-style"),
            root_git={"branch": git(ws.root, "branch", "--show-current"), "url": git(ws.root, "remote", "get-url", "origin")},
            infra=v, infra_ref=opt(argv, "--target-infra-ref"),
            infra_entry=lambda ref: repo_entry(v, argv + roots if len(roots) == 2 else argv, ref, "terraform"))
    except pre.RepairError as e:
        raise SystemExit(str(e))
    actions = []
    if infra and infra.get("url") and infra.get("path") and not Path(infra["path"]).is_dir():
        actions.append((f"git clone {infra['url']} \"{infra['path']}\"", lambda t=infra: clone(t)))
    base = opt(argv, "--base") or "main"
    for t in (target, infra):
        if t and t.get("path") and t.get("ref"):
            a = branch_action(t, base, "--create-base" in argv)
            if a:
                actions.append(a)
    return new, actions, notes


def repair(ws: Workspace, argv: list[str]) -> int:
    rn = Run(ws)
    f = ws.dir / "SCOPE.yml"
    if not f.exists():
        print(f"No {f}: nothing to repair. Run check without --repair, and it drafts one.")
        return 1
    text = rn.read_text("SCOPE.yml")
    try:
        new, actions, notes = repair_plan(ws, text, argv)
    except scopeedit.EditError as e:
        raise SystemExit(f"SCOPE.yml has a form that the repair does not know: {e}")
    apply = "--yes" in argv
    diff = list(difflib.unified_diff(text.splitlines(keepends=True), new.splitlines(keepends=True), "SCOPE.yml", "SCOPE.yml (repaired)"))
    print("".join(diff) if diff else "SCOPE.yml: no change.")
    for what, _ in actions:
        print(f"{'run' if apply else 'would run'}: {what}")
    for n in notes:
        print(f"note: {n}")
    if not diff and not actions:
        print("Nothing to repair.")
        return 0
    if not apply:
        print("Dry run: nothing changed. Run again with --yes to apply.")
        return 0
    if diff:
        rn.write_text("SCOPE.yml", new)
        print(f"wrote {f}")
    for what, run in actions:
        err = run()
        if err:
            print(f"FAIL: {what}: {mask(err)}")
            return 1
    print("repaired. Running the check ...")
    keep = [a for a in ("--skip-db", "--clone") if a in argv]
    return check(ws, [ws.system, "--workspace", str(ws.root), *keep])


# ---------------------------------------------------------------- answers, cross-check and readiness


def cross_check(answers: dict, pf: dict, scope: dict | None = None, ws: Workspace | None = None) -> list[dict]:
    """Compare the answers with the evidence (pipewright/preflight.py cross_check). A conflict is for the person to settle."""
    branches = {}                                           # the checked-out and default branch of each repository of the scope
    for r in (scope or {}).get("repositories") or []:
        p = Path(r["path"]) if r.get("path") else None
        if r.get("name") and r["name"] not in branches and p and p.is_dir():
            branches[r["name"]] = (git(p, "branch", "--show-current"), default_branch(p))
    return pre.cross_check(answers, pf, load_questions(), scope, ws.root if ws else None, branches)


def render(pf: dict, questions: list[dict]) -> str:
    ans, pw, rd = pf["answers"], pf["prior_work"], pf["readiness"]
    st = ans["items"].get("source_status") or {}
    code = [g for g in pw["groups"] if has_code(g)]
    objs = [dict(o, connection=c["connection"]) for c in pf.get("database", []) for o in c["objects"]]
    L = [f"# Preflight: {pf['title']}", "",
         "For: the people who start a modernisation run, and the agent that runs it. ASSESS, PLAN and grill-me read the answers.", "",
         "| Item | Value |", "|---|---|", f"| System | `{pf['system']}` |", f"| Checked | {pf['checked_at'][:16].replace('T', ' ')} |",
         f"| Answers by | {ans.get('by') or 'not stated'}, {ans['at'][:10]} |",
         f"| Source status | {' '.join((st.get('answer') or 'open item').split())[:120]} |",
         f"| Prior work found | {len(code)} folders with code or infrastructure, {len(objs)} database objects |",
         *(f"| {title} | {next((c['found'] for c in pf['checks'] if c['id'] == cid), 'not checked')} |"
           for cid, title in (("ticket", "Ticket"), ("target_repo", "Target repository"), ("target_infra", "Target infrastructure"))),
         "| Verdict | " + ", ".join(f"{k}: {VERDICT[v['verdict']]}" for k, v in rd.items()) + " |", ""]
    L += ["## Answers", "", "The answers are word for word. An open item needs an answer from a person.", ""]
    props = (pf.get("prefill") or {}).get("proposals") or {}
    for i, qn in enumerate(questions, 1):
        a = ans["items"].get(qn["id"]) or {}
        L += [f"### {i}. {qn['header']}", "", f"**{qn['question']}**", ""]
        if a.get("answer"):
            L += ["> " + line if line else ">" for line in a["answer"].splitlines()]
        else:
            L.append("**Open item:** nobody answered this question. A person must answer it before the steps that need it.")
        if props.get(qn["id"]):
            p = props[qn["id"]]
            L += ["", f"Evidence in the existing repository: {p['text']} ({evidence_text(p)})."]
        for fu in (x for x in load_follow_ups() if x["after"] == qn["id"]):
            f = ans["items"].get(fu["id"]) or {}
            L += ["", f"**{fu['header']}: {fu['question']}**", ""]
            if f.get("answer"):
                L += ["> " + line if line else ">" for line in f["answer"].splitlines()]
            elif STATUS_ALIASES.get(a.get("choice"), a.get("choice")) in fu["when"]:
                L.append("**Open item:** the follow-up is not answered.")
            else:
                L.append("Not asked: the answer does not say that the source exists.")
        L += ["", f"Why it matters: {qn['why']}", ""]
    L += ["## Source status and prior work", ""]
    for c in pf["conflicts"]:
        L.append(f"- **{c['severity'].capitalize()}:** {c['text']}")
    if pf["conflicts"]:
        L.append("")
    if not pw["searched"]:
        L += ["The prior-work search did not run.", ""]
    else:
        L += [f"The search read {pw['files_read']} files under {', '.join(f'`{r}`' for r in pw['roots'])}. It looked for the keywords "
              f"{pw['terms']['keywords']} as whole words" + (f", and for the text {pw['terms']['hints']}" if pw["terms"]["hints"] else "") + ".",
              "It reads the working tree of each repository, on the branch that is checked out. "
              f"It skipped {len(pw['worktrees_skipped'])} git worktrees, because each one is a copy of a repository that it reads.", ""]
        if pw["groups"]:
            L += ["| Folder | In scope | Branch | Last commit | Code | Infra | Docs | Data | First locations |", "|---|---|---|---|---|---|---|---|---|"]
            for g in pw["groups"][:40]:
                f = g["files"]
                locs = ", ".join(f"`{h['path']}" + (f":{h['line']}`" if h.get("line") else "`") for h in g["locations"][:3])
                L.append(f"| {g['name']} | {'yes' if g['in_scope'] else 'no'} | {g.get('branch') or '-'} | {g.get('last_commit') or '-'} | "
                         f"{f['code']} | {f['infra']} | {f['doc']} | {f['data']} | {locs} |")
            if len(pw["groups"]) > 40:
                L.append(f"\n{len(pw['groups']) - 40} more folders are in `preflight.json`.")
            L.append("")
        else:
            L += ["No file names the seeds.", ""]
    if pf.get("database"):
        if objs:
            L += ["Database objects that name the seeds. The search sees only what the role of the connection can see.", "",
                  "| Connection | Kind | Object | Rows | Created | In a scoped database |", "|---|---|---|---|---|---|"]
            for o in objs[:40]:
                L.append(f"| {o['connection']} | {o['kind']} | `{o['name']}` | {o['rows'] if o['rows'] is not None else '-'} | {o['created_on'] or '-'} | "
                         f"{'-' if o['in_scope_db'] is None else 'yes' if o['in_scope_db'] else 'no'} |")
            if len(objs) > 40:
                L.append(f"\n{len(objs) - 40} more objects are in `preflight.json`.")
            L.append("")
        else:
            L += ["No database object names the seeds.", ""]
    elif pf.get("has_databases"):
        L += ["The database was not searched.", ""]
    props = proposals(pw)
    if props:
        L += ["## Proposed scope changes", "", "These repositories name the seeds in code or infrastructure, but they are not in scope. "
              "Confirm each one with the person, then add it to `SCOPE.yml`.", ""]
        L += [f"- `{g['name']}`: {g['files']['code']} code and {g['files']['infra']} infrastructure files, last commit {g.get('last_commit') or '-'}." for g in props[:15]]
        L.append("")
    L += ["## Checks", "", "| Check | Status | Found | Fix |", "|---|---|---|---|"]
    for c in pf["checks"]:
        L.append(f"| {c['title']} | {LABEL[c['status']]} | {c['found'].replace('|', '/')} | {c['fix'] or '-'} |")
    L += ["", "## Readiness", "", "| Step | Verdict | Why |", "|---|---|---|"]
    for k, v in rd.items():
        L.append(f"| {k} | {VERDICT[v['verdict']]} | {'; '.join(v['why']).replace('|', '/') or '-'} |")
    fails = [c for c in pf["checks"] if c["status"] == "fail"]
    conflict = next((c for c in pf["conflicts"] if c["severity"] == "conflict"), None)
    open_q = [f"{i}. {qn['header']}" for i, qn in enumerate(questions, 1) if not (ans["items"].get(qn["id"]) or {}).get("answer")]
    L += ["", "## Next step", ""]
    if fails:
        L.append(f"Fix this first: {fails[0]['title']}. {fails[0]['fix']}")
    elif conflict:
        L.append(f"Settle this first: {conflict['text']}")
    elif open_q:
        L.append(f"Answer the open questions first: {', '.join(open_q)}.")
    run = f"`python \"<plugin>/scripts/assess.py\" {pf['system']} --workspace \"<workspace>\"`, or all steps with `modernise.py`."
    L.append(f"Then run ASSESS: {run}" if (fails or conflict or open_q) else f"Run ASSESS: {run}")
    return "\n".join(L) + "\n"


def report(ws, argv: list[str]) -> int:
    rn = Run(ws)
    pf = rn.read("preflight.json")
    if not pf:
        raise SystemExit("preflight.json not found: run 'preflight.py check' first")
    questions = load_questions()
    follow_ups = load_follow_ups()
    ids = {qn["id"] for qn in questions}
    old = pf.get("answers") or {}
    by = opt(argv, "--by") or old.get("by")
    if answers_file := opt(argv, "--answers"):
        raw = read_json(Path(answers_file))
        unknown = sorted(set(raw) - ids - {f["id"] for f in follow_ups})
        if unknown:
            raise SystemExit(f"unknown question ids in the answers file: {unknown}. The ids are: {sorted(ids | {f['id'] for f in follow_ups})}")
    else:                                                   # no file: render again from the answers of the last report
        raw = {k: v["answer"] for k, v in (old.get("items") or {}).items() if v.get("answer")}
    items = pre.answer_items(questions, follow_ups, raw)
    pf["answers"] = {"by": by, "at": dt.datetime.now().isoformat(timespec="seconds"), "items": items}
    scope = rn.scope if (ws.dir / "SCOPE.yml").exists() else None
    pf["conflicts"] = cross_check(items, pf, scope, ws)
    pf["readiness"] = readiness(pf, items, pf["conflicts"])
    rn.write("preflight.json", pf)
    rn.write_text("PREFLIGHT.md", render(pf, questions))
    status = items["source_status"]["choice"]
    sf = ws.dir / "SCOPE.yml"
    if sf.exists() and (new := pre.source_status_edit(rn.read_text("SCOPE.yml"), rn.scope, status)) is not None:
        rn.write_text("SCOPE.yml", new)
    open_items = [k for k, v in items.items() if not v["answer"] and k in ids]
    print(f"{len(ids) - len(open_items)} of {len(ids)} questions answered" + (f"; open: {', '.join(open_items)}" if open_items else ""))
    for c in pf["conflicts"]:
        print(f"  {c['severity'].upper()}: {c['text']}")
    for k, v in pf["readiness"].items():
        print(f"  {k:<9} {VERDICT[v['verdict']]}")
    print(f"wrote {ws.dir / 'PREFLIGHT.md'}")
    return 0


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")          # a path or an excerpt must not stop the run on a Windows console
    if not argv or argv[0] not in ("questions", "follow-up", "prefill", "check", "report"):
        raise SystemExit(__doc__)
    if argv[0] == "questions":
        pf = Run(preflight_workspace(argv[1:])).read("preflight.json") if len(argv) > 1 else {}
        print(json.dumps(popups(load_questions(), (pf or {}).get("prefill")), indent=1, ensure_ascii=False))
        return 0
    ws = preflight_workspace(argv[1:])
    rn = Run(ws)
    if argv[0] == "follow-up":
        pf = rn.read("preflight.json")
        if not pf:
            raise SystemExit("preflight.json not found: run 'preflight.py check' first")
        print(json.dumps(follow_up_popup(pf, ws, rn.require_scope(), opt(argv, "--answer")), indent=1, ensure_ascii=False))
        return 0
    if argv[0] == "prefill":
        return prefill(ws, argv[1:])
    return check(ws, argv[1:]) if argv[0] == "check" else report(ws, argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
