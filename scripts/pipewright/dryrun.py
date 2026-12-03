"""A dry run of a dbt macro: render it with Jinja and mock queries, and record the statements that it would run.

Nothing connects to a database. The mock answers are the case of a first load:
  - a header check (a query on infer_schema) finds no difference: [count 0, no note],
  - a count(*) query finds no rows (no earlier load of the file),
  - a query on metadata$file_content_key finds the file (its hash is "<file hash>"),
  - COPY INTO loads all rows ("<rows loaded>") with no error,
  - any other query returns no rows.
A dry run shows what the code would do. It does not prove that the load works: the file format,
the column order and the data are not checked.

The macro may use what dbt gives a run-operation: var(), run_query(), log(), return(),
exceptions.raise_compiler_error(), modules.re / modules.datetime and graph.sources. Nothing else is defined.
var() reads the variables: a vars file, or the vars of a dbt_project.yml (project_vars). graph.sources comes
from the dbt sources files (sources_graph), so a macro can read its tables and columns from a source.
"""
from __future__ import annotations

import datetime
import re
try:
    import zoneinfo
except ImportError:
    from backports import zoneinfo  # type: ignore

try:
    import jinja2
    import jinja2.runtime
except ImportError:   # the map still renders; the dry run says that Jinja is missing
    jinja2 = None


class DryRunError(Exception):
    pass


class _Return(Exception):
    pass


class _Result:
    def __init__(self, rows):
        self.rows = rows


class Scenario:
    """Mock answers for a dry run of a proposed load."""

    def __init__(self, landing: str = "", landing_paths: list[str] | None = None,
                 tables_exist: bool = True, manifest: list | None = None,
                 fail: list[str] | None = None, now: str | datetime.datetime | None = None):
        self.landing = landing or ""
        self.landing_paths = list(landing_paths or [])
        self.tables_exist = tables_exist
        self.manifest = list(manifest or [])
        self.fail = set(fail or [])
        self.now = now
        self.logs: list[str] = []
        self.warnings: list[str] = []

    def __call__(self, sql: str) -> list | None:
        s = sql.strip().lower()
        if s.startswith("desc stage"):
            url = self.landing if self.landing.endswith("/") else (self.landing + "/" if self.landing else "")
            return [["", "URL", "", f'["{url}"]']]
        if "information_schema.tables" in s:
            return [[1]] if self.tables_exist else [[0]]
        if s.startswith("list @"):
            m = re.match(r"(?is)^list\s+@[^\s/]+(?:/([^\s]*))?", sql.strip())
            prefix = m.group(1) if m and m.group(1) else ""
            url = self.landing if self.landing.endswith("/") else (self.landing + "/" if self.landing else "")
            rows = []
            for p in self.landing_paths:
                if p.startswith(prefix):
                    rows.append([f"{url}{p}", 1024, f"md5-{p}", "2026-10-27 00:00:00"])
            return rows
        if "from" in s and "manifest" in s and s.startswith("select"):
            return self.manifest
        if s.startswith("copy into") and "files" in s:
            fm = re.search(r"(?is)\bfiles\s*=\s*\((.*?)\)", sql)
            named = re.findall(r"'([^']*)'", fm.group(1)) if fm else []
            rows = []
            for f in named:
                failed = f in self.fail
                status = "LOAD_FAILED" if failed else "LOADED"
                err = "load failed" if failed else None
                rows.append({"file": f, "FILE": f, "status": status, "STATUS": status,
                             "rows_loaded": 0 if failed else 1, "ROWS_LOADED": 0 if failed else 1,
                             "errors_seen": 1 if failed else 0, "ERRORS_SEEN": 1 if failed else 0,
                             "first_error": err, "FIRST_ERROR": err})
            return rows
        return None


def _answer(sql: str) -> _Result:
    s = sql.strip().lower()
    if "infer_schema" in s:   # before count(*): the header check also counts its differences
        return _Result([[0, None]])
    if "count(*)" in s:
        return _Result([[0]])
    if "metadata$file_content_key" in s and s.startswith("select"):
        return _Result([["<file hash>"]])
    if s.startswith("copy into"):
        return _Result([{"rows_loaded": "<rows loaded>", "errors_seen": 0}])
    return _Result([])


def _raise(msg):
    raise DryRunError(str(msg))


def _return(value):
    raise _Return(value)


def project_vars(doc: dict) -> dict:
    """The variables of a vars file. A dbt_project.yml (it has "name" and "vars") gives its vars."""
    doc = doc if isinstance(doc, dict) else {}
    return doc["vars"] if "name" in doc and isinstance(doc.get("vars"), dict) else doc


def sources_graph(docs: list[dict]) -> dict:
    """graph.sources, as dbt gives it to a macro, from parsed dbt sources files (version: 2, sources:).

    One node for each source table: source_name, name, identifier, meta and config.meta, and the columns
    in file order, each with name, data_type, meta and config.meta. Other keys of the files are not used.
    """
    nodes = {}
    for doc in docs:
        for s in (doc or {}).get("sources") or [] if isinstance(doc, dict) else []:
            for t in s.get("tables") or []:
                cols = {}
                for c in t.get("columns") or []:
                    cols[c["name"]] = {"name": c["name"], "data_type": c.get("data_type"), "meta": c.get("meta") or {},
                                       "config": {"meta": (c.get("config") or {}).get("meta") or {}}}
                nodes[f"source.{s['name']}.{t['name']}"] = {
                    "source_name": s["name"], "name": t["name"], "identifier": t.get("identifier") or t["name"],
                    "meta": t.get("meta") or {}, "config": {"meta": (t.get("config") or {}).get("meta") or {}}, "columns": cols}
    return {"sources": nodes, "nodes": {}}


def run_macro(macro_text: str, variables: dict, call: str, answer=None, graph: dict | None = None,
              scenario: Scenario | None = None) -> list[str]:
    """The statements, in order, that `call` (for example "load_raw('2026-06-03')") would run.

    answer: an optional function of the SQL text. It gives the rows of that query, or None for the mock
    answer. A test uses it to play another case, for example a file whose header is not as expected.
    graph: graph.sources and graph.nodes for the macro (sources_graph). Default: no sources.
    scenario: an optional Scenario for mock answers, clock and log/warning capture.
    """
    if jinja2 is None:
        raise DryRunError("the dry run needs the Python package jinja2")
    if not re.fullmatch(r"\w+\([\w\s'\",.\[\]=-]*\)", call):
        raise DryRunError(f"the call is not one macro call: {call}")
    if scenario is not None and answer is None:
        answer = scenario
    if isinstance(answer, Scenario):
        scenario = answer
    env = jinja2.Environment(extensions=["jinja2.ext.do"])   # dbt also gives Undefined for a missing key
    statements: list[str] = []

    def run_query(sql):
        statements.append(re.sub(r"\n\s*\n", "\n", str(sql).strip()))
        rows = answer(str(sql)) if answer else None
        return _Result(rows) if rows is not None else _answer(str(sql))

    def warn(msg):
        if scenario is not None:
            scenario.warnings.append(str(msg))

    def log(msg="", *a, **k):
        if scenario is not None:
            scenario.logs.append(str(msg))
        return ""

    class _Pytz:
        @staticmethod
        def timezone(name: str):
            return zoneinfo.ZoneInfo(name)

    fixed_now = scenario.now if scenario else None
    if isinstance(fixed_now, str):
        fixed_dt = datetime.datetime.fromisoformat(fixed_now)
    elif isinstance(fixed_now, datetime.datetime):
        fixed_dt = fixed_now
    else:
        fixed_dt = None

    class _FakeDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            if fixed_dt is not None:
                return fixed_dt.astimezone(tz) if tz and fixed_dt.tzinfo else fixed_dt
            return datetime.datetime.now(tz)

    exceptions = type("E", (), {"raise_compiler_error": staticmethod(_raise), "warn": staticmethod(warn)})
    modules = type("M", (), {
        "re": re, "pytz": _Pytz,
        "datetime": type("D", (), {
            "datetime": _FakeDateTime,
            "date": datetime.date,
            "time": datetime.time,
            "timedelta": datetime.timedelta,
            "timezone": datetime.timezone,
        }),
    })

    ctx = {"var": lambda k, d=None: variables.get(k, d), "run_query": run_query, "log": log,
           "exceptions": exceptions, "modules": modules, "return": _return,
           "graph": graph or {"sources": {}, "nodes": {}}}
    # dbt's return(): a macro gives the value. A Jinja macro gives its text, so the call catches _Return.
    orig = jinja2.runtime.Macro._invoke

    def invoke(self, arguments, autoescape):
        try:
            return orig(self, arguments, autoescape)
        except _Return as r:
            return r.args[0]
    jinja2.runtime.Macro._invoke = invoke
    try:
        env.from_string(macro_text + "\n{{ " + call + " }}").render(**ctx)
    except jinja2.TemplateError as e:
        raise DryRunError(f"the macro does not render: {e}") from e
    finally:
        jinja2.runtime.Macro._invoke = orig
    return statements


COPY_RE = re.compile(r"(?is)^copy into\s+(\S+)\s*\(([^)]*)\)\s*from\s*\(\s*select\s+(.*?)\s+from\s+(@\S+)\s*\)")


def copy_columns(sql: str) -> dict | None:
    """A COPY INTO with a transform: the table, the stage path, and the value of each column that does not come
    from the file ($1, $2 ...), for example {"BATCH_ID": "'2026-06-03'", "SOURCE_FILE": "metadata$filename"}."""
    m = COPY_RE.match(sql.strip())
    if not m:
        return None
    cols = [c.strip() for c in m.group(2).split(",")]
    exprs, depth, cur = [], 0, ""
    for ch in m.group(3):
        if ch == "," and depth == 0:
            exprs.append(cur.strip())
            cur = ""
            continue
        depth += (ch == "(") - (ch == ")")
        cur += ch
    exprs.append(cur.strip())
    added = {c: e for c, e in zip(cols, exprs) if not re.fullmatch(r"\$\d+", e)}
    out = {"table": m.group(1), "path": m.group(4), "added": added}
    fm = re.search(r"(?is)\bfiles\s*=\s*\((.*?)\)", sql)
    if fm:
        out["files"] = re.findall(r"'([^']*)'", fm.group(1))
    return out
