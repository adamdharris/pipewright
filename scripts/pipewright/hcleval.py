"""A small evaluator for the Terraform expressions that python-hcl2 returns as text (pipewright/targetview.py).

python-hcl2 parses the blocks of a .tf file. It keeps each expression as text: "${...}" for an expression and
"\"...\"" for a string or a template. This module evaluates the literal part of that text: strings and templates,
numbers, true/false/null, tuples and objects, for expressions, conditionals, ==, !=, &&, ||, !, attribute and index
access, and a few functions. A reference is resolved by the caller (Scope.root). Anything else is UNKNOWN, and UNKNOWN
spreads: a template or a call with an unknown part is unknown. Nothing is run, and no provider is read.
"""
from __future__ import annotations

import re


class _Unknown:
    def __repr__(self):
        return "UNKNOWN"


UNKNOWN = _Unknown()
TOKEN_RE = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([A-Za-z_][\w-]*)|(=>|==|!=|&&|\|\||<=|>=|\.\.\.|[.\[\](){},:=?!<>+\-*/%]))")


def raw_text(raw) -> str | None:
    """The expression text of a python-hcl2 string value: "${x}" gives x, a quoted string stays as it is."""
    if isinstance(raw, str) and raw.startswith("${") and raw.endswith("}"):
        return raw[2:-1]
    return raw if isinstance(raw, str) else None


def _string(text: str, i: int) -> tuple[list, int]:
    """Read a quoted template from text[i] (the opening quote). Returns (parts, index after it): str or ("expr", text)."""
    parts, buf, i = [], [], i + 1
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            buf.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\"}.get(text[i + 1], text[i + 1]))
            i += 2
        elif c == '"':
            return parts + ["".join(buf)], i + 1
        elif text.startswith("${", i) or text.startswith("%{", i):
            j, depth = i + 2, 1
            while j < len(text) and depth:
                if text[j] == '"':
                    j = _string(text, j)[1]
                    continue
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                j += 1
            parts += ["".join(buf), ("expr" if c == "$" else "directive", text[i + 2:j - 1])]
            buf, i = [], j
        else:
            buf.append(c)
            i += 1
    raise ValueError("unterminated string")


def tokens(text: str) -> list:
    out, i = [], 0
    while i < len(text):
        if text[i].isspace():
            i += 1
        elif text[i] == '"':
            parts, i = _string(text, i)
            out.append(("str", parts))
        else:
            m = TOKEN_RE.match(text, i)
            if not m or m.end() == i:
                raise ValueError(f"cannot read {text[i:i + 10]!r}")
            num, name, op = m.groups()
            out.append(("num", float(num) if "." in num else int(num)) if num else ("id", name) if name else ("op", op))
            i = m.end()
    return out


class Parser:
    """Recursive descent over the tokens. The result is a tree of tuples: ("lit", v), ("tpl", parts), ("ref", name),
    ("attr", x, name), ("idx", x, i), ("call", f, args), ("tuple", xs), ("obj", pairs), ("for", ...), ("cond", c, a, b),
    ("bin", op, a, b), ("not", x), ("neg", x)."""

    def __init__(self, text: str):
        self.t, self.i = tokens(text), 0

    def peek(self, k: int = 0):
        return self.t[self.i + k] if self.i + k < len(self.t) else (None, None)

    def take(self, op: str | None = None):
        tok = self.peek()
        if op is not None and tok != ("op", op) and tok != ("id", op):
            raise ValueError(f"expected {op}, got {tok}")
        self.i += 1
        return tok

    def parse(self):
        x = self.expr()
        if self.i != len(self.t):
            raise ValueError("unread tokens")
        return x

    def expr(self):
        c = self.binary(0)
        if self.peek() == ("op", "?"):
            self.take()
            a = self.expr()
            self.take(":")
            return ("cond", c, a, self.expr())
        return c

    LEVELS = [("||",), ("&&",), ("==", "!="), ("<", ">", "<=", ">="), ("+", "-"), ("*", "/", "%")]

    def binary(self, lvl: int):
        if lvl == len(self.LEVELS):
            return self.unary()
        x = self.binary(lvl + 1)
        while self.peek()[0] == "op" and self.peek()[1] in self.LEVELS[lvl]:
            op = self.take()[1]
            x = ("bin", op, x, self.binary(lvl + 1))
        return x

    def unary(self):
        if self.peek() in (("op", "!"), ("op", "-")):
            op = self.take()[1]
            return ("not" if op == "!" else "neg", self.unary())
        return self.postfix(self.primary())

    def postfix(self, x):
        while True:
            if self.peek() == ("op", "."):
                self.take()
                kind, v = self.take()
                x = ("attr", x, str(v)) if kind in ("id", "num") else ("splat", x)
            elif self.peek() == ("op", "["):
                self.take()
                if self.peek() == ("op", "*"):
                    self.take()
                    self.take("]")
                    x = ("splat", x)
                    continue
                i = self.expr()
                self.take("]")
                x = ("idx", x, i)
            else:
                return x

    def primary(self):
        kind, v = self.take()
        if kind == "num":
            return ("lit", v)
        if kind == "str":
            return ("tpl", [p if isinstance(p, str) else (p[0], Parser(p[1]).parse() if p[0] == "expr" else None) for p in v])
        if kind == "id":
            if v in ("true", "false", "null"):
                return ("lit", {"true": True, "false": False, "null": None}[v])
            if self.peek() == ("op", "("):
                self.take()
                args = []
                while self.peek() != ("op", ")"):
                    args.append(self.expr())
                    if self.peek() in (("op", ","), ("op", "...")):
                        self.take()
                self.take(")")
                return ("call", v, args)
            return ("ref", v)
        if v == "(":
            x = self.expr()
            self.take(")")
            return x
        if v in ("[", "{"):
            end = "]" if v == "[" else "}"
            if self.peek() == ("id", "for"):
                return self.for_expr(v, end)
            items = []
            while self.peek() != ("op", end):
                if v == "[":
                    items.append(self.expr())
                else:
                    k = self.expr()
                    self.take()   # = or :
                    items.append((k, self.expr()))
                if self.peek() == ("op", ","):
                    self.take()
            self.take(end)
            return ("tuple", items) if v == "[" else ("obj", items)
        raise ValueError(f"unexpected {v}")

    def for_expr(self, open_: str, end: str):
        self.take("for")
        names = [self.take()[1]]
        if self.peek() == ("op", ","):
            self.take()
            names.append(self.take()[1])
        self.take("in")
        coll = self.expr()
        self.take(":")
        key = None
        val = self.expr()
        if open_ == "{":
            self.take("=>")
            key, val = val, self.expr()
            if self.peek() == ("op", "..."):
                self.take()
        cond = None
        if self.peek() == ("id", "if"):
            self.take()
            cond = self.expr()
        self.take(end)
        return ("for", open_, names, coll, key, val, cond)


def _items(coll):
    if isinstance(coll, dict):
        return list(coll.items())
    if isinstance(coll, list):
        return list(enumerate(coll))
    return None


FUNCS = {
    "upper": lambda s: s.upper(), "lower": lambda s: s.lower(), "trimspace": lambda s: s.strip(),
    "merge": lambda *ms: {k: v for m in ms for k, v in m.items()}, "toset": lambda xs: list(dict.fromkeys(xs)),
    "tolist": list, "keys": lambda m: list(m), "values": lambda m: list(m.values()), "length": len,
    "join": lambda sep, xs: sep.join(str(x) for x in xs), "split": lambda sep, s: s.split(sep),
    "concat": lambda *xs: [x for x_ in xs for x in x_], "replace": lambda s, a, b: s.replace(a, b),
    "lookup": lambda m, k, d=UNKNOWN: m.get(k, d), "tostring": str,
}


class Scope:
    """The names of an evaluation: vars (a dict of names: each, count, the variables of a for expression) and root(),
    which resolves any other first name (local, var, a resource type, terraform)."""

    def __init__(self, root, vars_: dict | None = None):
        self.root, self.vars = root, vars_ or {}

    def child(self, **more) -> "Scope":
        return Scope(self.root, {**self.vars, **more})

    def eval(self, raw):
        """Evaluate a python-hcl2 value: a dict or a list item by item (block keys skipped), a string as an expression."""
        if isinstance(raw, dict):
            return {_unquote(k): self.eval(v) for k, v in raw.items() if not str(k).startswith("__")}
        if isinstance(raw, list):
            return [self.eval(v) for v in raw]
        if not isinstance(raw, str):
            return raw
        try:
            return self.value(Parser(raw_text(raw)).parse())
        except (ValueError, IndexError, RecursionError):
            return UNKNOWN

    def value(self, x):
        k = x[0]
        if k == "lit":
            return x[1]
        if k == "tpl":
            out = []
            for p in x[1]:
                v = p if isinstance(p, str) else self.value(p[1]) if p[0] == "expr" else UNKNOWN
                if v is UNKNOWN or isinstance(v, (dict, list)):
                    return UNKNOWN
                out.append("" if v is None else str(v).lower() if isinstance(v, bool) else str(v))
            return "".join(out)
        if k == "ref":
            return self.vars[x[1]] if x[1] in self.vars else self.root(x[1])
        if k in ("attr", "idx"):
            base = self.value(x[1])
            key = x[2] if k == "attr" else self.value(x[2])
            return get(base, key)
        if k == "call":
            args = [self.value(a) for a in x[2]]
            if x[1] == "try":
                return next((a for a in args if a is not UNKNOWN), UNKNOWN)
            if x[1] not in FUNCS or any(a is UNKNOWN for a in args):
                return UNKNOWN
            try:
                return FUNCS[x[1]](*args)
            except (TypeError, AttributeError, ValueError):
                return UNKNOWN
        if k == "tuple":
            return [self.value(v) for v in x[1]]
        if k == "obj":
            out = {}
            for kx, vx in x[1]:
                key = kx[1] if kx[0] == "ref" else self.value(kx)
                if key is UNKNOWN:
                    return UNKNOWN
                out[str(key)] = self.value(vx)
            return out
        if k == "for":
            return self.for_value(*x[1:])
        if k == "cond":
            c = self.value(x[1])
            return UNKNOWN if c is UNKNOWN else self.value(x[2] if c else x[3])
        if k == "not":
            v = self.value(x[1])
            return UNKNOWN if v is UNKNOWN else not v
        if k == "bin":
            a, b = self.value(x[2]), self.value(x[3])
            if x[1] in ("&&", "||") and UNKNOWN not in (a, b):
                return (a and b) if x[1] == "&&" else (a or b)
            if a is UNKNOWN or b is UNKNOWN:
                return UNKNOWN
            if x[1] in ("==", "!="):
                return (a == b) == (x[1] == "==")
        return UNKNOWN

    def for_value(self, open_, names, coll, key, val, cond):
        items = _items(self.value(coll))
        if items is None:
            return UNKNOWN
        out = [] if open_ == "[" else {}
        for k, v in items:
            s = self.child(**({names[0]: v} if len(names) == 1 else {names[0]: k, names[1]: v}))
            if cond is not None and s.value(cond) is not True:
                continue
            if open_ == "[":
                out.append(s.value(val))
            else:
                kk = s.value(key)
                if kk is UNKNOWN:
                    return UNKNOWN
                out[str(kk)] = s.value(val)
        return out


def get(base, key):
    """base.key or base[key]. An unknown key in a map with one entry gives that entry: the only workspace or environment."""
    if base is UNKNOWN:
        return UNKNOWN
    if hasattr(base, "attr"):
        return base.attr(key)
    if isinstance(base, dict):
        if key is UNKNOWN:
            return next(iter(base.values())) if len(base) == 1 else UNKNOWN
        return base.get(str(key), UNKNOWN)
    if isinstance(base, list) and isinstance(key, (int, str)) and str(key).isdigit() and int(key) < len(base):
        return base[int(key)]
    return UNKNOWN


def _unquote(k: str) -> str:
    return k[1:-1] if isinstance(k, str) and len(k) > 1 and k[0] == k[-1] == '"' else k
