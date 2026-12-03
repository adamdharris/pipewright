"""The policy of the debate: the team rules, the vendor rules, their rank, and the sections of the source documents.

policy/*.yml holds one file for each source. Its kind is a team paper, a practice or vendor best practice.
A content pack (packs.py) can add sources and make the autonomy stricter.
policy/autonomy.yml holds the rank of each kind of source, the tie rule and what an agent may close.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import packs
from .core import PLUGIN_ROOT, repo_paths

POLICY_DIR = PLUGIN_ROOT / "policy"
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
SOURCE_KEY = re.compile(r"^[A-Z][A-Z0-9]*$")
RULE_ID = re.compile(r"^[A-Z][A-Z0-9]*-[A-Z0-9-]+$")    # and it starts with the key of its source
# The kind of a source sets the rank of its rules (autonomy.yml "rank"): a team paper by its status, a practice, a vendor.
KINDS = ("team_paper", "practice", "vendor")
DECISION_ID = re.compile(r"^D-\d{3}$")
CLAIM_ID = re.compile(r"^[FUAC]-[\w-]+$")
def slug(heading: str) -> str:
    """The GitHub anchor of a heading: lower case, punctuation removed, spaces to hyphens."""
    h = re.sub(r"`|\*\*|\[|\]\([^)]*\)", "", heading.strip().lower())
    h = re.sub(r"[^\w\- ]", "", h)
    return h.replace(" ", "-")


def sections(text: str) -> dict[str, str]:
    """Anchor -> text of each section, from its heading to the next heading of the same or a higher level.

    Lines in a fenced code block are not headings. A second heading with the same anchor gets -1, -2, as GitHub does."""
    lines = text.splitlines()
    heads, fenced = [], False
    for n, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        m = None if fenced else HEADING.match(line)
        if m:
            heads.append((n, len(m.group(1)), m.group(2)))
    out, seen = {}, {}
    for i, (n, level, title) in enumerate(heads):
        end = next((m for m, lv, _ in heads[i + 1:] if lv <= level), len(lines))
        a = slug(title)
        if a in seen:
            seen[a] += 1
            a = f"{a}-{seen[a]}"
        else:
            seen[a] = 0
        out[a] = "\n".join(lines[n:end])
    return out


def norm(text: str) -> str:
    """Text for a quote match: one space between words, lower case, Markdown marks removed."""
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    t = re.sub(r"[`*_>|]", " ", t)
    t = re.sub(r"\s+([,.;:!?)])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def text_hash(text: str) -> str:
    return hashlib.sha256(norm(text).encode("utf-8")).hexdigest()[:16]


def resolve_doc(doc: str, scope: dict | None = None, root: Path | None = None) -> Path | None:
    """The file of a "<repository>:<path>" document, or of a path in the run workspace.

    The repository is a current or a target repository of SCOPE.yml, or a folder of that name under a search root.
    A URL, or a document that names no file, gives None."""
    if not doc or re.match(r"^https?://", doc):
        return None
    scope = scope or {}
    repo, sep, path = doc.partition(":")
    if sep and not re.match(r"^[A-Za-z]$", repo):        # not a Windows drive letter
        bases = []
        if repo in repo_paths(scope):
            bases.append(repo_paths(scope)[repo])
        bases += [Path(r) / repo for r in scope.get("search_roots") or []]
        for b in bases:
            p = Path(b) / path.split(" ")[0]
            if p.is_file():
                return p
        return None
    if root is not None:
        p = Path(root) / ".modernise" / doc
        if p.is_file():
            return p
    p = Path(doc)
    return p if p.is_file() else None


@dataclass
class Policy:
    sources: dict[str, dict] = field(default_factory=dict)     # source key -> file metadata (doc, status, title)
    rules: dict[str, dict] = field(default_factory=dict)       # rule id -> rule, with "source", "doc" and "status"
    autonomy: dict = field(default_factory=dict)

    def for_doc(self, doc: str) -> str | None:
        """The policy source key of a document, for example TP for a team paper."""
        d = (doc or "").split(" ")[0]
        return next((k for k, s in self.sources.items() if s.get("doc") == d), None)

    def rules_for(self, areas: list[str] | None = None, docs: dict[str, str] | None = None, refs: list[str] | None = None) -> list[dict]:
        """The rules that apply to an item: by its area, and by the documents and anchors that it cites.

        docs maps a source key of TARGET.yml (for example TP) to its document. refs are the item sources, for
        example "TP#proposed-conventions"."""
        areas = set(areas or [])
        cited: set[tuple[str, str | None]] = set()
        for r in refs or []:
            key, _, anchor = r.partition("#")
            pk = self.for_doc((docs or {}).get(key, ""))
            if pk:
                cited.add((pk, anchor or None))
        out = []
        for rid, r in self.rules.items():
            by_area = bool(areas & set(r.get("areas") or []))
            by_cite = (r["source"], r.get("anchor")) in cited or (r["source"], None) in cited
            if by_area or by_cite:
                out.append({**r, "matched": "cited" if by_cite and by_area else "area" if by_area else "cited, other area"})
        order = {"cited": 0, "area": 1, "cited, other area": 2}
        return sorted(out, key=lambda r: (order[r["matched"]], self.rank_of_rule(r["id"]), r["id"]))

    def rank_of_rule(self, rid: str) -> int:
        rank = self.autonomy.get("rank") or {}
        r = self.rules.get(rid)
        if not r:
            return rank.get("inference", 7)
        if r["kind"] == "vendor":
            return rank.get("vendor", 6)
        if r["kind"] == "practice":
            return rank.get("practice", 5)
        return rank.get("agreed_rule", 2) if r["status"] == "agreed" else rank.get("draft_rule", 4)

    def rank_of(self, ref: str, decided: set[str] | None = None, deferred: set[str] | None = None) -> int:
        """The rank of one citation: a decision record, a rule, a claim, or other evidence.

        decided: the IDs of decision records with status decided. deferred: the rule IDs that another cited
        rule defers to on this point, for example the rules of a layout paper when a code paper rule that defers to it is cited."""
        rank = self.autonomy.get("rank") or {}
        x = ref.split("#")[0].strip()
        if DECISION_ID.match(x):
            return rank.get("decision_record", 1) if x in (decided or set()) else rank.get("draft_rule", 4)
        if x in self.rules:
            if x in (deferred or set()):
                return min(rank.get("deferred_to", 3), self.rank_of_rule(x))
            return self.rank_of_rule(x)
        if CLAIM_ID.match(x):
            return rank.get("evidence", 6)
        return rank.get("inference", 7)


def load(directory: Path | None = None, scope: dict | None = None, root: Path | None = None) -> Policy:
    """The policy of the plugin and of each content pack (packs.py), or of one folder when directory is given.

    A pack source with the key of an earlier source replaces it. A pack autonomy.yml can only make the autonomy stricter."""
    folders = [Path(directory)] if directory else [POLICY_DIR] + [d / "policy" for d in packs.dirs(scope, root)[1:]]
    p = Policy()
    for n, d in enumerate(folders):
        for f in sorted(d.glob("*.yml")):
            data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            if f.name == "autonomy.yml":
                p.autonomy = stricter(p.autonomy, data) if n else data
                continue
            key = data.get("source")
            if not key:
                continue
            if not SOURCE_KEY.match(str(key)):
                raise SystemExit(f"{f.name}: source {key!r} does not match {SOURCE_KEY.pattern}")
            kind = data.get("kind")
            if kind not in KINDS:
                raise SystemExit(f"{f.name}: kind {kind!r} is not one of {', '.join(KINDS)}")
            if key in p.sources and n:
                p.rules = {k: r for k, r in p.rules.items() if r["source"] != key}
            p.sources[key] = {k: data.get(k) for k in ("title", "kind", "doc", "status", "as_of", "recommendation")} | {"file": f.name}
            for r in data.get("rules") or []:
                rid = r.get("id") or ""
                if not RULE_ID.match(rid) or not rid.startswith(f"{key}-"):
                    raise SystemExit(f"{f.name}: rule ID {rid!r} must be {key}-<ID> in capitals, digits and hyphens")
                if r["id"] in p.rules:
                    raise SystemExit(f"{f.name}: rule {r['id']} is also in {p.rules[r['id']]['file']}")
                p.rules[r["id"]] = {**r, "source": key, "kind": kind, "doc": data.get("doc"), "status": data.get("status") or "draft",
                                    "file": f.name}
    return p


def merged_autonomy(policy: Policy, scope: dict | None) -> dict:
    """The autonomy of the plugin, made stricter by "autonomy:" in SCOPE.yml. A run cannot make it weaker."""
    return stricter(policy.autonomy or {}, (scope or {}).get("autonomy") or {})


def stricter(base: dict, extra: dict) -> dict:
    """base, with the escalations of extra added and its limits taken only where they are stricter."""
    base, extra = base or {}, extra or {}
    esc, more = dict(base.get("escalate") or {}), extra.get("escalate") or {}
    for k in ("areas", "words", "owner_words"):
        esc[k] = list(dict.fromkeys((esc.get(k) or []) + (more.get(k) or [])))
    if more.get("max_current_objects") is not None:
        esc["max_current_objects"] = min(esc.get("max_current_objects", 10**9), int(more["max_current_objects"]))
    esc["items"] = list(dict.fromkeys((esc.get("items") or []) + (more.get("items") or [])))
    out = {**base, "escalate": esc}
    if extra.get("max_items") is not None:
        out["max_items"] = min(int(base.get("max_items", 8)), int(extra["max_items"]))
    if extra.get("min_confidence") is not None:
        out["min_confidence"] = max(float(base.get("min_confidence", 0.7)), float(extra["min_confidence"]))
    return out
