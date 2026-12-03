#!/usr/bin/env python3
"""Parse the legislation of the case study into one shape for both jurisdictions: four JSON Lines files.

usage: parse.py [--manifest <manifest.yml>] [--out <folder>]

Writes, in --out (default: ./extracted):
  acts.jsonl         {uri, jurisdiction, title, year, number, in_sample}. An act that is only cited or that only amends
                     is a stub (in_sample false).
  provisions.jsonl   {uri, act_uri, jurisdiction, number, heading, text_sha256}: the sections of each act in the sample.
  citations.jsonl    {from_uri, to_uri, to_act_uri, via}: a provision cites an act or a provision of an act. via is
                     "text" (a reference in the words of the provision) or "annotation" (a note on the provision).
  amendments.jsonl   {id, jurisdiction, type, affected_uri, affected_provision_uri, affected_act_uri, affecting_act_uri,
                     affecting_uri, applied, in_force_date}: one act changes a provision (or the act) of another.
                     affected_provision_uri is the provision of the sample that holds affected_uri (section 17 for
                     section 17(2)), or None when the change is to a part with no provision, such as a schedule list.

UK (legislation.gov.uk, CLML): provisions are P1 elements, citations are Citation and CitationSubRef inside them,
and amendments are the ukm:Effect entries of the changes feed.
UK citations come from the annotations (Commentary) that a provision refers to: in the sample act, the words of
the provisions mark up no references. Queensland (legislation.qld.gov.au): provisions are clause elements, citations
are legref elements outside history
notes, and amendments are the history notes ("s 9A ins 1995 No. 38 s 35").
Only the standard library is used to read XML.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
DEFAULT_MANIFEST = HERE.parent / "sample" / "manifest.yml"

UK = {"l": "http://www.legislation.gov.uk/namespaces/legislation", "dc": "http://purl.org/dc/elements/1.1/",
      "ukm": "http://www.legislation.gov.uk/namespaces/metadata", "atom": "http://www.w3.org/2005/Atom"}
QLD_BASE = "https://www.legislation.qld.gov.au/view/html/inforce/current/"
QLD_VERBS = {"amd": "amended", "ins": "inserted", "sub": "substituted", "om": "omitted", "exp": "expired",
             "reloc": "relocated", "renum": "renumbered"}


def opt(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


def text_of(e: ET.Element, skip: tuple[str, ...] = ()) -> str:
    """The text of an element without the text of its descendants whose tag is in skip."""
    parts = [e.text or ""]
    for c in e:
        if c.tag not in skip:
            parts.append(text_of(c, skip))
        parts.append(c.tail or "")
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class Out:
    def __init__(self):
        self.acts: dict[str, dict] = {}
        self.provisions: list[dict] = []
        self.citations: dict[tuple, dict] = {}
        self.amendments: dict[str, dict] = {}

    def act(self, uri: str, jurisdiction: str, title: str | None = None, year=None, number=None, in_sample=False):
        a = self.acts.setdefault(uri, {"uri": uri, "jurisdiction": jurisdiction, "title": None, "year": None,
                                       "number": None, "in_sample": False})
        for k, v in (("title", title), ("year", year), ("number", number)):
            if v and not a[k]:
                a[k] = v
        a["in_sample"] = a["in_sample"] or in_sample

    def cite(self, from_uri: str, to_uri: str, to_act_uri: str, via: str):
        if to_uri != from_uri:
            self.citations[(from_uri, to_uri)] = {"from_uri": from_uri, "to_uri": to_uri, "to_act_uri": to_act_uri, "via": via}


# ------------------------------------------------------------------ UK

def uk_act_uri(uri: str) -> str:
    """The act of a legislation.gov.uk id URI: http://www.legislation.gov.uk/id/<type>/<year>/<number>."""
    m = re.match(r"(http://www\.legislation\.gov\.uk/id/[a-z]+/\d{4}/\d+)", uri)
    return m.group(1) if m else uri


def uk_act(path: Path, out: Out) -> None:
    root = ET.parse(path).getroot()
    act_uri = root.get("IdURI")
    m = re.search(r"/(\d{4})/(\d+)$", act_uri)
    out.act(act_uri, "uk", root.findtext(".//dc:title", namespaces=UK), m.group(1), m.group(2), in_sample=True)
    heading_of = {p1: text_of(g.find("l:Title", UK)) for g in root.iter(f"{{{UK['l']}}}P1group")
                  if g.find("l:Title", UK) is not None for p1 in g.findall("l:P1", UK)}
    notes: dict[str, list[ET.Element]] = {}             # commentary id -> its Citation and CitationSubRef elements
    for cm in root.iter(f"{{{UK['l']}}}Commentary"):
        notes[cm.get("id")] = [c for c in cm.iter() if c.tag in (f"{{{UK['l']}}}Citation", f"{{{UK['l']}}}CitationSubRef")
                               and c.get("URI")]
    for p1 in root.iter(f"{{{UK['l']}}}P1"):
        uri = p1.get("IdURI")
        if not uri:
            continue
        number = text_of(p1.find("l:Pnumber", UK)) if p1.find("l:Pnumber", UK) is not None else None
        heading = heading_of.get(p1)
        out.provisions.append({"uri": uri, "act_uri": act_uri, "jurisdiction": "uk", "number": number,
                               "heading": re.sub(r"\s+", " ", heading).strip() if heading else None,
                               "text_sha256": sha(text_of(p1))})
        for ref in p1.iter(f"{{{UK['l']}}}CommentaryRef"):
            for c in notes.get(ref.get("Ref"), []):
                to = c.get("URI")
                if c.tag.endswith("}Citation"):
                    out.act(to, "uk", c.get("Title"), c.get("Year"), c.get("Number"))
                else:
                    out.act(uk_act_uri(to), "uk")
                out.cite(uri, to, uk_act_uri(to), "annotation")


def uk_effects(path: Path, out: Out) -> None:
    root = ET.parse(path).getroot()
    for e in root.iter(f"{{{UK['ukm']}}}Effect"):
        affecting_act = e.get("AffectingURI")
        out.act(affecting_act, "uk", e.findtext("ukm:AffectingTitle", namespaces=UK), e.get("AffectingYear"),
                e.get("AffectingNumber"))
        affected = [s.get("URI") for s in e.findall("ukm:AffectedProvisions/*", UK) if s.get("URI")] or [e.get("AffectedURI")]
        affecting = [s.get("URI") for s in e.findall("ukm:AffectingProvisions/*", UK) if s.get("URI")]
        dates = [d.get("Date") for d in e.findall("ukm:InForceDates/ukm:InForce", UK) if d.get("Date")]
        for n, a in enumerate(affected):
            eid = e.get("EffectId") + (f"-{n}" if len(affected) > 1 else "")
            out.amendments[eid] = {"id": eid, "jurisdiction": "uk", "type": e.get("Type"), "affected_uri": a,
                                   "affected_act_uri": e.get("AffectedURI"), "affecting_act_uri": affecting_act,
                                   "affecting_uri": affecting[0] if affecting else None,
                                   "applied": e.get("Applied") == "true", "in_force_date": min(dates) if dates else None}


# ------------------------------------------------------------------ Queensland

def qld_uri(doc: str, ref: str | None = None) -> str:
    return QLD_BASE + doc + (f"#{ref}" if ref else "")


def qld_doc(year: str, number: str) -> str:
    return f"act-{year}-{int(number):03d}"


def qld_act(path: Path, out: Out) -> None:
    root = ET.parse(path).getroot()
    doc = Path(path).stem
    act_uri = qld_uri(doc)
    out.act(act_uri, "qld", root.get("title"), root.get("year.assent"), root.get("no"), in_sample=True)
    parent = {c: p for p in root.iter() for c in p}
    for clause in root.iter("clause"):
        uri = qld_uri(doc, clause.get("id"))
        out.provisions.append({"uri": uri, "act_uri": act_uri, "jurisdiction": "qld", "number": clause.findtext("no"),
                               "heading": text_of(clause.find("heading")) if clause.find("heading") is not None else None,
                               "text_sha256": sha(text_of(clause, skip=("historynote",)))})
    for ref in root.iter("legref"):
        target = ref.get("target.doc.id")
        if not target or _inside(ref, parent, "historynote"):
            continue
        clause = _inside(ref, parent, "clause")
        if clause is None or target == doc:
            continue
        name = ref.find("name")
        m = re.match(r"act-(\d{4})-(\d+)$", target)
        out.act(qld_uri(target), "qld", text_of(name) if name is not None else None,
                m.group(1) if m else None, str(int(m.group(2))) if m else None)
        out.cite(qld_uri(doc, clause.get("id")), qld_uri(target, ref.get("refid")), qld_uri(target), "text")
    for note in root.iter("historynote"):
        clause = _inside(note, parent, "clause")
        affected = qld_uri(doc, clause.get("id")) if clause is not None else act_uri
        verb = None
        for n, txt in enumerate(note.iter("txt")):
            words = text_of(txt, skip=("b",)).split()
            if words and words[0] in QLD_VERBS:
                verb = QLD_VERBS[words[0]]
            elif txt.find("b") is not None or not words:
                verb = None               # a note line that is not an amendment, for example "Note ..."
            if verb is None:
                continue
            for k, (amending, provision) in enumerate(_qld_amending(txt)):
                out.act(qld_uri(amending), "qld", None, *_year_number(amending))
                aid = f"qld-{doc}-{sha(affected + str(n) + str(k) + amending)}"
                out.amendments[aid] = {"id": aid, "jurisdiction": "qld", "type": verb, "affected_uri": affected,
                                       "affected_act_uri": act_uri, "affecting_act_uri": qld_uri(amending),
                                       "affecting_uri": qld_uri(amending, provision) if provision else None,
                                       "applied": True, "in_force_date": None}


def _inside(e: ET.Element, parent: dict, tag: str) -> ET.Element | None:
    p = parent.get(e)
    while p is not None and p.tag != tag:
        p = parent.get(p)
    return p


def _year_number(doc: str) -> tuple[str | None, str | None]:
    m = re.match(r"act-(\d{4})-(\d+)$", doc)
    return (m.group(1), str(int(m.group(2)))) if m else (None, None)


def _qld_amending(txt: ET.Element) -> list[tuple[str, str | None]]:
    """The amending acts of one history line, each with its first provision: from legref, or from "1994 No. 83"."""
    out: dict[str, str | None] = {}
    for ref in txt.iter("legref"):
        d = ref.get("target.doc.id")
        if d and (d not in out or (out[d] is None and ref.get("refid"))):
            out[d] = out.get(d) or ref.get("refid")
    if not out:
        for y, n in re.findall(r"(\d{4}) No\.?\s*(\d+)", text_of(txt)):
            out.setdefault(qld_doc(y, n), None)
    return list(out.items())


# ------------------------------------------------------------------ run

PARSERS = {("uk", "act"): uk_act, ("uk", "effects"): uk_effects, ("qld", "act"): qld_act}


def parse(manifest_path: Path) -> Out:
    manifest = yaml.safe_load(Path(manifest_path).read_text(encoding="utf-8"))
    out = Out()
    for s in manifest["sources"]:
        PARSERS[(s["jurisdiction"], s["kind"])](Path(manifest_path).parent / s["file"], out)
    known = {p["uri"] for p in out.provisions}
    for a in out.amendments.values():
        a["affected_provision_uri"] = holder(a["affected_uri"], known)
    return out


def holder(uri: str, known: set[str]) -> str | None:
    """The known provision that is uri, or that holds it: the longest one that uri starts with, at a "/" or "#"."""
    best = None
    for k in known:
        if (uri == k or uri.startswith(k + "/") or uri.startswith(k + "-")) and (best is None or len(k) > len(best)):
            best = k
    return best


def write(out: Out, folder: Path) -> dict[str, int]:
    folder.mkdir(parents=True, exist_ok=True)
    rows = {"acts": sorted(out.acts.values(), key=lambda a: a["uri"]),
            "provisions": out.provisions,
            "citations": sorted(out.citations.values(), key=lambda c: (c["from_uri"], c["to_uri"])),
            "amendments": sorted(out.amendments.values(), key=lambda a: a["id"])}
    for name, rs in rows.items():
        (folder / f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rs),
                                              encoding="utf-8", newline="\n")
    return {k: len(v) for k, v in rows.items()}


def main(argv: list[str]) -> int:
    counts = write(parse(Path(opt(argv, "--manifest") or DEFAULT_MANIFEST)), Path(opt(argv, "--out") or "extracted"))
    print(", ".join(f"{n} {k}" for k, n in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
