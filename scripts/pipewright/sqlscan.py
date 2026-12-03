"""Engine-neutral SQL signal extraction.

The scanner reads SQL text (including dbt Jinja) and returns signals with
offsets. It does not decide what a signal means for the system.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

NAME = r'(?:"[^"]+"|\{\{[^}]*\}\}|[A-Za-z_$][\w$]*)(?:\s*\.\s*(?:"[^"]+"|\{\{[^}]*\}\}|[A-Za-z_$][\w$]*)){0,2}'

OBJECT_TYPES = (
    r"external\s+access\s+integration|storage\s+integration|notification\s+integration|security\s+integration|"
    r"api\s+integration|integration|network\s+rule|network\s+policy|masking\s+policy|row\s+access\s+policy|"
    r"file\s+format|database\s+role|dynamic\s+table|materialized\s+view|table|view|stage|schema|database|role|"
    r"task|procedure|function|pipe|stream|secret|warehouse|tag"
)

DDL_RE = re.compile(
    r"(?im)^[ \t]*(create|define)\s+(?:or\s+replace\s+|or\s+alter\s+)?"
    r"(?:(?:transient|temporary|temp|secure|external|recursive|hybrid|iceberg)\s+)*"
    rf"({OBJECT_TYPES})\s+(?:if\s+not\s+exists\s+)?({NAME})"
)
COPY_RE = re.compile(rf"(?is)\bcopy\s+into\s+({NAME}|@[\w.$\"{{}} ]+?)(?=\s|\(|$)")
STAGE_REF_RE = re.compile(r"@(?:~|%)?((?:\{\{[^}]*\}\}|[A-Za-z_\"][\w$\"]*)(?:\.(?:\{\{[^}]*\}\}|[A-Za-z_\"][\w$\"]*)){0,2})")
WRITE_RE = re.compile(rf"(?is)\b(insert\s+(?:overwrite\s+)?into|merge\s+into|delete\s+from|truncate\s+(?:table\s+)?(?:if\s+exists\s+)?|update)\s+({NAME})")
DROP_RE = re.compile(rf"(?im)^\s*drop\s+({OBJECT_TYPES})\s+(?:if\s+exists\s+)?({NAME})")
GRANT_RE = re.compile(r"(?is)\bgrant\s+(.+?)\s+on\s+(.+?)\s+to\s+(?:role\s+|database\s+role\s+)?([\w.\"{}]+)")
FROM_RE = re.compile(rf"(?is)\b(?:from|join)\s+({NAME})")
SELECT_STAR_RE = re.compile(r"(?is)\bselect\s+(?:distinct\s+)?\*\s")
CONFLICT_RE = re.compile(r"(?m)^(<{7}|={7}|>{7})(?:\s|$)")
LINE_COMMENT_RE = re.compile(r"--[^\n]*")
BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
JINJA_COMMENT_RE = re.compile(r"\{#.*?#\}", re.S)


@dataclass
class Signal:
    kind: str
    subject: str
    offset: int
    attrs: dict = field(default_factory=dict)


def strip_comments(sql: str) -> str:
    """Blank out comments but keep offsets, so line numbers stay right."""
    def blank(m: re.Match) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))
    for rx in (JINJA_COMMENT_RE, BLOCK_COMMENT_RE, LINE_COMMENT_RE):
        sql = rx.sub(blank, sql)
    return sql


def _clean(name: str) -> str:
    return re.sub(r"\s*\.\s*", ".", name.strip()).rstrip(";,")


def scan_sql(sql: str) -> list[Signal]:
    text = strip_comments(sql)
    out: list[Signal] = []
    for m in DDL_RE.finditer(text):
        verb, otype, name = m.group(1).lower(), " ".join(m.group(2).lower().split()), _clean(m.group(3))
        if name.lower() in NOT_NAMES:
            continue
        attrs = {"verb": verb, "object_type": otype}
        if otype in ("table", "dynamic table"):
            cols = parse_columns(text, m.end())
            if cols:
                attrs["columns"] = cols
        out.append(Signal("ddl", name, m.start(), attrs))
    for m in COPY_RE.finditer(text):
        target = _clean(m.group(1))
        window = text[m.end(): m.end() + 4000]
        stop = re.search(r";", window)
        window = window[: stop.start()] if stop else window
        stages = [_clean(s.group(1)) for s in STAGE_REF_RE.finditer(window)]
        attrs = {"stages": sorted(set(stages)), "from_stage": target.startswith("@")}
        attrs.update(copy_options(window))
        attrs["mode"] = load_mode(text[: m.start()], target)
        bound = jinja_binding(text[: m.start()], target)
        if bound:
            attrs["target_binding"] = bound
        out.append(Signal("copy_into", target, m.start(), attrs))
    for m in WRITE_RE.finditer(text):
        verb = " ".join(m.group(1).lower().split())
        if verb == "update" and not re.match(r"\s*\w", text[m.end(): m.end() + 5]):
            continue
        out.append(Signal("dml_write", _clean(m.group(2)), m.start(), {"verb": verb}))
    for m in DROP_RE.finditer(text):
        out.append(Signal("drop", _clean(m.group(2)), m.start(), {"object_type": " ".join(m.group(1).lower().split())}))
    for m in GRANT_RE.finditer(text):
        out.append(Signal("grant", _clean(m.group(3)), m.start(), {"privileges": " ".join(m.group(1).split())[:80], "on": " ".join(m.group(2).split())[:120]}))
    for m in STAGE_REF_RE.finditer(text):
        out.append(Signal("stage_ref", _clean(m.group(1)), m.start()))
    for m in FROM_RE.finditer(text):
        name = _clean(m.group(1))
        if name.lower() in {"table", "lateral", "values", "select"} or name.startswith("{{ ref") or name.startswith("{{ source"):
            continue
        out.append(Signal("reads", name, m.start()))
    for m in SELECT_STAR_RE.finditer(text):
        src = re.match(r"(?is)\s*from\s+(\{\{.*?\}\}|[\w.\"$]+)", text[m.end(): m.end() + 200])
        out.append(Signal("select_star", "*", m.start(), {"from": " ".join(src.group(1).split()) if src else None}))
    for m in CONFLICT_RE.finditer(sql):
        out.append(Signal("conflict_marker", m.group(1)[:1] * 7, m.start()))
    return out


NOT_NAMES = {"if", "not", "exists", "or", "replace", "table", "as", "select", "("}

COPY_OPTION_RE = re.compile(
    r"(?is)\b(on_error|pattern|force|purge|match_by_column_name|include_metadata|size_limit|validation_mode|load_mode|"
    r"error_on_column_count_mismatch|file_format)\s*(=>|=)\s*(\((?:[^()]|\([^()]*\))*\)|'[^']*'|[\w.$]+)")
STAGE_PATH_RE = re.compile(r"@[\w.$\"{}~%]+(/[^\s)',;]*)?")
CYPHER_RE = re.compile(r"(?is)\b(MATCH|MERGE|OPTIONAL\s+MATCH|DETACH\s+DELETE|UNWIND)\b.*?\(|\bCREATE\s+(CONSTRAINT|INDEX)\b.*\bFOR\s*\(|\bRETURN\b.*\bMATCH\b")


def looks_like_cypher(text: str) -> bool:
    """Graph query text. It must not be scanned as SQL."""
    return bool(CYPHER_RE.search(text)) and not re.search(r"(?is)\b(copy\s+into|insert\s+into|from\s+@)", text)


def copy_options(window: str) -> dict:
    """Load behaviour from the text that follows COPY INTO."""
    opts = {}
    for m in COPY_OPTION_RE.finditer(window):
        opts[m.group(1).lower()] = " ".join(m.group(3).split())[:160]
    paths = sorted({p.group(1) for p in STAGE_PATH_RE.finditer(window) if p.group(1)})
    meta = sorted({x.upper() for x in re.findall(r"(?i)metadata\$\w+", window)})
    out = {"options": opts}
    if paths:
        out["stage_paths"] = paths
    if meta:
        out["metadata_columns"] = meta
    out["transform"] = bool(re.match(r"(?is)\s*from\s*\(\s*select", window))
    return out


def load_mode(before: str, target: str) -> str:
    """How the target is prepared before the load, from statements earlier in the same text."""
    tail = target.split(".")[-1].strip('"')
    if tail.startswith("{{"):                     # a Jinja target: the same expression, with any spacing
        inner = tail.strip("{}- ").split()
        name = r"\{\{-?\s*" + r"\s*".join(map(re.escape, inner)) + r"\s*-?\}\}"
    else:
        name = re.escape(tail)
    # not \b around the name: a name can start or end with a brace or a quote, where \b does not match
    # each verb ends with its own whitespace: "truncate table t" has one space before the name
    pat = (r"(?is)\b(create\s+or\s+replace\s+(?:transient\s+)?table\s+|create\s+(?:transient\s+)?table\s+if\s+not\s+exists\s+|"
           r"truncate\s+(?:table\s+)?(?:if\s+exists\s+)?|delete\s+from\s+)[\w.\"{} ]*?(?<![\w$])" + name + r"(?![\w$])")
    found = [" ".join(x.lower().split()) for x in re.findall(pat, before)]
    if not found:
        return "append (no preparation statement found)"
    last = found[-1]
    if last.startswith("create or replace"):
        return "replace (table recreated before load)"
    if last.startswith("truncate") or last.startswith("delete"):
        return "replace (rows removed before load)"
    return "append (table created if missing)"


SET_CALL_RE = re.compile(r"""\{%-?\s*set\s+(\w+)\s*=\s*(source|ref)\(\s*(?:['"]([\w\-]+)['"]|(\w+))\s*(?:,\s*(?:['"]([\w\-]+)['"]|(\w+))\s*)?\)\s*-?%\}""")
MACRO_SIG_RE = re.compile(r"\{%-?\s*macro\s+(\w+)\s*\(([^)]*)\)")


def jinja_binding(before: str, target: str) -> dict | None:
    """What a Jinja variable target ({{ table }}) names, from the last "{% set table = source(...) %}" before it.

    {"call": "source" or "ref", "args": [...]}. An argument is a literal name, or {"param": i}: the i-th parameter of the
    enclosing macro (then "macro" names it), which each caller of the macro fills in. None for any other target."""
    v = re.fullmatch(r"\{\{-?\s*(\w+)\s*-?\}\}", target.strip())
    if not v:
        return None
    sets = [x for x in SET_CALL_RE.finditer(before) if x.group(1) == v.group(1)]
    if not sets:
        return None
    x = sets[-1]
    macros = list(MACRO_SIG_RE.finditer(before[: x.start()]))
    params = [p.split("=")[0].strip() for p in macros[-1].group(2).split(",")] if macros else []
    args: list = []
    for lit, var in ((x.group(3), x.group(4)), (x.group(5), x.group(6))):
        if lit:
            args.append(lit)
        elif var:
            if var not in params:
                return None                       # a variable that only the running macro knows
            args.append({"param": params.index(var)})
    out = {"call": x.group(2), "args": args}
    if any(isinstance(a, dict) for a in args):
        out["macro"] = macros[-1].group(1)
    return out


def macro_call_args(text: str, macro: str) -> list[list[str | None]]:
    """The arguments of each call of a macro in text: a literal string, or None for anything else."""
    out = []
    for m in re.finditer(rf"(?<![\w.]){re.escape(macro)}\s*\(", text):
        args, depth, cur, quote = [], 0, "", None
        for ch in text[m.end():]:
            if quote:
                quote = None if ch == quote else quote
            elif ch in "'\"":
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    break
                depth -= 1
            elif ch == "," and depth == 0:
                args.append(cur.strip())
                cur = ""
                continue
            cur += ch
        if cur.strip() or args:
            args.append(cur.strip())
        out.append([a[1:-1] if len(a) >= 2 and a[0] == a[-1] and a[0] in "'\"" else None for a in args])
    return out


def parse_columns(text: str, start: int) -> list[str]:
    """Column names of a CREATE TABLE body that starts at or after `start`."""
    i = text.find("(", start, start + 400)
    if i < 0 or re.search(r"(?i)\bas\s*$", text[start:i]):
        return []
    depth, j = 0, i
    while j < len(text):
        c = text[j]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                break
        j += 1
    body = text[i + 1: j]
    parts, depth, cur = [], 0, ""
    for c in body:
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        if c == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += c
    parts.append(cur)
    cols = []
    for p in parts:
        tok = p.strip().split()
        if not tok:
            continue
        if tok[0].lower() in {"constraint", "primary", "foreign", "unique", "check"}:
            continue
        cols.append(tok[0].strip('"').upper())
    return cols


# dbt -----------------------------------------------------------------------

REF_RE = re.compile(r"""ref\(\s*['"]([\w.\-]+)['"](?:\s*,\s*['"]([\w.\-]+)['"])?\s*\)""")
SOURCE_RE = re.compile(r"""source\(\s*['"]([\w\-]+)['"]\s*,\s*['"]([\w\-]+)['"]\s*\)""")
MATERIALIZED_RE = re.compile(r"""materialized\s*=\s*['"](\w+)['"]""")
MACRO_DEF_RE = re.compile(r"\{%-?\s*macro\s+(\w+)\s*\(")
# A hook key in a model config() call. dbt runs pre_hook and post_hook (and pre-hook and post-hook in YAML);
# it keeps any other key, for example prehook, as plain config and runs nothing.
HOOK_RE = re.compile(r"(?i)(?<![\w-])(pre[_-]?hook|post[_-]?hook)\s*[=:]")
HOOK_KEYS = {"pre_hook", "post_hook", "pre-hook", "post-hook"}
MACRO_CALL_RE = re.compile(r"\{\{-?\s*([A-Za-z_]\w*)\s*\(")


def hook_value(text: str, i: int) -> str:
    """The value of a hook key: a list, a quoted string or the rest of the line."""
    rest = text[i:].lstrip()
    if rest[:1] in "[(":
        depth = 0
        for j, ch in enumerate(rest):
            depth += {"[": 1, "(": 1, "]": -1, ")": -1}.get(ch, 0)
            if depth == 0:
                return rest[: j + 1]
        return rest[:600]
    if rest[:1] in "'\"":
        end = rest.find(rest[0], 1)
        return rest[: end + 1] if end > 0 else rest[:600]
    return rest.split("\n", 1)[0]


def scan_dbt(text: str) -> list[Signal]:
    out: list[Signal] = []
    for m in REF_RE.finditer(text):
        out.append(Signal("dbt_ref", m.group(2) or m.group(1), m.start()))
    for m in SOURCE_RE.finditer(text):
        out.append(Signal("dbt_source", f"{m.group(1)}.{m.group(2)}", m.start()))
    for m in MATERIALIZED_RE.finditer(text):
        out.append(Signal("dbt_materialized", m.group(1), m.start()))
    for m in MACRO_DEF_RE.finditer(text):
        out.append(Signal("dbt_macro_def", m.group(1), m.start()))
    for m in HOOK_RE.finditer(strip_comments(text)):
        key = m.group(1)
        value = hook_value(text, m.end())
        out.append(Signal("dbt_hook", key, m.start(), {"key": key, "when": "pre" if key.lower().startswith("pre") else "post",
                                                        "runs": key.lower() in HOOK_KEYS,
                                                        "macros": sorted(set(MACRO_CALL_RE.findall(value))), "value": " ".join(value.split())[:200]}))
    return out
