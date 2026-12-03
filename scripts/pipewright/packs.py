"""Content packs: extra folders of policy, checks, plan and preflight content, laid over the plugin's own.

A pack has the same layout as the plugin root: policy/*.yml, checks/catalogue.yml, checks/repo_catalogue.yml,
plan/approach.yml, plan/phases.yml, plan/critic.yml and preflight/questions.yml. Any of them may be missing.
An organisation keeps its own rules and checks in a pack, so the plugin itself holds none.

The packs come, in this order, from PIPEWRIGHT_PACKS (folders separated by os.pathsep) and from "packs:" in SCOPE.yml
(a path relative to the workspace root, or absolute). The plugin root comes first; a later pack wins.

Content file: each list of items with an "id" is merged by id. A pack item with a known id replaces fields of that
item; an item with a new id is added at the end. Any other key of the pack file replaces the key of the earlier file.
Policy: a pack's policy/*.yml adds a source. A source key that an earlier folder has is replaced as a whole.
A pack's policy/autonomy.yml can only make the autonomy stricter, as "autonomy:" in SCOPE.yml can.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import yaml

from .core import PLUGIN_ROOT

ENV = "PIPEWRIGHT_PACKS"
# The content of a pack that pipewright reads. Anything else in a pack folder (notes, an archive) is not content.
CONTENT = ("policy", "checks", "plan", "preflight", "conventions.yml")


def dirs(scope: dict | None = None, root: Path | None = None) -> list[Path]:
    """The plugin root, then each pack folder, in order. A pack folder that does not exist stops the run."""
    named = [p for p in os.environ.get(ENV, "").split(os.pathsep) if p.strip()]
    named += [str(p) for p in (scope or {}).get("packs") or []]
    out = [PLUGIN_ROOT]
    for p in named:
        d = Path(p).expanduser()
        if not d.is_absolute() and root is not None:
            d = Path(root) / d
        d = d.resolve()
        if not d.is_dir():
            raise SystemExit(f"Content pack not found: {p} (from {ENV} or packs: in SCOPE.yml)")
        if d not in out:
            out.append(d)
    return out


def files(rel: str, scope: dict | None = None, root: Path | None = None) -> list[Path]:
    """The files of one content path (for example "checks/catalogue.yml") that exist, plugin first."""
    return [d / rel for d in dirs(scope, root) if (d / rel).is_file()]


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        old = out.get(k)
        if _is_items(old) and _is_items(v):
            items = {i["id"]: dict(i) for i in old}
            for i in v:
                items[i["id"]] = {**items[i["id"]], **i} if i["id"] in items else dict(i)
            out[k] = list(items.values())
        else:
            out[k] = v
    return out


def _is_items(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(i, dict) and "id" in i for i in v)


def load(rel: str, scope: dict | None = None, root: Path | None = None, base: Path | None = None) -> dict:
    """One content file, merged over every pack. {} when no folder has it.
    base: a file that stands in for the plugin's own copy, for example a catalogue that a test gives."""
    found = files(rel, scope, root)
    if base is not None:
        found = [Path(base)] + [f for f in found if f != PLUGIN_ROOT / rel]
    out: dict = {}
    for f in found:
        out = _merge(out, yaml.safe_load(f.read_text(encoding="utf-8")) or {})
    return out


def fingerprint(scope: dict | None = None, root: Path | None = None) -> list[dict]:
    """Each pack folder and the hash of its content (CONTENT), for run.json: a run says which packs it read."""
    out = []
    for d in dirs(scope, root)[1:]:
        h = hashlib.sha256()
        content = [d / c for c in CONTENT]
        yml = [p for c in content if c.is_dir() for p in c.rglob("*.yml")] + [c for c in content if c.is_file()]
        for f in sorted(p for p in yml if p.is_file()):
            h.update(f.relative_to(d).as_posix().encode("utf-8") + b"\0")
            h.update(f.read_bytes().replace(b"\r\n", b"\n"))
        out.append({"path": str(d), "sha256": h.hexdigest()[:16]})
    return out
