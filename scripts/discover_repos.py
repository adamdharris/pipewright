#!/usr/bin/env python3
"""ASSESS, part 1: inventory the repositories in SCOPE.yml and record evidence.

usage: discover_repos.py <system> [--workspace <dir>]

Writes:
  .modernise/analysis/<system>/raw/evidence/repo.jsonl      one evidence record per signal
  .modernise/analysis/<system>/data/repo_inventory.json      files, kinds and git facts per repo

The script reads only. It never prints or stores a secret value.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import Evidence, EvidenceLog, Relevance, is_secret_file, line_of, mask, workspace_from_args  # noqa: E402
from pipewright import sqlscan  # noqa: E402
from pipewright.gitread import GitResult, git, git_run  # noqa: E402,F401
from pipewright.run import Run  # noqa: E402

import yaml  # noqa: E402

TEXT_EXT = {".sql", ".py", ".yml", ".yaml", ".toml", ".json", ".md", ".tf", ".tfvars", ".ipynb", ".sh", ".ps1", ".txt", ".cfg", ".ini", ".j2", ".jinja"}
MAX_BYTES = 2_000_000

PY_PATTERNS = [
    ("py_import", re.compile(r"(?m)^\s*(?:from|import)\s+(neo4j|snowflake(?:\.\w+)*|streamlit|boto3|pandas|requests|sqlalchemy|pyspark|airflow|dagster|prefect)\b")),
    ("graph_write", re.compile(r"(?i)\b(DETACH\s+DELETE|MERGE\s*\(|CREATE\s*\(|CREATE\s+CONSTRAINT|CREATE\s+INDEX)")),
    ("graph_driver", re.compile(r"GraphDatabase\.driver\(")),
    ("secret_ref", re.compile(r"""get_(?:generic_secret_string|username_password|secret_type|oauth_access_token)\(\s*['"]([\w.\-]+)['"]""")),
    ("table_read", re.compile(r"""\.table\(\s*['"]([\w.\"]+)['"]""")),
    ("dbt_ref_py", re.compile(r"""dbt\.ref\(\s*['"]([\w.\-]+)['"]""")),
    ("dbt_source_py", re.compile(r"""dbt\.source\(\s*['"]([\w\-]+)['"]\s*,\s*['"]([\w\-]+)['"]""")),
    ("sql_string", re.compile(r"""\.sql\(\s*f?(['"]{1,3})(.+?)\1""", re.S)),
]
TF_RE = re.compile(r'(?m)^\s*(resource|data|module)\s+"([\w\-]+)"(?:\s+"([\w\-]+)")?')

# Object storage writes. A call is a write when its name says so and it names a bucket and a key.
S3_CALL_RE = re.compile(r"(?<![\w.])([A-Za-z_][\w.]*)\s*\(")
S3_WRITE_NAME = re.compile(r"(?i)(put|upload|write|copy)")
S3_BUCKET_ARGS = ("Bucket", "bucket", "bucket_name", "BucketName")
S3_KEY_ARGS = ("Key", "key", "object_name", "object_key", "s3_key")
ENV_READ_RE = re.compile(r"""(?m)^\s*([A-Z][A-Z0-9_]*)\s*=\s*os\.(?:environ\[\s*['"]([\w\-]+)['"]\s*\]|environ\.get\(\s*['"]([\w\-]+)['"]|getenv\(\s*['"]([\w\-]+)['"])""")


def skip_string(text: str, i: int) -> int:
    """The index after the quoted string that starts at text[i]. HCL ${...} can hold quotes."""
    q, j, depth = text[i], i + 1, 0
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text.startswith("${", j):
            depth, j = depth + 1, j + 2
            continue
        if text[j] == "}" and depth:
            depth -= 1
        elif text[j] == q and not depth:
            return j + 1
        j += 1
    return j


def bracket_body(text: str, i: int) -> tuple[int, int] | None:
    """The span inside the bracket at or after text[i], to its matching close bracket."""
    opens = {"(": ")", "{": "}", "[": "]"}
    while i < len(text) and text[i] not in opens:
        i += 1
    if i >= len(text):
        return None
    depth, j = 0, i
    while j < len(text):
        c = text[j]
        if c in "'\"":
            j = skip_string(text, j)
            continue
        if c in "({[":
            depth += 1
        elif c in ")}]":
            depth -= 1
            if not depth:
                return i + 1, j
        j += 1
    return None


def hcl_values(expr: str) -> list[str]:
    """The string values that an HCL expression can give: one string, or the branches of a ternary."""
    s = expr.strip()
    i, depth, q = 0, 0, None
    while i < len(s):                       # a top-level "c ? a : b"
        if s[i] == '"':
            i = skip_string(s, i)
            continue
        if s[i] in "([{":
            depth += 1
        elif s[i] in ")]}":
            depth -= 1
        elif s[i] == "?" and not depth and q is None:
            q = i
        elif s[i] == ":" and not depth and q is not None:
            return hcl_values(s[q + 1:i]) + hcl_values(s[i + 1:])
        i += 1
    if s.startswith('"') and skip_string(s, 0) == len(s):
        return [s[1:-1]]
    return []


def top_level_assignments(body: str) -> list[tuple[int, str, str]]:
    """The one-line "name = value" entries of an HCL block body, without those of nested blocks."""
    out, depth, pos = [], 0, 0
    for line in body.splitlines(keepends=True):
        m = re.match(r"\s*([A-Za-z_][\w\-]*)\s*=\s*(.+?)\s*$", line)
        if m and not depth and not m.group(2).startswith("=="):
            out.append((pos + m.start(1), m.group(1), m.group(2)))
        i = 0
        while i < len(line):
            if line[i] == '"':
                i = skip_string(line, i)
                continue
            if line[i] == "#" or line.startswith("//", i):
                break
            depth += line[i] in "({[" and 1 or (-1 if line[i] in ")}]" else 0)
            i += 1
        pos += len(line)
    return out


def literal_prefix(expr: str) -> str | None:
    """The fixed start of a string or f-string literal, before the first placeholder."""
    m = re.fullmatch(r"""\(?\s*f?(['"])(.*?)\1\s*\)?""", expr.strip(), re.S)
    return m.group(2).split("{", 1)[0] if m else None


IAM_POLICY_TYPES = ("aws_iam_policy", "aws_iam_role_policy", "aws_iam_policy_document")


def tf_detail(typ: str, body: str) -> dict:
    """The facts of a Terraform block that the checks compare. Values are kept only as the code gives them.

    snowflake_*                      object: the name, database and schema of the Snowflake object
    aws_iam_policy, ..._role_policy  actions: the IAM actions of the policy statements
    aws_iam_role_policy(_attachment) role_ref and policy_ref: the role and the policy that the block joins
    """
    out = {}
    top = {k: v for _, k, v in top_level_assignments(body)}
    if typ.startswith("snowflake_"):
        obj = {k: (hcl_values(top[k]) or [top[k]])[0] for k in ("name", "database", "schema") if k in top}
        if obj:
            out["object"] = obj
    if typ in IAM_POLICY_TYPES:
        acts = []
        for a in re.finditer(r"(?im)^\s*(?:Action|actions)\s*=\s*(\[[^\]]*\]|\"[^\"]*\")", body):
            acts += re.findall(r'"([^"]+)"', a.group(1))
        if acts:
            out["actions"] = sorted(set(acts))
    for key, ref in (("role", "role_ref"), ("policy_arn", "policy_ref")):
        r = re.match(r"(aws_iam_(?:role|policy))\.([\w\-]+)", top.get(key, ""))
        if r:
            out[ref] = f"{r.group(1)}.{r.group(2)}"
    return out


def s3_writes(text: str) -> list[dict]:
    """Calls that write an object: the call, the bucket and the key, as the code gives them."""
    consts = dict(re.findall(r"""(?m)^\s*([A-Z][A-Z0-9_]*)\s*=\s*['"]([^'"{}]+)['"]\s*$""", text))
    out = []
    for m in S3_CALL_RE.finditer(text):
        name = m.group(1)
        if not S3_WRITE_NAME.search(name.rsplit(".", 1)[-1]) or re.search(r"\bdef\s+$", text[max(0, m.start() - 8):m.start()]):
            continue
        span = bracket_body(text, m.end() - 1)
        if not span:
            continue
        args = text[span[0]:span[1]]

        def kwarg(names):
            for n in names:
                k = re.search(rf"(?<![\w.]){n}\s*=\s*(f?(['\"]).*?\2|[A-Za-z_][\w.]*)", args, re.S)
                if k:
                    return k.group(1)
            return None
        bucket, key = kwarg(S3_BUCKET_ARGS), kwarg(S3_KEY_ARGS)
        if not (bucket and key):
            continue
        template = key
        if re.fullmatch(r"[A-Za-z_]\w*", key):           # a name: its last assignment before the call
            for a in re.finditer(rf"(?m)^\s*{re.escape(key)}\s*=\s*(\(?\s*f?(['\"]).*?\2\s*\)?)", text[:m.start()], re.S):
                template = a.group(1)
        prefix = literal_prefix(template)
        whole = re.fullmatch(r"""(['"])([^'"{}]+)\1""", bucket)       # a plain string, not an f-string
        literal = whole.group(2) if whole else consts.get(bucket)
        out.append({"offset": m.start(), "call": name, "bucket_expr": bucket, "bucket": literal, "key_expr": key,
                    "key_template": " ".join(template.strip("() \n").split()) if prefix is not None else None, "key_prefix": prefix})
    return out


def clean_remote(url: str) -> str:
    return re.sub(r"//[^@/]+@", "//", url)


def classify(rel: str, text: str | None) -> str:
    p = rel.replace("\\", "/")
    name = p.rsplit("/", 1)[-1]
    low = p.lower()
    if is_secret_file(p):
        # Scanner configuration (for example a secret-scanning rule file) is not a secret.
        if text and re.search(r"(?m)^\s*(rules|allow-rules|disable-rules|exclude-block|allowlist)\s*:", text):
            return "config"
        return "secret_file"
    if name == "dbt_project.yml":
        return "dbt_project"
    if name in ("profiles.yml",):
        return "dbt_profile"
    if "/.github/workflows/" in "/" + low and low.endswith((".yml", ".yaml")):
        return "ci_workflow"
    if low.endswith(".tf"):
        return "terraform"
    if name == "manifest.yml" and text and "DCM_PROJECT" in text:
        return "dcm_manifest"
    if name == "snowflake.yml":
        return "snowflake_project"
    if low.endswith(".ipynb"):
        return "notebook"
    if low.endswith(".sql"):
        if re.search(r"(^|/)macros/", low):
            return "dbt_macro"
        if re.search(r"(^|/)(models|snapshots|analyses|tests)/", low):
            return "dbt_model_sql"
        return "sql"
    if low.endswith(".py"):
        if re.search(r"(^|/)models/", low) and text and "def model(" in text:
            return "dbt_model_py"
        if text and re.search(r"(?m)^\s*import\s+streamlit|^\s*from\s+streamlit", text):
            return "streamlit_app"
        return "python"
    if low.endswith((".yml", ".yaml")) and re.search(r"(^|/)(models|seeds|snapshots|macros)/", low):
        return "dbt_schema"
    if low.endswith(".md"):
        return "doc"
    if low.endswith((".yml", ".yaml", ".toml", ".json", ".cfg", ".ini")):
        return "config"
    return "other"


def notebook_code(text: str) -> str:
    try:
        nb = json.loads(text)
    except Exception:
        return ""
    out = []
    for c in nb.get("cells", []):
        if c.get("cell_type") == "code":
            out.append("".join(c.get("source", [])))
    return "\n".join(out)


class RepoScanner:
    def __init__(self, repo_cfg: dict, rel: Relevance, excludes: list[str], log: EvidenceLog):
        self.name = repo_cfg["name"]
        self.path = Path(repo_cfg["path"])
        self.cfg = repo_cfg
        self.rel = rel
        self.excludes = [e.replace("\\", "/") for e in excludes]
        self.log = log
        self.kinds: Counter = Counter()
        self.files: list[dict] = []
        self.git_failures: list[dict] = []

    def git(self, *args: str, ok_codes: tuple[int, ...] = (0,)) -> GitResult:
        """Run git in the repo. A failure is kept as evidence, so the report cannot read it as an empty result."""
        r = git_run(self.path, *args, ok_codes=ok_codes)
        if not r.ok:
            command = "git " + " ".join(args)
            self.git_failures.append({"scope": self.name, "command": command, "error": r.error})
            self.ev("repo_git_failed", command, ".", 0, f"git read failed: {r.error}", {"command": command, "error": r.error}, relevant=True)
        return r

    def ev(self, kind: str, subject: str, rel_path: str, line: int, excerpt: str = "", attrs: dict | None = None, relevant: bool | None = None):
        loc = f"{self.name}:{rel_path}:{line}"
        if relevant is None:
            relevant = self.rel(subject) or self.rel(rel_path) or self.rel(excerpt)
        return self.log.add(Evidence("repo", kind, subject, loc, excerpt, attrs or {}, relevant))

    def walk(self):
        for f in sorted(self.path.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(self.path).as_posix()
            if any(rel.startswith(e) or f"/{e}" in f"/{rel}" for e in self.excludes):
                continue
            yield f, rel

    def run(self) -> dict:
        if not self.path.exists():
            self.ev("repo_missing", self.name, ".", 0, f"path not found: {self.path}", relevant=True)
            return {"name": self.name, "path": str(self.path), "exists": False, "discovery_complete": False, "git_failures": []}
        meta = self.git_meta()
        tracked = set(self.git("ls-files").out.strip().splitlines()) if meta.get("git") else set()
        for f, rel in self.walk():
            text = None
            if f.suffix.lower() in TEXT_EXT or f.name in ("Makefile", "Dockerfile") or f.name.startswith(".env"):
                if f.stat().st_size <= MAX_BYTES:
                    try:
                        text = f.read_text(encoding="utf-8", errors="replace")
                    except Exception:
                        text = None
            kind = classify(rel, text)
            self.kinds[kind] += 1
            self.files.append({"path": rel, "kind": kind, "bytes": f.stat().st_size, "tracked": rel in tracked, "relevant": self.rel(rel) or self.rel(text)})
            if kind == "secret_file":
                self.secret_file(rel, text, rel in tracked)
                continue
            if text is None:
                continue
            self.scan(rel, kind, text)
        if meta.get("git"):
            self.scan_branches(meta.get("branch") or "HEAD")
        return {"name": self.name, "path": str(self.path), "exists": True, **meta,
                "discovery_complete": not self.git_failures, "git_failures": self.git_failures,
                "file_count": len(self.files), "kinds": dict(self.kinds), "files": self.files}

    def git_meta(self) -> dict:
        if not (self.path / ".git").exists():
            return {"git": False}
        def read(*args: str, ok_codes: tuple[int, ...] = (0,)) -> str:
            return self.git(*args, ok_codes=ok_codes).out.strip()

        branches = [b.strip("* ").strip() for b in read("branch", "-a", "--format=%(refname:short)").splitlines() if b.strip()]
        meta = {
            "git": True,
            "remote": clean_remote(read("remote", "get-url", "origin", ok_codes=(0, 2))),     # exit 2: no origin remote
            "branch": read("branch", "--show-current"),
            "last_commit": read("log", "-1", "--format=%h %ad %s", "--date=short"),
            "branches": branches,
            "commit_count": read("rev-list", "--count", "HEAD"),
        }
        self.ev("repo_meta", self.name, ".", 0, f"branch {meta['branch']}; last commit {meta['last_commit']}", {k: v for k, v in meta.items() if k != "branches"}, relevant=True)
        for extra in self.cfg.get("branches", []):
            ref = extra if "/" in extra else f"origin/{extra}"
            if ref in branches or extra in branches:
                last = read("log", "-1", "--format=%h %ad %s", "--date=short", ref)
                ahead = read("rev-list", "--count", f"{meta['branch']}..{ref}")
                self.ev("repo_branch", f"{self.name}@{extra}", ".", 0, f"branch {extra}: last commit {last}; {ahead} commits not on {meta['branch']}", {"last_commit": last, "ahead_of_current": ahead}, relevant=True)
        return meta

    def secret_file(self, rel: str, text: str | None, tracked: bool):
        keys = []
        if text and rel.rsplit("/", 1)[-1].startswith(".env"):
            keys = [m.group(1) for m in re.finditer(r"(?m)^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", text)]
        self.ev("secret_file", rel, rel, 0, f"secret-type file; {'tracked by git' if tracked else 'not tracked by git'}; keys: {', '.join(keys[:20]) or 'not read'}",
                {"tracked": tracked, "key_names": keys[:50]}, relevant=True)

    def scan(self, rel: str, kind: str, text: str):
        if kind in ("sql", "dbt_macro", "dbt_model_sql", "notebook"):
            body = notebook_code(text) if kind == "notebook" else text
            for s in sqlscan.scan_sql(body):
                self.signal(rel, body, s, kind)
            for s in sqlscan.scan_dbt(body):
                self.signal(rel, body, s, kind)
        if kind in ("dbt_model_py", "python", "streamlit_app", "notebook"):
            body = notebook_code(text) if kind == "notebook" else text
            self.scan_python(rel, body, kind)
        if kind == "dbt_project":
            self.scan_dbt_project(rel, text)
        if kind == "dbt_schema":
            self.scan_dbt_schema(rel, text)
        if kind == "dbt_profile":
            self.scan_profile(rel, text)
        if kind == "terraform":
            for m in TF_RE.finditer(text):
                block, typ, nm = m.group(1), m.group(2), m.group(3) or m.group(2)
                window = text[m.end(): m.end() + 1500]
                span = bracket_body(text, m.end()) if block in ("resource", "data") else None
                detail = tf_detail(typ, text[span[0]:span[1]]) if span else {}
                # the line of the keyword: "^\s*" can also match the blank lines before the block
                self.ev(f"tf_{block}", f"{typ}.{nm}", rel, line_of(text, m.start(1)), m.group(0).strip() + " " + window[:120],
                        {"type": typ, "name": nm, **detail})
            self.scan_tf_links(rel, text)
        if kind == "ci_workflow":
            self.scan_workflow(rel, text)
        if kind == "dcm_manifest":
            self.scan_dcm_manifest(rel, text)
        if kind == "snowflake_project":
            self.ev("snowflake_project", rel, rel, 1, text[:200], {})
        if kind in ("dbt_model_py", "python", "streamlit_app"):
            for m in sqlscan.CONFLICT_RE.finditer(text):
                self.ev("conflict_marker", rel, rel, line_of(text, m.start()), m.group(0), {}, relevant=True)

    def scan_branches(self, current: str):
        """Scan the files that a named branch changes, without a checkout. Location: repo@branch:path:line."""
        base = self.name
        for extra in self.cfg.get("branches", []):
            ref = extra if "/" in extra else f"origin/{extra}"
            if not self.git("rev-parse", "--verify", "--quiet", ref, ok_codes=(0, 1)).out.strip():     # exit 1: no such ref
                self.ev("repo_branch_missing", f"{base}@{extra}", ".", 0, f"branch {extra} not found", relevant=True)
                continue
            # deleted files are left out, so that a failed read of a listed file is a real failure
            listing = self.git("diff", "--name-only", "--diff-filter=d", f"{current}...{ref}")
            changed = [p for p in listing.out.splitlines() if p.strip()]
            self.name = f"{base}@{extra}"
            scanned = 0
            for rel in changed:
                if any(rel.startswith(e) or f"/{e}" in f"/{rel}" for e in self.excludes) or Path(rel).suffix.lower() not in TEXT_EXT:
                    continue
                shown = self.git("show", f"{ref}:{rel}")
                if not shown.ok or not shown.out:
                    continue          # a failed read is recorded; an empty file has nothing to scan
                text = shown.out
                kind = classify(rel, text)
                if kind == "secret_file":
                    continue
                self.scan(rel, kind, text)
                scanned += 1
            self.name = base
            self.ev("repo_branch_scanned", f"{base}@{extra}", ".", 0, f"{scanned} of {len(changed)} changed files scanned on {extra}",
                    {"changed_files": len(changed), "scanned": scanned, "ref": ref}, relevant=True)

    def signal(self, rel: str, body: str, s: sqlscan.Signal, file_kind: str):
        ln = line_of(body, s.offset)
        line = body.splitlines()[ln - 1] if ln - 1 < len(body.splitlines()) else ""
        attrs = dict(s.attrs, file_kind=file_kind)
        relevant = True if s.kind == "conflict_marker" else None
        self.ev(s.kind, s.subject, rel, ln, line, attrs, relevant)

    def scan_python(self, rel: str, text: str, kind: str):
        # Module-level string constants, used to fill f-string placeholders in SQL text.
        consts = dict(re.findall(r"""(?m)^\s*([A-Z][A-Z0-9_]*)\s*=\s*['"]([^'"{}]+)['"]\s*$""", text))
        file_rel = None
        for k, rx in PY_PATTERNS:
            for m in rx.finditer(text):
                ln = line_of(text, m.start())
                line = text.splitlines()[ln - 1] if ln - 1 < len(text.splitlines()) else ""
                if k == "sql_string":
                    body = re.sub(r"\{([A-Za-z_]\w*)\}", lambda x: consts.get(x.group(1), x.group(0)), m.group(2))
                    if sqlscan.looks_like_cypher(body):
                        continue      # a graph query, not SQL
                    for s in sqlscan.scan_sql(body):
                        if s.kind in ("ddl", "copy_into", "dml_write", "reads", "stage_ref", "drop"):
                            self.ev(s.kind, s.subject, rel, ln, line, dict(s.attrs, file_kind=kind, embedded=True))
                    continue
                subject = m.group(1) if m.groups() else m.group(0)
                if k == "dbt_source_py":
                    subject = f"{m.group(1)}.{m.group(2)}"
                # A graph statement seldom names a seed keyword on its own line: in a file that does, it is part of the pipeline.
                graph = k in ("graph_write", "graph_driver") or (k == "py_import" and subject == "neo4j")
                if graph and file_rel is None:
                    file_rel = bool(self.rel(rel) or self.rel(text))
                self.ev(k, subject, rel, ln, line, {"file_kind": kind}, True if graph and file_rel else None)
        # A constant that reads an environment variable, for example a bucket name that Terraform sets.
        for m in ENV_READ_RE.finditer(text):
            self.ev("py_env_read", m.group(1), rel, line_of(text, m.start(1)), m.group(0).strip(),
                    {"env": m.group(2) or m.group(3) or m.group(4), "file_kind": kind})
        for w in s3_writes(text):
            where = w["bucket"] or "${" + w["bucket_expr"] + "}"
            self.ev("s3_write", f"s3://{where}/{w['key_prefix'] or ''}", rel, line_of(text, w.pop("offset")),
                    f"{w['call']}(bucket={w['bucket_expr']}, key={w['key_template'] or w['key_expr']})", dict(w, file_kind=kind))

    def scan_tf_links(self, rel: str, text: str):
        """The Terraform facts that link code to storage: Lambda environment variables, locals and schedule targets."""
        for m in TF_RE.finditer(text):
            typ, nm = m.group(2), m.group(3) or m.group(2)
            span = bracket_body(text, m.end()) if m.group(1) == "resource" else None
            if not span:
                continue
            body = text[span[0]:span[1]]
            if typ == "aws_lambda_function":
                fn = re.search(r'(?m)^\s*function_name\s*=\s*"([^"]+)"', body)
                handler = re.search(r'(?m)^\s*handler\s*=\s*"([^"]+)"', body)
                art = re.search(r'(?m)^\s*(?:s3_key|filename|image_uri)\s*=\s*"([^"]+)"', body)
                # the code artifact, for example DocListS3Writer from ".../DocListS3Writer-${version}.zip"
                artifact = re.split(r"[-_.]?\$\{|\.zip$", art.group(1).rsplit("/", 1)[-1])[0] or None if art else None
                env = re.search(r"(?m)^\s*environment\s*\{", body)
                vs = re.search(r"variables\s*=\s*\{", body[env.end():]) if env else None
                vspan = bracket_body(body, env.end() + vs.end() - 1) if vs else None
                for off, var, value in top_level_assignments(body[vspan[0]:vspan[1]]) if vspan else []:
                    ref = re.fullmatch(r"local\.([\w\-]+)", value)
                    self.ev("tf_lambda_env", f"{typ}.{nm}.{var}", rel, line_of(text, span[0] + vspan[0] + off), f"{var} = {value}"[:300],
                            {"lambda": nm, "var": var, "value": value[:300], "values": hcl_values(value), "ref": f"local.{ref.group(1)}" if ref else None,
                             "function_name": fn.group(1) if fn else None, "handler": handler.group(1) if handler else None, "artifact": artifact})
            elif typ in ("aws_scheduler_schedule", "aws_cloudwatch_event_target"):
                sched = re.search(r"(?m)^\s*schedule_expression\s*=\s*(.+?)\s*$", body)
                for t in sorted(set(re.findall(r"\barn\s*=\s*aws_lambda_function\.([\w\-]+)\.arn", body))):
                    self.ev("tf_schedule_target", f"{typ}.{nm}", rel, line_of(text, m.start(1)), m.group(0).strip() + " " + " ".join(body.split())[:200],
                            {"resource_type": typ, "target_type": "aws_lambda_function", "target": t,
                             "schedule_expression": sched.group(1) if sched else None, "for_each": bool(re.search(r"(?m)^\s*for_each\s*=", body))})
        for m in re.finditer(r"(?m)^\s*locals\s*\{", text):
            span = bracket_body(text, m.end() - 1)
            for off, name, value in top_level_assignments(text[span[0]:span[1]]) if span else []:
                if hcl_values(value):
                    self.ev("tf_local", f"local.{name}", rel, line_of(text, span[0] + off), f"{name} = {value}"[:300],
                            {"name": name, "value": value[:300], "values": hcl_values(value)})

    def scan_dbt_project(self, rel: str, text: str):
        try:
            d = yaml.safe_load(text) or {}
        except Exception as e:
            self.ev("parse_error", rel, rel, 1, str(e), {})
            return
        self.ev("dbt_project", d.get("name", rel), rel, 1, f"name={d.get('name')} profile={d.get('profile')}",
                {"name": d.get("name"), "profile": d.get("profile"), "model_paths": d.get("model-paths"),
                 "vars": {k: mask(str(v), 160) for k, v in (d.get("vars") or {}).items()}, "models_config": d.get("models"),
                 "on_run_start": d.get("on-run-start"), "on_run_end": d.get("on-run-end")}, relevant=True)
        lines = text.splitlines()
        for key, val in (d.get("vars") or {}).items():
            ref_type = next((t for t in ("integration", "secret", "role", "warehouse", "database", "schema", "uri", "url") if t in key.lower()), None)
            if not ref_type or not isinstance(val, str):
                continue
            ln = next((i for i, l in enumerate(lines, 1) if re.match(rf"\s*{re.escape(key)}\s*:", l)), 1)
            name = val.strip()
            is_function = name.endswith("()")
            self.ev("config_ref", name.rstrip("()"), rel, ln, f"{key}: {name}",
                    {"key": key, "ref_type": "function" if is_function else ref_type, "via": "dbt vars"}, relevant=True)

    def scan_dbt_schema(self, rel: str, text: str):
        try:
            d = yaml.safe_load(text) or {}
        except Exception as e:
            self.ev("parse_error", rel, rel, 1, mask(str(e)), {})
            return
        lines = text.splitlines()

        def find_line(token: str) -> int:
            for i, l in enumerate(lines, 1):
                if re.search(rf"name:\s*['\"]?{re.escape(token)}['\"]?\s*$", l):
                    return i
            return 1
        for src in d.get("sources") or []:
            for t in src.get("tables") or []:
                tname = t.get("name") if isinstance(t, dict) else t
                tests = sum(len(c.get("tests") or c.get("data_tests") or []) for c in (t.get("columns") or []) if isinstance(c, dict)) if isinstance(t, dict) else 0
                self.ev("dbt_source_def", f"{src.get('name')}.{tname}", rel, find_line(tname),
                        f"source {src.get('name')} table {tname} database={src.get('database')} schema={src.get('schema')}",
                        {"source": src.get("name"), "table": tname, "database": src.get("database"), "schema": src.get("schema", src.get("name")),
                         "identifier": t.get("identifier") if isinstance(t, dict) else None, "freshness": bool(src.get("freshness") or (isinstance(t, dict) and t.get("freshness"))),
                         "column_tests": tests, "loaded_at_field": src.get("loaded_at_field")})
        for mdl in d.get("models") or []:
            cols = mdl.get("columns") or []
            tests = sum(len(c.get("tests") or c.get("data_tests") or []) for c in cols if isinstance(c, dict)) + len(mdl.get("tests") or mdl.get("data_tests") or [])
            self.ev("dbt_model_def", mdl.get("name", "?"), rel, find_line(mdl.get("name", "?")),
                    f"model {mdl.get('name')}: {len(cols)} columns documented, {tests} tests, contract={bool((mdl.get('config') or {}).get('contract'))}",
                    {"columns": len(cols), "tests": tests, "contract": bool((mdl.get("config") or {}).get("contract"))})

    def scan_profile(self, rel: str, text: str):
        try:
            d = yaml.safe_load(text) or {}
        except Exception:
            return
        for prof, body in d.items():
            if not isinstance(body, dict):
                continue
            for tgt, out in (body.get("outputs") or {}).items():
                safe = {k: v for k, v in out.items() if k in ("type", "account", "role", "database", "warehouse", "schema", "authenticator", "threads")}
                safe["profile"] = prof
                safe["is_default_target"] = tgt == body.get("target")
                self.ev("db_connection_profile", f"{prof}.{tgt}", rel, 1, " ".join(f"{k}={v}" for k, v in safe.items()), safe, relevant=True)
                for t in ("role", "warehouse"):
                    if out.get(t):
                        self.ev("config_ref", str(out[t]), rel, 1, f"{prof}.{tgt} {t}: {out[t]}",
                                {"key": f"{prof}.{tgt}.{t}", "ref_type": t, "via": "dbt profile"}, relevant=True)

    def scan_workflow(self, rel: str, text: str):
        try:
            d = yaml.safe_load(text) or {}
        except Exception:
            return
        on = d.get(True, d.get("on"))
        runs = re.findall(r"(?m)^\s*(?:-\s*)?run:\s*\|?\s*(.+)$", text)
        tools = sorted({t for t in ("dbt", "snow", "terraform", "python", "pytest", "sqlfluff", "trivy") if re.search(rf"\b{t}\b", text)})
        self.ev("ci_workflow", d.get("name", rel), rel, 1, f"triggers={list(on) if isinstance(on, dict) else on}; tools={tools}",
                {"triggers": list(on) if isinstance(on, dict) else on, "jobs": list((d.get("jobs") or {}).keys()), "tools": tools, "run_lines": [mask(r, 120) for r in runs[:10]]}, relevant=True)

    def scan_dcm_manifest(self, rel: str, text: str):
        try:
            d = yaml.safe_load(text) or {}
        except Exception:
            return
        for tname, t in (d.get("targets") or {}).items():
            self.ev("dcm_target", tname, rel, 1, f"{tname}: account={t.get('account_identifier')} project={t.get('project_name')}",
                    {"account": t.get("account_identifier"), "project": t.get("project_name"), "owner": t.get("project_owner")}, relevant=True)


ORCHESTRATOR_IMPORTS = ("airflow", "dagster", "prefect")


def searched_none(log: EvidenceLog, inventory: list[dict]) -> None:
    """Record absences that matter: each record says what was searched and found nothing.

    Only three are recorded, because each one changes the plan: tests, freshness, and
    anything that runs the pipeline.
    """
    items = list(log.items.values())
    projects = [e for e in items if e.kind == "dbt_project"]
    workflows = [e for e in items if e.kind == "ci_workflow"]
    for p in projects:
        repo = p.location.split(":", 1)[0].split("@", 1)[0]
        in_repo = [e for e in items if e.location.split(":", 1)[0].split("@", 1)[0] == repo]
        model_tests = sum((e.attrs or {}).get("tests", 0) for e in in_repo if e.kind == "dbt_model_def")
        source_tests = sum((e.attrs or {}).get("column_tests", 0) for e in in_repo if e.kind == "dbt_source_def")
        inv = next((r for r in inventory if r.get("name") == repo), {})
        test_files = [f["path"] for f in inv.get("files", []) if f["path"].startswith("tests/") and f["path"].endswith(".sql")]
        if model_tests + source_tests + len(test_files) == 0:
            log.add(Evidence("repo", "searched_none", f"dbt tests in {p.subject}", f"{repo}:.:0",
                             "no tests on models or sources in schema files, and no SQL tests in tests/",
                             {"what": "dbt tests", "project": p.subject, "searched": ["models/**/*.yml tests", "sources tests", "tests/*.sql"]}, True))
        if not any((e.attrs or {}).get("freshness") for e in in_repo if e.kind == "dbt_source_def"):
            log.add(Evidence("repo", "searched_none", f"source freshness in {p.subject}", f"{repo}:.:0",
                             "no freshness block on any dbt source",
                             {"what": "dbt source freshness", "project": p.subject, "searched": ["sources in models/**/*.yml"]}, True))
        runners = [w for w in workflows if any(t in ((w.attrs or {}).get("tools") or []) for t in ("dbt", "snow"))
                   and w.location.split(":", 1)[0].split("@", 1)[0] == repo]
        sched = [e for e in in_repo if e.kind == "py_import" and e.subject.split(".")[0] in ORCHESTRATOR_IMPORTS]
        if not runners and not sched:
            log.add(Evidence("repo", "searched_none", f"orchestration of {p.subject}", f"{repo}:.:0",
                             f"no CI workflow in the repo runs dbt or the Snowflake CLI; no scheduler import ({', '.join(ORCHESTRATOR_IMPORTS)})",
                             {"what": "orchestration", "project": p.subject, "searched": [".github/workflows", "python imports"],
                              "workflows_in_scope": len(workflows)}, True))


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    scope = ws.scope()
    rel = Relevance(scope["seeds"]["keywords"])
    log = EvidenceLog(ws.path("evidence", "repo.jsonl"))
    inventory = []
    for repo in scope["repositories"]:
        sc = RepoScanner(repo, rel, scope["exclude_paths"], log)
        info = sc.run()
        info["role_hint"] = repo.get("role_hint")
        inventory.append(info)
        print(f"{repo['name']}: {info.get('file_count', 0)} files, kinds={info.get('kinds', {})}")
    searched_none(log, inventory)
    log.write()
    Run(ws).write("repo_inventory.json", inventory)
    kinds = Counter(e.kind for e in log.items.values())
    rel_count = sum(1 for e in log.items.values() if e.relevant)
    print(f"evidence: {len(log.items)} records ({rel_count} relevant). top kinds: {kinds.most_common(12)}")
    failed_reads = sum(len(repo.get("git_failures") or []) for repo in inventory)
    if failed_reads:
        print(f"Error: repository discovery is incomplete: {failed_reads} Git reads failed.", file=sys.stderr)
    return 1 if failed_reads else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
