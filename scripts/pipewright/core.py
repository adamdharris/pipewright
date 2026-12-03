"""Shared helpers: workspace paths, scope loading, evidence records, masking.

Nothing in this module knows about a particular system. A system is described
only by its SCOPE.yml in the workspace.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Iterable, Iterator

import yaml

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EXCLUDES = [".git/", "target/", "dbt_packages/", "logs/", "node_modules/", ".venv/", "__pycache__/"]
COMMENT_RE = re.compile(r"^\s*(--|#|//|/\*|\*)")
SYSTEM_RE = re.compile(r"[A-Za-z0-9_-]+")

# ---------------------------------------------------------------- workspace


def analysis_dir(root: Path) -> Path:
    """The folder of all runs in a workspace: one folder for each system."""
    return root / ".modernise" / "analysis"


# The layout of a run folder: the subfolder of each run file, by its name in the run (see GLOSSARY.md: Run folder).
# A key is a file name ("model.json") or the first folder of a name ("evidence" for "evidence/db.jsonl").
# A name that is not here is at the top level. The name stays the key everywhere else (Run, the recorded input
# hashes, the messages), so a file can move to another subfolder and no step turns stale.
# The top level keeps what a person reads or edits: the pages (*.md), SCOPE.yml, the target file, claims.manual.yml,
# and the folders decisions/, debates/, reviews/, interviews/ and html/.
# data/: the machine data that the steps write and commit.
# raw/: local data that can hold sensitive values (evidence, database inventory, query logs). Never commit it:
# the template .gitignore of a target repository excludes it. Later steps still read it (REPORT, the map page, --skip-db).
DATA_FILES = ("repo_inventory.json", "model.json", "coverage.json", "checks.json", "claims.json", "claims.validation.json",
              "run.json", "topology.current.json", "topology.target.json", "plan.json", "plan.validation.json", "CRITIC.json",
              "preflight.json", "DECISION_REVIEWS.json", "conformance.json", "policy.lock.json", "shadow.json", "report.json",
              "lineage.current.mmd", "lineage.target.mmd", "profile_plan.sql", "descriptions.generated.yml")
RAW_FILES = ("evidence", "db_inventory.json", "db_queries.log", "preflight_queries.log", "profile_queries.log")
LAYOUT: dict[str, str] = {**{n: "data" for n in DATA_FILES}, **{n: "raw" for n in RAW_FILES}}


def layout_name(name: str | Path) -> str:
    """The name in the run of a path relative to the run folder: "data/model.json" gives "model.json"."""
    p, parts = Path(name).as_posix(), Path(name).parts
    if len(parts) > 1:
        rest = Path(*parts[1:]).as_posix()
        if layout_path(rest) == p:
            return rest
    return p


def layout_path(name: str | Path) -> str:
    """The path relative to the run folder of a name in the run: "model.json" gives "data/model.json"."""
    p = Path(name)
    folder = LAYOUT.get(p.as_posix()) or LAYOUT.get(p.parts[0] if p.parts else "")
    return (Path(folder) / p).as_posix() if folder else p.as_posix()


def old_layout(run_dir: Path) -> list[tuple[str, str]]:
    """The run files that are still at the top level, and the path that LAYOUT gives each: (name, path) pairs.
    Empty for a run in the current layout. migrate_layout.py moves them; status.py names the command."""
    return [(n, layout_path(n)) for n in LAYOUT if layout_path(n) != n and (run_dir / n).exists()]


@dataclass
class Workspace:
    root: Path
    system: str

    @property
    def dir(self) -> Path:
        return analysis_dir(self.root) / self.system

    def file(self, *parts: str) -> Path:
        """The path of a run file by its name in the run, in the subfolder that LAYOUT gives. It makes no folder."""
        return self.dir / layout_path(Path(*parts))

    def path(self, *parts: str) -> Path:
        """As file(), and make its folder: for a writer."""
        p = self.file(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def target_file(self, scope: dict) -> Path:
        """The target file that SCOPE.yml names, or TARGET.yml."""
        return self.dir / ((scope.get("target") or {}).get("file") or "TARGET.yml")

    def scope(self) -> dict:
        f = self.dir / "SCOPE.yml"
        if not f.exists():
            raise SystemExit(f"No scope file: {f}. Run the preflight first: scripts/preflight.py check, or the preflight skill.")
        scope = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        scope.setdefault("seeds", {}).setdefault("keywords", [])
        scope.setdefault("repositories", [])
        scope.setdefault("databases", [])
        scope.setdefault("exclude_paths", list(DEFAULT_EXCLUDES))
        return scope


def same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def target_repo(scope: dict) -> dict | None:
    """target.repository of SCOPE.yml: the repository that the run builds, and where the run lives.

    {name, path, ref} for a repository on disk; {status: undecided} or {status: to_create, name, org}
    while the run waits in a holding workspace. None when SCOPE.yml names no target repository.
    """
    return ((scope or {}).get("target") or {}).get("repository") or None


def target_infra(scope: dict) -> dict | None:
    """target.infrastructure of SCOPE.yml: the Terraform repository of the target, for example platform-terraform.

    {style, name, url, path, ref}, or {status: none} when the target needs no Terraform repository. A shared
    platform repository can also be a current repository: ASSESS reads its branch in repositories as the current
    state, and the target is the ref here.
    """
    return ((scope or {}).get("target") or {}).get("infrastructure") or None


TARGET_ROLES = {"primary": "the repository that the run builds (target.repository)",
                "supporting": "the Terraform repository that makes the platform objects (target.infrastructure)"}


def target_repositories(scope: dict) -> list[dict]:
    """The target repositories of SCOPE.yml, primary first: [{role, name, style, ref, url}].

    primary: target.repository. supporting: target.infrastructure. A repository without a name is left out,
    for example {status: undecided} or {status: none}.
    """
    out = []
    for role, t in (("primary", target_repo(scope)), ("supporting", target_infra(scope))):
        if (t or {}).get("name"):
            out.append({"role": role, "name": t["name"], "style": t.get("style"), "ref": t.get("ref"), "url": t.get("url")})
    return out


def repo_paths(scope: dict) -> dict[str, Path]:
    """Name -> path of the current and the target repositories: the folders that a "<folder>:<path>" reference names."""
    out = {r["name"]: Path(r["path"]) for r in (scope or {}).get("repositories") or [] if r.get("name") and r.get("path")}
    for t in (target_repo(scope) or {}, target_infra(scope) or {}):
        if t.get("name") and t.get("path"):
            out[t["name"]] = Path(t["path"])
    return out


GITHUB_RE = re.compile(r"(?:https://(?:[^@/]+@)?|git@)github\.com[/:]([\w.\-]+)/([\w.\-]+?)(?:\.git)?/?$")


def github_repo(url: str | None) -> tuple[str, str] | None:
    """(organisation, name) of a GitHub URL, or None."""
    m = GITHUB_RE.match(url or "")
    return (m.group(1), m.group(2)) if m else None


def clone_path(url: str, root: Path) -> Path:
    """Where a repository goes on this computer: <root>/<organisation>/<name>, as the folders of each organisation are now."""
    org_name = github_repo(url)
    if not org_name:
        raise ValueError(f"not a GitHub repository URL: {url}")
    return Path(root) / org_name[0] / org_name[1]


def run_branch(ticket: str | None, system: str, scope: dict | None = None, root: Path | None = None) -> str | None:
    """The branch of a run in the target repositories, from run_branch of conventions.yml. None without a ticket."""
    from . import conventions                       # imported here: conventions imports packs, which imports core
    return conventions.load(scope, root).run_branch(ticket, system)


def current_and_target(scope: dict, workspace: Path | None = None) -> list[str]:
    """The repositories that SCOPE.yml lists as current and as target. A repository is one or the other, not both.

    The workspace counts as a target too: a run lives in its target repository, or in a holding workspace
    that is no current repository either. The Terraform repository (target.infrastructure) is not checked:
    a shared platform repository is current and target.
    """
    t = target_repo(scope) or {}
    paths = [p for p in (t.get("path"), workspace) if p]
    return [r.get("name") or r.get("path") for r in scope.get("repositories") or []
            if (t.get("name") and r.get("name") == t["name"]) or (r.get("path") and any(same_path(r["path"], p) for p in paths))]


def workspace_from_args(argv: list[str]) -> Workspace:
    """Usage: <script> <system> [--workspace <dir>]. Default workspace is the cwd."""
    if not argv:
        raise SystemExit("usage: <script> <system> [--workspace <dir>]")
    system = argv[0]
    root = Path.cwd()
    if "--workspace" in argv:
        root = Path(argv[argv.index("--workspace") + 1])
    if not SYSTEM_RE.fullmatch(system):
        raise SystemExit("system name: letters, digits, '-' and '_' only")
    return Workspace(root.resolve(), system)


def opt(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


def opts(argv: list[str], name: str) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == name and i + 1 < len(argv)]


def csv_opt(argv: list[str], name: str) -> list[str]:
    return [x.strip() for v in opts(argv, name) for x in v.split(",") if x.strip()]


# ---------------------------------------------------------------- relevance


class Relevance:
    """Marks text as relevant when it contains a seed keyword as a whole token.

    A token boundary is any character that is not a letter, so "acts" matches
    "RAW_ACTS" and "acts_v2" but not "factsheet".
    """

    def __init__(self, keywords: Iterable[str]):
        kws = [k for k in keywords if k]
        self._re = re.compile(
            r"(?i)(?<![a-z])(" + "|".join(re.escape(k) for k in kws) + r")(?![a-z])"
        ) if kws else None

    def __call__(self, text: str | None) -> bool:
        return bool(self._re and text and self._re.search(text))

    def find(self, text: str | None) -> str | None:
        """The first keyword in the text, as written there, or None."""
        m = self._re.search(text) if self._re and text else None
        return m.group(0) if m else None


# ---------------------------------------------------------------- masking

_SECRET_PATTERNS = [
    (re.compile(r"(?i)(password|passwd|pwd|secret|token|api[_-]?key|private[_-]?key[_a-z]*|client[_-]?secret|master[_-]?key|encryption[_-]?key|sas[_-]?token)(\s*[:=]\s*)(['\"]?)([^'\"\s,}]+)"), r"\1\2\3[masked]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[masked private key]"),
    (re.compile(r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@"), r"\1[masked]@"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[email]"),
]


def mask(text: str | None, limit: int = 200) -> str:
    """Remove credentials and email addresses, and shorten. Used on every excerpt."""
    if not text:
        return ""
    out = text
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    out = " ".join(out.split())
    return out if len(out) <= limit else out[: limit - 1] + "…"


SECRET_FILE_RE = re.compile(r"(^|/)(\.env(\..*)?|.*\.p8|.*\.pem|.*\.key|id_rsa.*|credentials(\..*)?|.*secrets?\.(ya?ml|json|toml))$", re.I)


def is_secret_file(rel_path: str) -> bool:
    return bool(SECRET_FILE_RE.search(rel_path.replace("\\", "/")))


# ---------------------------------------------------------------- evidence


@dataclass
class Evidence:
    """One direct observation. It never contains a conclusion."""

    source: str              # repo | db | doc
    kind: str                # what was observed, for example ddl, copy_into, db_table
    subject: str             # the thing it is about, for example an object name
    location: str            # repo:path:line, or connection:object
    excerpt: str = ""
    attrs: dict = field(default_factory=dict)
    relevant: bool = True
    id: str = ""

    def __post_init__(self):
        self.excerpt = mask(self.excerpt)
        if not self.id:
            h = hashlib.sha1(f"{self.source}|{self.kind}|{self.subject}|{self.location}".encode()).hexdigest()[:10]
            self.id = f"{self.source[0].upper()}-{h}"


class EvidenceLog:
    def __init__(self, path: Path):
        self.path = path
        self.items: dict[str, Evidence] = {}

    def add(self, ev: Evidence) -> Evidence:
        self.items.setdefault(ev.id, ev)
        return self.items[ev.id]

    def write(self) -> None:
        with self.path.open("w", encoding="utf-8") as f:
            for ev in self.items.values():
                f.write(json.dumps(asdict(ev), ensure_ascii=False, default=str) + "\n")


def read_evidence(ws: Workspace | Path) -> list[dict]:
    """The evidence records of a workspace, or of its analysis directory."""
    d = ws.dir if isinstance(ws, Workspace) else Path(ws)
    out: list[dict] = []
    for f in sorted((d / layout_path("evidence")).glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def read_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


class _DuplicateKeyLoader(yaml.SafeLoader):
    """A SafeLoader that records duplicate keys in mappings."""

    def __init__(self, stream, name: str = ""):
        super().__init__(stream)
        self.doc_name = name
        self.duplicate_errors: list[str] = []

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(
                None, None, f"expected a mapping node, but found {node.id}", node.start_mark
            )
        seen_keys = set()
        for key_node, _value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                key = "<<"
            else:
                key = self.construct_object(key_node, deep=deep)
            try:
                hash(key)
            except TypeError:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping", node.start_mark,
                    "found unhashable key", key_node.start_mark
                )
            if key in seen_keys:
                line = key_node.start_mark.line + 1
                self.duplicate_errors.append(f"{self.doc_name}: line {line}: duplicate key '{key}'")
            seen_keys.add(key)
        return super().construct_mapping(node, deep=deep)


def load_yaml_checked(text: str, name: str) -> tuple[object, list[str]]:
    """Load YAML text like yaml.safe_load and collect duplicate mapping keys.

    Returns (data, errors). Empty text gives (None, []).
    """
    if not text:
        return None, []
    loader = _DuplicateKeyLoader(text, name)
    try:
        data = loader.get_single_data()
        return data, loader.duplicate_errors
    finally:
        loader.dispose()


class TargetError(SystemExit):
    """Raised when a target file has errors."""


def read_target(path: Path) -> dict:
    """Load the target file with load_yaml_checked.

    Raises TargetError if the file has duplicate keys.
    Returns an empty dict if the file is empty.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    data, errs = load_yaml_checked(text, path.name)
    if errs:
        msg = "\n".join(errs) + "\nFix the target file first. build_plan.py reports the same errors."
        raise TargetError(msg)
    return data or {}


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def sha16(data: bytes) -> str:
    """The short hash that run.json and plan.json record for SCOPE.yml and the target file."""
    return hashlib.sha256(data).hexdigest()[:16]


def phase_label(x: dict) -> str:
    """A phase number with its title, for a table cell: "2: Raw layer"."""
    return f"{x['phase']}: {x['phase_title']}" if x.get("phase_title") else str(x["phase"])


def phase_name(n, title: str | None) -> str:
    """A phase in a sentence: "phase 2 (Raw layer)"."""
    return f"phase {n} ({title})" if title else f"phase {n}"


GRANT_PREFIX = {"SCHEMA": "schema", "DATABASE": "db", "INTEGRATION": "int"}


def grant_entity(granted_on: str, name: str, entities) -> str | None:
    """The model entity that a grant names: by its object type, else an object. A function grant names its signature."""
    t = norm_name(re.sub(r"\(.*\)\s*$", "", name))
    prefix = GRANT_PREFIX.get((granted_on or "").upper())
    if prefix and f"{prefix}:{t}" in entities:
        return f"{prefix}:{t}"
    return f"obj:{t}" if f"obj:{t}" in entities else None


def run_scripts(run: dict) -> list[dict]:
    """The scripts that ASSESS ran, from run.json, each with its "script" name.

    A run.json written before 23 Oct 2026 calls them "steps", with a "step" name. Both forms are read.
    """
    return [{**x, "script": x.get("script", x.get("step"))} for x in run.get("scripts", run.get("steps")) or []]


def iter_lines(text: str) -> Iterator[tuple[int, str]]:
    for i, line in enumerate(text.splitlines(), 1):
        yield i, line


def line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def q_ident(name: str) -> str:
    """A Snowflake identifier in double quotes."""
    return '"' + name.replace('"', '""') + '"'


def folder_of(path: str, depth: int = 2) -> str:
    """The folder of a file path below a stage, at most two levels down: the key of a landing folder."""
    return "/".join(path.split("/")[:-1][:depth]) or "."


def norm_name(name: str) -> str:
    """Canonical object name: no quotes, upper case. Jinja parts stay as written."""
    return ".".join(p.strip('"').upper() if "{" not in p else p for p in name.strip().rstrip(";,").split("."))
