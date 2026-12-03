#!/usr/bin/env python3
"""Run the conformance checks in checks/repo_catalogue.yml against the target dbt repository.

usage: check_repo.py <system> [--workspace <dir>] [--repo <dir>] [--strict]

Reads   SCOPE.yml (target.repository.path), and the files of the target repository
Writes  conformance.json   one result for each check: fired, pass or not_applicable
        CONFORMANCE.md     a short report of the results

The checks read the files of the repository only. They do not connect to a database.
--repo gives the repository folder. Then SCOPE.yml is optional. The script writes the results
only when the run folder exists. If not, it only prints them.
--strict: exit 1 when a check fired, for a CI job. Exit 2 when the catalogue names a function that does not exist.
Other scripts can import check(repo) to get the results.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import packs  # noqa: E402
from pipewright.core import PLUGIN_ROOT, opt, same_path, target_repo, workspace_from_args  # noqa: E402
from pipewright.run import Run  # noqa: E402

import yaml  # noqa: E402

CATALOGUE = PLUGIN_ROOT / "checks" / "repo_catalogue.yml"
SKIP_DIRS = {"target", "dbt_packages", "logs", ".venv", "node_modules", ".git"}
MODEL_EXTS = (".sql", ".py")
YAML_EXTS = (".yml", ".yaml")
LAYERS = {"source": "src_", "stage": "stg_", "intermediate": "int_"}
SEMANTIC = "semantic"

COPY_RE = re.compile(r"(?i)\bcopy\s+into\b")
SOURCE_RE = re.compile(r"\bsource\s*\(")
REF_RE = re.compile(r"\bref\s*\(")
SELECT_STAR_RE = re.compile(r"(?i)\bselect\s+(?:distinct\s+)?(?:\w+\.)?\*")
JOIN_RE = re.compile(r"(?i)\bjoin\b")
WHERE_RE = re.compile(r"(?i)\bwhere\b")
MACRO_RE = re.compile(r"\{%-?\s*macro\s+(\w+)\s*\(")
DB_RE = re.compile(r"(?i)\b[A-Z][A-Z0-9_]*_DB\b")
DDL_RE = re.compile(r"(?i)\bcreate\s+(or\s+replace\s+)?(storage\s+integration|integration|stage|role|warehouse|network\s+rule|secret)\b")
GRANT_RE = re.compile(r"(?im)^[ \t]*grant\s")
MATURITY_RE = re.compile(r"(?i)\b(prototype|sandpit|pilot|production)\b")
HOOK_KEYS = {"pre_hook", "post_hook"}
RAW_VAR_RE = re.compile(r"""\bvar\s*\(\s*['"](\w*raw\w*)['"]""", re.I)
STATUS_WORDS = ("loaded", "unchanged", "failed", "rejected")
STATUS_READ_RE = re.compile(r"(?i)\bstatus\s*(?:=|<>|!=|\bin\s*\()\s*'(?:" + "|".join(STATUS_WORDS) + r")'")
SET_STATUS_RE = re.compile(r"\bset\s+[\w.]*$")
SOURCE_IN_MACRO_RE = re.compile(r"\w+\s*\(\s*(?:[^()]*,\s*)?source\s*\(")
TYPED_COLUMN_RE = re.compile(r"(?i)\s*\"?\w+\"?\s+(?:varchar|string|text|char|number|numeric|decimal|int|integer|bigint|"
                             r"float|double|boolean|date|time|timestamp\w*|variant|object|array)\b")
PYTEST_RE = re.compile(r"\bpytest\b|\bunittest\b")

JINJA_COMMENT_RE = re.compile(r"\{#.*?#\}", re.S)
JINJA_RE = re.compile(r"\{#.*?#\}|\{\{.*?\}\}|\{%.*?%\}", re.S)
PY_COMMENT_RE = re.compile(r"#[^\n]*")


# ------------------------------------------------------------------ text helpers

def _blank(m: re.Match) -> str:
    """Spaces for the matched text. The newlines stay, so that the line numbers do not change."""
    return re.sub(r"[^\n]", " ", m.group(0))


def strip_jinja_comments(text: str) -> str:
    return JINJA_COMMENT_RE.sub(_blank, text)


def strip_jinja(text: str) -> str:
    return JINJA_RE.sub(_blank, text)


def strip_sql_comments(text: str, strings: bool = False) -> str:
    """The text with -- and /* */ comments made blank. A comment marker in a string literal stays.

    With strings=True, the content of each string literal is made blank too.
    """
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n:
                if text[j] == c:
                    if j + 1 < n and text[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            lit = text[i:j + 1]
            out.append(c + re.sub(r"[^\n]", " ", lit[1:-1]) + lit[-1:] if strings and len(lit) > 1 else lit)
            i = j + 1
        elif text.startswith("--", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", text[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def line_at(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def name_line(text: str, name: str) -> int:
    """The line of the first "- name: <name>" in a YAML file, or 1."""
    m = re.search(rf"^[ \t]*-[ \t]*name:[ \t]*['\"]?{re.escape(str(name))}['\"]?[ \t]*(#.*)?$", text, re.M)
    return line_at(text, m.start()) if m else 1


def first_line(text: str, pattern: re.Pattern) -> int:
    m = pattern.search(text)
    return line_at(text, m.start()) if m else 1


def item(path: str, line: int, detail: str) -> dict:
    return {"path": path, "line": line, "detail": detail}


def result(status: str, detail: str, items: list[dict] | None = None) -> dict:
    return {"status": status, "detail": detail, "items": items or []}


def verdict(items: list[dict], fired: str, passed: str) -> dict:
    return result("fired", f"{len(items)} {fired}", items) if items else result("pass", passed)


# ------------------------------------------------------------------ repository

class Repo:
    """The files of a repository, without the build, package and tool folders."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.files: list[str] = []
        for d, dirs, files in os.walk(self.root):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
            rel = Path(d).relative_to(self.root).as_posix()
            self.files += sorted(f if rel == "." else f"{rel}/{f}" for f in files)
        self._text: dict[str, str] = {}
        self._yaml: dict[str, object] = {}

    def text(self, rel: str) -> str:
        if rel not in self._text:
            self._text[rel] = (self.root / rel).read_text(encoding="utf-8", errors="replace")
        return self._text[rel]

    def yaml(self, rel: str):
        if rel not in self._yaml:
            try:
                self._yaml[rel] = yaml.safe_load(self.text(rel))
            except yaml.YAMLError:
                self._yaml[rel] = None
        return self._yaml[rel]

    def under(self, prefix: str, exts: tuple[str, ...]) -> list[str]:
        return [f for f in self.files if f.startswith(prefix) and f.lower().endswith(exts)]

    @property
    def models(self) -> list[str]:
        return self.under("models/", MODEL_EXTS)

    def code(self, rel: str) -> str:
        """The text of a model or macro file without its comments."""
        t = self.text(rel)
        return PY_COMMENT_RE.sub(_blank, t) if rel.endswith(".py") else strip_sql_comments(strip_jinja_comments(t))

    def yaml_lists(self, prefix: str, key: str):
        """(file, text, entry) for each entry of the list <key> in the YAML files under the prefix."""
        for rel in self.under(prefix, YAML_EXTS):
            data = self.yaml(rel)
            if isinstance(data, dict):
                for e in data.get(key) or []:
                    if isinstance(e, dict) and e.get("name"):
                        yield rel, self.text(rel), e

    def model_entries(self) -> dict[str, tuple[str, int, dict]]:
        out = {}
        for rel, text, e in self.yaml_lists("models/", "models"):
            out.setdefault(str(e["name"]), (rel, name_line(text, e["name"]), e))
        return out


def stem(rel: str) -> str:
    return Path(rel).stem


def layer_of(rel: str) -> str:
    parts = rel.split("/")
    return parts[1] if len(parts) > 2 else ""


def walk_hooks(data, path=""):
    """(key path, hook SQL) for each pre_hook or post_hook in a YAML value."""
    if isinstance(data, dict):
        for k, v in data.items():
            key = str(k).lstrip("+").replace("-", "_")
            here = f"{path}.{k}" if path else str(k)
            if key in HOOK_KEYS:
                for s in v if isinstance(v, list) else [v]:
                    s = s.get("sql") if isinstance(s, dict) else s
                    if isinstance(s, str):
                        yield here, s
            else:
                yield from walk_hooks(v, here)
    elif isinstance(data, list):
        for v in data:
            yield from walk_hooks(v, path)


# ------------------------------------------------------------------ checks

def load_only_in_run_operation(r: Repo) -> dict:
    yml = r.under("models/", YAML_EXTS)
    project = "dbt_project.yml" in r.files
    if not r.models and not project and not yml:
        return result("not_applicable", "no models and no dbt_project.yml")
    items = []
    for m in r.models:
        t = r.code(m)
        items += [item(m, line_at(t, x.start()), "COPY INTO in a model or its config hook") for x in COPY_RE.finditer(t)]
    for rel in (["dbt_project.yml"] if project else []) + yml:
        for key, sql in walk_hooks(r.yaml(rel)):
            if COPY_RE.search(sql):
                items.append(item(rel, first_line(r.text(rel), COPY_RE), f"the hook {key} runs COPY INTO"))
    return verdict(items, "COPY INTO outside the load macro", "no model or hook runs COPY INTO")


def source_model_reads_only_source(r: Repo) -> dict:
    if not r.models:
        return result("not_applicable", "no models yet")
    items = []
    for m in r.models:
        t = r.code(m)
        if layer_of(m) == "source":
            if not SOURCE_RE.search(t):
                items.append(item(m, 1, "a source model that does not call source()"))
            items += [item(m, line_at(t, x.start()), "a source model that calls ref()") for x in REF_RE.finditer(t)]
        else:
            items += [item(m, line_at(t, x.start()), "a model outside models/source/ that calls source()") for x in SOURCE_RE.finditer(t)]
    return verdict(items, "layer breaks", f"{len(r.models)} models: only the source layer reads a source")


def source_model_is_thin(r: Repo) -> dict:
    models = [m for m in r.models if layer_of(m) == "source" and m.endswith(".sql")]
    if not models:
        return result("not_applicable", "no SQL models in models/source/ yet")
    items = []
    for m in models:
        t = strip_sql_comments(strip_jinja(r.text(m)), strings=True)
        for pattern, what in ((SELECT_STAR_RE, "SELECT *"), (JOIN_RE, "a JOIN"), (WHERE_RE, "a WHERE clause")):
            items += [item(m, line_at(t, x.start()), f"{what} in a source model") for x in pattern.finditer(t)]
    return verdict(items, "source model statements that are not thin", f"{len(models)} source models: no SELECT *, JOIN or WHERE")


def model_name_matches_layer(r: Repo) -> dict:
    if not r.models:
        return result("not_applicable", "no models yet")
    items = []
    for m in r.models:
        layer, name = layer_of(m), stem(m)
        if layer in LAYERS:
            if not name.startswith(LAYERS[layer]):
                items.append(item(m, 1, f"{name} is in models/{layer}/ and does not start with {LAYERS[layer]}"))
        elif layer == SEMANTIC:
            if name.startswith(tuple(LAYERS.values())):
                items.append(item(m, 1, f"{name} is in models/{SEMANTIC}/ and starts with the prefix of another layer"))
        else:
            items.append(item(m, 1, f"unknown layer folder: models/{layer or ''}"))
    return verdict(items, "model names that do not agree with the layer", f"{len(r.models)} models: each name agrees with its layer")


def _has_tests(e: dict) -> bool:
    if e.get("data_tests") or e.get("tests"):
        return True
    return any(isinstance(c, dict) and (c.get("data_tests") or c.get("tests")) for c in e.get("columns") or [])


def _enforced(e: dict) -> bool:
    for c in ((e.get("config") or {}).get("contract"), e.get("contract")):
        if isinstance(c, dict) and c.get("enforced") is True:
            return True
    return False


def model_has_contract_and_tests(r: Repo) -> dict:
    if not r.models:
        return result("not_applicable", "no models yet")
    entries, items = r.model_entries(), []
    for m in r.models:
        name = stem(m)
        if name not in entries:
            items.append(item(m, 1, f"{name} has no entry in a YAML properties file"))
            continue
        rel, line, e = entries[name]
        if not _enforced(e):
            items.append(item(rel, line, f"{name} has no enforced contract"))
        if not _has_tests(e):
            items.append(item(rel, line, f"{name} has no test"))
    return verdict(items, "gaps in contracts or tests", f"{len(r.models)} models: each has an enforced contract and tests")


def model_has_description(r: Repo) -> dict:
    if not r.models:
        return result("not_applicable", "no models yet")
    entries, items = r.model_entries(), []
    for m in r.models:
        name = stem(m)
        if name not in entries:
            items.append(item(m, 1, f"{name} has no entry in a YAML properties file"))
            continue
        rel, line, e = entries[name]
        if not str(e.get("description") or "").strip():
            items.append(item(rel, line, f"{name} has no description"))
    return verdict(items, "models without a description", f"{len(r.models)} models: each has a description")


def _setting(d, key: str) -> tuple[bool, object]:
    """(found, value) of a key on a source or a table, or in its config."""
    if not isinstance(d, dict):
        return False, None
    if key in d:
        return True, d[key]
    cfg = d.get("config")
    if isinstance(cfg, dict) and key in cfg:
        return True, cfg[key]
    return False, None


def _effective(src: dict, table: dict, key: str):
    found, v = _setting(table, key)
    return v if found else _setting(src, key)[1]


def source_has_freshness(r: Repo) -> dict:
    items, n = [], 0
    for rel, text, src in r.yaml_lists("models/", "sources"):
        for t in src.get("tables") or []:
            if not isinstance(t, dict) or not t.get("name"):
                continue
            n += 1
            what = f"{src['name']}.{t['name']}"
            if not _effective(src, t, "freshness"):
                items.append(item(rel, name_line(text, t["name"]), f"{what} has no freshness rule"))
            if not _effective(src, t, "loaded_at_field"):
                items.append(item(rel, name_line(text, t["name"]), f"{what} has no loaded_at_field"))
    if not n:
        return result("not_applicable", "no source tables")
    return verdict(items, "gaps in source freshness", f"{n} source tables: each has a freshness rule and a loaded_at_field")


def macro_file_per_macro(r: Repo) -> dict:
    documented = {str(e["name"]) for _, _, e in r.yaml_lists("macros/", "macros")}
    items, n = [], 0
    for rel in r.under("macros/", (".sql",)):
        t = strip_jinja_comments(r.text(rel))
        for x in MACRO_RE.finditer(t):
            n += 1
            name, line = x.group(1), line_at(t, x.start())
            if name != stem(rel):
                items.append(item(rel, line, f"the macro {name} is in the file {stem(rel)}.sql"))
            if name not in documented:
                items.append(item(rel, line, f"the macro {name} has no entry in a macros YAML file"))
    if not n:
        return result("not_applicable", "no macros")
    return verdict(items, "gaps in macro files or macro documentation", f"{n} macros: each is in its own file and documented")


def _model_and_macro_sql(r: Repo) -> list[str]:
    return r.under("models/", (".sql",)) + r.under("macros/", (".sql",))


def no_hard_coded_database(r: Repo) -> dict:
    files = _model_and_macro_sql(r)
    if not files:
        return result("not_applicable", "no SQL in models/ or macros/")
    items = []
    for rel in files:
        t = strip_sql_comments(strip_jinja(r.text(rel)))
        items += [item(rel, line_at(t, x.start()), f"{x.group(0)} is a database name outside Jinja") for x in DB_RE.finditer(t)]
    return verdict(items, "hard-coded database names", f"{len(files)} SQL files: no hard-coded database name")


def no_ddl_for_platform_objects(r: Repo) -> dict:
    files = _model_and_macro_sql(r)
    if not files:
        return result("not_applicable", "no SQL in models/ or macros/")
    items = []
    for rel in files:
        t = strip_sql_comments(strip_jinja_comments(r.text(rel)))
        items += [item(rel, line_at(t, x.start()), f"CREATE {x.group(2).upper()}: Terraform owns this object") for x in DDL_RE.finditer(t)]
        items += [item(rel, line_at(t, x.start()), "GRANT: Terraform owns the grants") for x in GRANT_RE.finditer(t)]
    return verdict(items, "statements that make platform objects", f"{len(files)} SQL files: no DDL for platform objects")


def codeowners_present(r: Repo) -> dict:
    found = [f for f in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS") if f in r.files]
    if found:
        return result("pass", f"{found[0]} exists")
    return result("fired", "no CODEOWNERS file", [item(".github/CODEOWNERS", 0, "no CODEOWNERS file in .github/, the root or docs/")])


def pr_template_has_test_plan(r: Repo) -> dict:
    templates = [f for f in r.files if f.lower() == ".github/pull_request_template.md"
                 or (f.lower().startswith(".github/pull_request_template/") and f.lower().endswith(".md") and f.count("/") == 2)]
    if not templates:
        return result("fired", "no pull request template", [item(".github/pull_request_template.md", 0, "no pull request template")])
    with_plan = [f for f in templates if "test plan" in r.text(f).lower()]
    if with_plan:
        return result("pass", f"{with_plan[0]} has a test plan section")
    return result("fired", "no pull request template asks for a test plan",
                  [item(f, 1, "no 'test plan' in the template") for f in templates])


def _workflows(r: Repo) -> list[str]:
    return [f for f in r.files if f.startswith(".github/workflows/") and f.count("/") == 2 and f.lower().endswith(YAML_EXTS)]


def ci_builds_modified_and_dependants(r: Repo) -> dict:
    flows = _workflows(r)
    if not flows:
        return result("fired", "no GitHub workflow", [item(".github/workflows/", 0, "no GitHub workflow")])
    using = [f for f in flows if "state:modified+" in r.text(f)]
    if using:
        return result("pass", f"{using[0]} selects state:modified+")
    return result("fired", "no workflow selects state:modified+", [item(f, 1, "no state:modified+ selector") for f in flows])


def readme_states_maturity(r: Repo) -> dict:
    readme = next((f for f in r.files if f.lower() == "readme.md"), None)
    if not readme:
        return result("fired", "no README.md", [item("README.md", 0, "no README.md")])
    m = MATURITY_RE.search(r.text(readme))
    if m:
        return result("pass", f"{readme} says '{m.group(1)}' at line {line_at(r.text(readme), m.start())}")
    return result("fired", f"{readme} does not state the maturity",
                  [item(readme, 1, "no 'prototype', 'sandpit', 'pilot' or 'production'")])


def _sql_under(r: Repo, *prefixes: str) -> list[str]:
    return [f for p in prefixes for f in r.under(p, (".sql",))]


def raw_names_in_one_place(r: Repo) -> dict:
    files = _sql_under(r, "models/", "macros/", "tests/", "analyses/")
    if not files:
        return result("not_applicable", "no SQL in models/, macros/, tests/ or analyses/")
    users: dict[str, tuple[int, str]] = {}
    for rel in files:
        t = r.code(rel)
        m = RAW_VAR_RE.search(t)
        if m:
            users[rel] = (line_at(t, m.start()), m.group(1))
    macros = [f for f in users if f.startswith("macros/")]
    items = [item(f, line, f"reads var('{v}'): read a raw table or the manifest with source()")
             for f, (line, v) in users.items() if not f.startswith("macros/")]
    if len(macros) > 1:
        items += [item(f, users[f][0], f"builds raw names from var('{users[f][1]}'), as {len(macros) - 1} other macro files do: "
                                       "keep this in one raw location macro") for f in macros]
    where = f"only {macros[0]} builds raw names from a var" if macros else "no SQL builds a raw name from a var"
    return verdict(items, "places that build a raw object name as text", where)


def load_macro_has_tests(r: Repo) -> dict:
    files = r.under("macros/load/", (".sql",))
    if not files:
        return result("not_applicable", "no macros in macros/load/")
    tests = "\n".join(r.code(f) for f in r.under("tests/", (".sql", ".py")) if "load" in f[len("tests/"):].lower())
    items = []
    for rel in files:
        t = strip_jinja_comments(r.text(rel))
        found = [(x.group(1), line_at(t, x.start())) for x in MACRO_RE.finditer(t)]
        if found and not any(re.search(rf"\b{name}\b", tests) for name, _ in found):
            names = ", ".join(n for n, _ in found)
            items.append(item(rel, found[0][1], f"no load test in tests/ calls a macro of this file ({names})"))
    return verdict(items, "load macro files with no test", f"{len(files)} load macro files: a test calls each")


def status_words_in_one_module(r: Repo) -> dict:
    files = _sql_under(r, "macros/", "models/", "tests/")
    if not files:
        return result("not_applicable", "no SQL in macros/, models/ or tests/")
    hits = {}
    for rel in files:
        t = r.code(rel)
        for m in STATUS_READ_RE.finditer(t):
            if not SET_STATUS_RE.search(t, t.rfind("\n", 0, m.start()) + 1, m.start()):
                hits[rel] = line_at(t, m.start())
                break
    if len(hits) <= 1:
        where = f"only {next(iter(hits))} reads the status words" if hits else "no SQL reads the manifest status words"
        return result("pass", where)
    items = [item(f, line, f"reads the manifest status words, as {len(hits) - 1} other files do: "
                           "read the file state from one model or macro") for f, line in hits.items()]
    return result("fired", f"{len(hits)} files read the manifest status words", items)


def singular_test_reads_no_raw_table(r: Repo) -> dict:
    tests = [f for f in r.under("tests/", (".sql",)) if not f.startswith("tests/generic/")]
    if not tests:
        return result("not_applicable", "no singular tests")
    items = []
    for rel in tests:
        t = r.code(rel)
        through = {m.end() for m in SOURCE_IN_MACRO_RE.finditer(t)}
        items += [item(rel, line_at(t, x.start()), "reads a source directly: test the model that reads it, "
                                                     "or pass the source to the module that owns the rule")
                  for x in SOURCE_RE.finditer(t) if x.end() not in through]
        items += [item(rel, line_at(t, x.start()), f"reads a raw table through var('{x.group(1)}')") for x in RAW_VAR_RE.finditer(t)]
    return verdict(items, "singular test reads of a raw table", f"{len(tests)} singular tests: none reads a raw table directly")


RAW_DDL_RE = re.compile(r"(?is)\bcreate\s+(?:or\s+replace\s+)?(?:transient\s+|temporary\s+)?table\s+(?:if\s+not\s+exists\s+)?"
                        r"((?:\{\{.*?\}\}|[^\s(])*)\s*\(")


def raw_shape_declared_once(r: Repo) -> dict:
    files = r.under("macros/", (".sql",)) + r.under("scripts/", (".py", ".sql"))
    if not files:
        return result("not_applicable", "no macros or scripts")
    items = []
    for rel in files:
        text = r.text(rel)
        t = PY_COMMENT_RE.sub(_blank, text) if rel.endswith(".py") else strip_sql_comments(strip_jinja_comments(text))
        for x in RAW_DDL_RE.finditer(t):
            name = x.group(1)
            if not (rel.startswith("macros/load/") or re.search(r"(?i)raw|manifest|quarantine", name)):
                continue
            if TYPED_COLUMN_RE.match(t, x.end()):
                items.append(item(rel, line_at(t, x.start()), "a raw, manifest or quarantine table DDL with its columns typed here: "
                                                               "take the columns from the source YAML"))
    return verdict(items, "raw table shapes written outside the source YAML",
                   f"{len(files)} macro and script files: no raw table shape outside the source YAML")


def python_tests_run_in_ci(r: Repo) -> dict:
    tests = [f for f in r.under("tests/", (".py",)) if Path(f).name.startswith("test_") or f.endswith("_test.py")]
    if not tests:
        return result("not_applicable", "no Python tests in tests/")
    flows = _workflows(r)
    if not flows:
        return result("fired", "no GitHub workflow", [item(".github/workflows/", 0, f"{len(tests)} Python tests and no workflow")])
    using = [f for f in flows if PYTEST_RE.search(r.text(f))]
    if using:
        return result("pass", f"{using[0]} runs the Python tests")
    return result("fired", f"{len(tests)} Python tests and no workflow runs them",
                  [item(f, 1, "no pytest or unittest step") for f in flows])


FUNCTIONS = {f.__name__: f for f in (load_only_in_run_operation, source_model_reads_only_source, source_model_is_thin,
                                      model_name_matches_layer, model_has_contract_and_tests, model_has_description,
                                      source_has_freshness, macro_file_per_macro, no_hard_coded_database,
                                      no_ddl_for_platform_objects, codeowners_present, pr_template_has_test_plan,
                                      ci_builds_modified_and_dependants, readme_states_maturity,
                                      raw_names_in_one_place, load_macro_has_tests, status_words_in_one_module,
                                      singular_test_reads_no_raw_table, raw_shape_declared_once, python_tests_run_in_ci)}


# ------------------------------------------------------------------ run

def load_catalogue(path: Path | None = None, scope: dict | None = None, root: Path | None = None) -> list[dict]:
    """The checks of one catalogue file, or of the plugin catalogue merged with the content packs."""
    if path:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))["checks"]
    return packs.load("checks/repo_catalogue.yml", scope, root, base=CATALOGUE)["checks"]


def check(repo: Path, catalogue: Path | None = None, scope: dict | None = None, root: Path | None = None) -> list[dict]:
    """The result of each check of the catalogue on the repository. A check with no function gets status "error"."""
    r = Repo(Path(repo))
    out = []
    for chk in load_catalogue(catalogue, scope, root):
        head = {"check": chk["id"], "title": chk.get("title", ""), "severity": chk.get("severity"), "rules": chk.get("rules") or []}
        fn = FUNCTIONS.get(chk.get("function"))
        out.append({**head, **(fn(r) if fn else result("error", f"no function {chk.get('function')}"))})
    return out


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render(doc: dict) -> str:
    res = doc["results"]
    count = {s: sum(r["status"] == s for r in res) for s in ("fired", "pass", "not_applicable")}
    L = [f"# Conformance: {doc['repository']}", "",
         "For: the people who build the target repository, and the reviewers of its pull requests.", "",
         f"Repository: `{doc['path']}`. Checked at {doc['checked_at']}. Catalogue: `checks/repo_catalogue.yml`.", "",
         f"{len(res)} checks: {count['fired']} fired, {count['pass']} pass, {count['not_applicable']} not applicable.", "",
         "| Check | Rules | Status | Detail |", "|---|---|---|---|"]
    L += [f"| {r['check']} | {', '.join(r['rules'])} | {r['status']} | {_cell(r['detail'])} |" for r in res]
    fired = [r for r in res if r["status"] == "fired"]
    if fired:
        L += ["", "## Fired checks"]
        for r in fired:
            L += ["", f"### {r['check']}: {r['title']}", ""]
            L += [f"- `{i['path']}:{i['line']}` - {i['detail']}" for i in r["items"]]
    return "\n".join(L) + "\n"


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    rn = Run(ws)
    repo_arg = opt(argv, "--repo")
    scope = rn.require_scope() if repo_arg is None else rn.scope
    t = target_repo(scope) or {}
    if repo_arg:
        repo = Path(repo_arg).resolve()
        name = t["name"] if t.get("name") and t.get("path") and same_path(t["path"], repo) else repo.name
    else:
        if not t.get("path"):
            raise SystemExit("SCOPE.yml names no target repository path (target.repository.path). Give --repo <dir>.")
        repo, name = Path(t["path"]).resolve(), t.get("name") or Path(t["path"]).name
    if not repo.is_dir():
        raise SystemExit(f"No repository folder: {repo}")
    results = check(repo, scope=scope, root=ws.root)
    for r in results:
        print(f"{r['status']:>14}  {r['check']}: {r['detail'][:110]}")
    if any(r["status"] == "error" for r in results):
        print("The catalogue names a function that does not exist. No results are written.")
        return 2
    doc = {"repository": name, "path": str(repo), "catalogue": str(CATALOGUE),
           "packs": [str(f) for f in packs.files("checks/repo_catalogue.yml", scope, ws.root)[1:]],
           "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "results": results}
    if ws.dir.is_dir():
        rn.write("conformance.json", doc)
        rn.write_text("CONFORMANCE.md", render(doc))
        print(f"wrote {ws.file('conformance.json')} and CONFORMANCE.md")
    else:
        print(f"No run folder {ws.dir}: the results are not written.")
    return 1 if "--strict" in argv and any(r["status"] == "fired" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
