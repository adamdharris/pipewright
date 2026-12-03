"""Edit SCOPE.yml as text, so that every comment stays (preflight.py check --repair).

A person writes SCOPE.yml and its comments hold the reasons for the values. A YAML dump would
lose them, so these functions change only the lines of one key and keep all other lines as
they are. They know the block style that preflight drafts: two spaces for each level, and
list items as "  - name: ...". A form that they do not know raises EditError: then a person
edits the file.
"""
from __future__ import annotations

import json
import re

import yaml


class EditError(ValueError):
    pass


def _lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def _nl(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _top(line: str, key: str) -> bool:
    return re.match(rf"{re.escape(key)}:(\s|$)", line) is not None


def _indented(line: str) -> bool:
    return line[:1] in (" ", "\t")


def entry_lines(entry: dict, indent: str, nl: str) -> list[str]:
    """The lines of a mapping, one key on each line. A URL is quoted: it has a ":"."""
    return [f"{indent}{k}: {json.dumps(v) if k == 'url' else v}{nl}" for k, v in entry.items()]


def set_top_key(text: str, key: str, value: str, comment: str | None = None, after: tuple[str, ...] = ("title", "system")) -> str:
    """Set a top-level "key: value". A new key goes after the first of the keys in after, with its comment above it."""
    L, nl = _lines(text), _nl(text)
    for i, line in enumerate(L):
        if _top(line, key):
            L[i] = f"{key}: {value}{nl}"
            return "".join(L)
    at = next((i + 1 for k in after for i, line in enumerate(L) if _top(line, k)), 0)
    L[at:at] = ([f"# {comment}{nl}"] if comment else []) + [f"{key}: {value}{nl}"]
    return "".join(L)


def _block(L: list[str], key: str) -> tuple[int, int]:
    """(index of "key:", index after its last indented line) of a top-level block key."""
    start = next((i for i, line in enumerate(L) if _top(line, key)), None)
    if start is None:
        raise KeyError(key)
    if L[start].split(":", 1)[1].split("#", 1)[0].strip():
        raise EditError(f"{key}: has a value on its own line. Edit SCOPE.yml by hand.")
    end = start + 1
    for i in range(start + 1, len(L)):
        if L[i].strip() and not _indented(L[i]):
            break
        if L[i].strip():
            end = i + 1
    return start, end


def remove_list_item(text: str, key: str, name: str) -> str:
    """Remove the item of a top-level list whose name is name. A list that becomes empty is written as "key: []"."""
    L = _lines(text)
    start, end = _block(L, key)
    items, cur = [], None
    for i in range(start + 1, end):
        line = L[i]
        if line.startswith("  - "):
            cur = [i, i + 1]
            items.append(cur)
        elif cur and line.startswith("    ") and line.strip():
            cur[1] = i + 1
        else:
            cur = None
    for a, b in items:
        item = yaml.safe_load("".join(L[a:b]).replace("  - ", "- ", 1).replace("\n    ", "\n  "))
        if isinstance(item, list) and item and isinstance(item[0], dict) and item[0].get("name") == name:
            del L[a:b]
            if not any(x.startswith("  - ") for x in L[start + 1:end - (b - a)]):
                L[start] = f"{key}: []{_nl(text)}"
            return "".join(L)
    raise EditError(f"{key}: no item with name {name}")


def set_target_block(text: str, sub: str, entry: dict, comments: list[str]) -> str:
    """Set target.<sub> to entry. It replaces the old sub-block, or adds it, with its comments, at the end of target:."""
    L, nl = _lines(text), _nl(text)
    new = [f"  # {c}{nl}" for c in comments] + [f"  {sub}:{nl}"] + entry_lines(entry, "    ", nl)
    try:
        start, end = _block(L, "target")
    except KeyError:
        tail = "" if text.endswith(("\n", "\r\n")) or not text else nl
        return text + tail + nl + f"target:{nl}" + f"  file: TARGET.yml{nl}" + "".join(new)
    for i in range(start + 1, end):
        if re.match(rf"  {re.escape(sub)}:(\s|$)", L[i]):
            j = i + 1
            while j < end and (L[j].startswith("    ") or not L[j].strip()) and j < end:
                j += 1
            c = i                                   # its comment lines go too: the new block has its own
            while c > start + 1 and L[c - 1].startswith("  #"):
                c -= 1
            L[c:j] = new
            return "".join(L)
    L[end:end] = new
    return "".join(L)
