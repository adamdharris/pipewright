"""Guard for the data profile (profile_db.py).

The profile reads table content, so pipewright/readonly.py refuses its statements. This guard
lets through aggregates only. It checks a specification, not SQL text, because column names
can be words that a keyword check refuses, for example COMMENT or SET. Only this module
writes profile SQL. verify() refuses a statement that this module did not write.

Rules:
  * The table must be in the policy (from db.jsonl) and not excluded. The guard looks up the
    column types itself. It does not trust a type from the caller.
  * Each measure must be on the list for the column type and the value level.
  * A personal column gets nulls and a distinct count only: no hash, no length, no pattern.
  * No text value leaves the database, except the batch columns and the allow_values columns.
  * A sampled statement gets no hash and no key test.
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

LEVELS = ("none", "ranges", "allowed")
SENSITIVITY = ("official", "sensitive", "protected")
MAX_COLUMNS = 60
MAX_KEY_COLUMNS = 5
MAX_BATCHES = 50
MAX_VALUES = 20
MAX_DISTINCT_FOR_VALUES = 50

# REGEXP_LIKE anchors the pattern at both ends. No backslashes: Snowflake reads them as escapes.
PATTERNS = {
    "email": "[^@ ]+@[^@ ]+[.][^@ ]+",
    "digits": "[0-9]+",
    "date": "[0-9]{4}-[0-9]{2}-[0-9]{2}.*",
    "uuid": "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
    "edge_space": "[[:space:]].*|.*[[:space:]]",
}

_TEXT = {"TEXT", "VARCHAR", "STRING", "CHAR", "CHARACTER", "NCHAR", "NVARCHAR", "NVARCHAR2", "CHAR VARYING", "NCHAR VARYING"}
_NUMBER = {"NUMBER", "DECIMAL", "DEC", "NUMERIC", "INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "BYTEINT",
           "FLOAT", "FLOAT4", "FLOAT8", "DOUBLE", "DOUBLE PRECISION", "REAL"}
_TIME = {"DATE", "DATETIME", "TIME", "TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ", "TIMESTAMP_TZ"}
_BOOL = {"BOOLEAN"}

TABLE_MEASURES = {"rows", "hash"}
COLUMN_MEASURES = {"nulls", "distinct", "hash", "min_len", "max_len", "blanks", "min", "max"} | {f"p_{p}" for p in PATTERNS}


class NotAllowed(ValueError):
    pass


def type_class(data_type: str | None) -> str:
    """text, number, time, boolean or opaque. An unknown type is opaque: it gets nulls only."""
    base = re.sub(r"\(.*", "", (data_type or "").upper()).strip()
    return ("text" if base in _TEXT else "number" if base in _NUMBER else "time" if base in _TIME
            else "boolean" if base in _BOOL else "opaque")


def _match(name: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(name.upper(), p.upper()) for p in patterns)


@dataclass(frozen=True)
class Policy:
    tables: dict                      # fq -> {column: data_type}, in column order
    level: str = "none"
    sensitivity: str = "official"
    exclude: tuple = ()
    personal: tuple = ()
    allow_values: tuple = ()
    batch_columns: tuple = ()

    def __post_init__(self):
        if self.level not in LEVELS:
            raise NotAllowed(f"profile.values must be one of {', '.join(LEVELS)}, not {self.level!r}")
        if self.sensitivity not in SENSITIVITY:
            raise NotAllowed(f"profile.sensitivity must be one of {', '.join(SENSITIVITY)}, not {self.sensitivity!r}")
        if self.sensitivity == "protected":
            raise NotAllowed("the source is PROTECTED: a profile needs a separate decision")

    @classmethod
    def from_scope(cls, profile: dict, tables: dict) -> "Policy":
        p = profile or {}
        return cls({k.upper(): {c.upper(): t for c, t in v.items()} for k, v in tables.items()},
                   str(p.get("values", "none")), str(p.get("sensitivity", "official")).lower(),
                   tuple(p.get("exclude") or ()), tuple(p.get("personal_columns") or ()),
                   tuple(p.get("allow_values") or ()), tuple(p.get("batch_columns") or ()))

    def excluded(self, fq: str) -> bool:
        return _match(fq, self.exclude)

    def columns(self, fq: str) -> dict:
        fq = fq.upper()
        if fq not in self.tables:
            raise NotAllowed(f"{fq} is not in the scanned database evidence")
        if self.excluded(fq):
            raise NotAllowed(f"{fq} is excluded in SCOPE.yml")
        return self.tables[fq]

    def is_personal(self, column: str) -> bool:
        return _match(column, self.personal)

    def is_batch(self, column: str) -> bool:
        return _match(column, self.batch_columns)

    def may_show_values(self, column: str) -> bool:
        return self.level == "allowed" and _match(column, self.allow_values) and not self.is_personal(column)

    def allowed(self, fq: str, column: str) -> set:
        """The measures that one column may get."""
        cols = self.columns(fq)
        if column.upper() not in cols:
            raise NotAllowed(f"{fq} has no column {column}")
        tc = type_class(cols[column.upper()])
        if tc == "opaque":
            return {"nulls"}
        if self.is_personal(column):
            return {"nulls", "distinct"}
        out = {"nulls", "distinct", "hash"}
        if tc == "text":
            out |= {"min_len", "max_len", "blanks"} | {f"p_{p}" for p in PATTERNS}
        if tc in ("number", "time") and self.level in ("ranges", "allowed"):
            out |= {"min", "max"}
        return out


@dataclass(frozen=True)
class TableSpec:
    table: str
    columns: tuple = ()               # ((column, (measure, ...)), ...)
    table_measures: tuple = ("rows",)
    sample_percent: int | None = None
    part: int = 1


@dataclass(frozen=True)
class KeySpec:
    table: str
    columns: tuple


@dataclass(frozen=True)
class BatchSpec:
    table: str
    column: str


@dataclass(frozen=True)
class ValuesSpec:
    table: str
    column: str


_TOKEN = object()


class Guarded:
    """A profile statement that this module wrote. It cannot be changed after it is made."""

    __slots__ = ("sql", "kind", "spec", "aliases", "_t")

    def __init__(self, sql: str, kind: str, spec, aliases: dict, token):
        if token is not _TOKEN:
            raise NotAllowed("only pipewright.profileguard writes profile SQL")
        for k, v in (("sql", sql), ("kind", kind), ("spec", spec), ("aliases", dict(aliases)), ("_t", token)):
            object.__setattr__(self, k, v)

    def __setattr__(self, k, v):
        raise NotAllowed("a guarded statement cannot be changed")

    def __repr__(self):
        return f"Guarded({self.kind}: {self.sql[:80]})"


def verify(stmt) -> str:
    """The SQL of a guarded statement. Refuses anything else, for example a plain string."""
    if not isinstance(stmt, Guarded) or stmt._t is not _TOKEN:
        raise NotAllowed("a profile statement must come from pipewright.profileguard")
    return stmt.sql


def q(name: str) -> str:
    if not name or re.search(r"[\x00-\x1f]", name):
        raise NotAllowed(f"bad identifier {name!r}")
    return '"' + name.replace('"', '""') + '"'


def q_table(fq: str) -> str:
    parts = fq.split(".")
    if len(parts) != 3:
        raise NotAllowed(f"{fq}: a table name must be DATABASE.SCHEMA.NAME")
    return ".".join(q(p) for p in parts)


def _col_sql(c: str, m: str) -> str:
    qc = q(c)
    if m.startswith("p_"):
        return f"count_if(regexp_like({qc}, '{PATTERNS[m[2:]]}', 's'))"
    return {"nulls": f"count_if({qc} is null)", "distinct": f"approx_count_distinct({qc})", "hash": f"hash_agg({qc})",
            "min_len": f"min(length({qc}))", "max_len": f"max(length({qc}))", "blanks": f"count_if(trim({qc}) = '')",
            "min": f"min({qc})", "max": f"max({qc})"}[m]


def table_statement(spec: TableSpec, policy: Policy) -> Guarded:
    cols = policy.columns(spec.table)
    order = {c: i + 1 for i, c in enumerate(cols)}
    if not spec.columns and not spec.table_measures:
        raise NotAllowed("a statement needs at least one measure")
    if len(spec.columns) > MAX_COLUMNS:
        raise NotAllowed(f"at most {MAX_COLUMNS} columns in one statement")
    if set(spec.table_measures) - TABLE_MEASURES:
        raise NotAllowed(f"unknown table measure: {sorted(set(spec.table_measures) - TABLE_MEASURES)}")
    sampled = spec.sample_percent is not None
    if sampled and not (isinstance(spec.sample_percent, int) and 1 <= spec.sample_percent <= 99):
        raise NotAllowed("sample_percent must be a whole number from 1 to 99")
    items, aliases = [], {}
    for tm in spec.table_measures:
        if tm == "rows":
            items.append("count(*) as t_rows")
            aliases["t_rows"] = (None, "rows")
        elif tm == "hash":
            if sampled:
                raise NotAllowed("a sampled table gets no hash")
            # The content hash leaves out the personal columns (section 5 of the design)
            hc = [c for c in cols if not policy.is_personal(c)]
            if not hc:
                raise NotAllowed(f"{spec.table}: every column is personal, so it gets no content hash")
            items.append("hash_agg(*) as t_hash" if len(hc) == len(cols) else f"hash_agg({', '.join(q(c) for c in hc)}) as t_hash")
            aliases["t_hash"] = (None, "hash")
    for col, measures in spec.columns:
        c = col.upper()
        ok = policy.allowed(spec.table, c)
        for m in measures:
            if m not in COLUMN_MEASURES:
                raise NotAllowed(f"unknown measure {m!r}")
            if m not in ok:
                raise NotAllowed(f"{spec.table}.{c}: {m} is not allowed for this column and value level")
            if sampled and m == "hash":
                raise NotAllowed("a sampled table gets no hash")
            a = f"c{order[c]}_{m}"
            items.append(f"{_col_sql(c, m)} as {a}")
            aliases[a] = (c, m)
    sample = f" tablesample bernoulli ({spec.sample_percent})" if sampled else ""
    return Guarded(f"select {', '.join(items)} from {q_table(spec.table.upper())}{sample}", "table", spec, aliases, _TOKEN)


def key_statement(spec: KeySpec, policy: Policy) -> Guarded:
    cols = policy.columns(spec.table)
    names = [c.upper() for c in spec.columns]
    if not 1 <= len(names) <= MAX_KEY_COLUMNS or len(set(names)) != len(names):
        raise NotAllowed(f"a key has 1 to {MAX_KEY_COLUMNS} different columns")
    for c in names:
        if c not in cols:
            raise NotAllowed(f"{spec.table} has no column {c}")
        if type_class(cols[c]) == "opaque":
            raise NotAllowed(f"{spec.table}.{c}: an opaque column cannot be a key")
    qc = [q(c) for c in names]
    sql = (f"select count(*) as n_rows, count(distinct {', '.join(qc)}) as n_distinct, "
           f"count_if({' or '.join(f'{c} is null' for c in qc)}) as n_null from {q_table(spec.table.upper())}")
    return Guarded(sql, "key", spec, {"n_rows": (None, "rows"), "n_distinct": (None, "distinct"), "n_null": (None, "nulls")}, _TOKEN)


def batch_statement(spec: BatchSpec, policy: Policy) -> Guarded:
    cols = policy.columns(spec.table)
    c = spec.column.upper()
    if c not in cols:
        raise NotAllowed(f"{spec.table} has no column {c}")
    if not policy.is_batch(c):
        raise NotAllowed(f"{c} is not in profile.batch_columns")
    if policy.is_personal(c) or type_class(cols[c]) == "opaque":
        raise NotAllowed(f"{c}: a personal or opaque column cannot be a batch column")
    sql = (f"select {q(c)} as batch, count(*) as n_rows from {q_table(spec.table.upper())} "
           f"group by 1 order by 1 desc nulls last limit {MAX_BATCHES}")
    return Guarded(sql, "batch", spec, {"batch": (c, "value"), "n_rows": (None, "rows")}, _TOKEN)


def values_statement(spec: ValuesSpec, policy: Policy) -> Guarded:
    """The top values of one column. The caller must first show that it has few distinct values."""
    cols = policy.columns(spec.table)
    c = spec.column.upper()
    if policy.level != "allowed":
        raise NotAllowed("top values need profile.values: allowed")
    if c not in cols or not _match(c, policy.allow_values):
        raise NotAllowed(f"{c} is not in profile.allow_values")
    if not policy.may_show_values(c) or type_class(cols[c]) == "opaque":
        raise NotAllowed(f"{c}: a personal or opaque column cannot show its values")
    sql = (f"select {q(c)} as value, count(*) as n_rows from {q_table(spec.table.upper())} "
           f"group by 1 order by 2 desc, 1 limit {MAX_VALUES}")
    return Guarded(sql, "values", spec, {"value": (c, "value"), "n_rows": (None, "rows")}, _TOKEN)
