"""The legislation case study: the pinned sample, its licences, and the parser that gives both jurisdictions one shape."""
import json
import sys
from pathlib import Path

import yaml

CASE = Path(__file__).resolve().parents[1] / "examples" / "legislation"
sys.path.insert(0, str(CASE / "pipeline"))
import fetch  # noqa: E402
import parse  # noqa: E402

MANIFEST = CASE / "sample" / "manifest.yml"
UK = "http://www.legislation.gov.uk/id/"
QLD = "https://www.legislation.qld.gov.au/view/html/inforce/current/"


def manifest() -> dict:
    return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))


def test_every_sample_file_has_the_sha256_of_the_manifest():
    assert fetch.check(manifest(), MANIFEST.parent) == []


def test_the_sample_is_small_licensed_and_uk_public_general_acts_only():
    srcs = manifest()["sources"]
    assert sum((MANIFEST.parent / s["file"]).stat().st_size for s in srcs) <= fetch.SAMPLE_LIMIT
    assert {s["jurisdiction"] for s in srcs} == {"uk", "qld"}
    for s in srcs:
        assert s["licence"] == {"uk": "OGL-UK-3.0", "qld": "CC-BY-4.0"}[s["jurisdiction"]], s["id"]
        if s["jurisdiction"] == "uk":                        # EUR-Lex derived content is under other terms
            assert "/ukpga/" in s["url"] and "/eur" not in s["url"], s["url"]
    text = (CASE / "ATTRIBUTION.md").read_text(encoding="utf-8")
    assert "Open Government Licence v3.0" in text and "CC BY 4.0" in text
    assert all(s["file"] in text for s in srcs)


def test_a_changed_sample_file_fails_the_check(tmp_path):
    m = manifest()
    for s in m["sources"]:
        f = tmp_path / s["file"]
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes((MANIFEST.parent / s["file"]).read_bytes())
    (tmp_path / m["sources"][0]["file"]).write_bytes(b"<changed/>")
    assert fetch.check(m, tmp_path) == [f"{m['sources'][0]['id']}: {m['sources'][0]['file']} does not have the sha256 of the manifest"]


def parsed() -> parse.Out:
    return parse.parse(MANIFEST)


def test_both_jurisdictions_parse_into_provisions_citations_and_amendments():
    out = parsed()
    sample = {a["uri"]: a for a in out.acts.values() if a["in_sample"]}
    assert sample[UK + "ukpga/1978/30"]["title"] == "Interpretation Act 1978"
    assert sample[QLD + "act-1992-026"]["title"] == "Legislative Standards Act 1992"
    by = lambda j, rows: [r for r in rows if r["jurisdiction"] == j]  # noqa: E731
    assert len(by("uk", out.provisions)) == 41                       # NumberOfProvisions="41" in the CLML
    assert len(by("qld", out.provisions)) == 29                      # the clause elements
    vias = {c["via"] for c in out.citations.values()}
    assert vias == {"text", "annotation"}
    assert by("uk", out.amendments.values()) and by("qld", out.amendments.values())


def test_known_facts_of_the_sample_are_in_the_output():
    out = parsed()
    amd = list(out.amendments.values())
    # UK: section 23ZA was inserted by the European Union (Withdrawal) Act 2018 (2018 c. 16), schedule 8
    assert any(a["affected_uri"] == UK + "ukpga/1978/30/section/23ZA" and a["affecting_act_uri"] == UK + "ukpga/2018/16"
               and a["type"] == "inserted" for a in amd)
    # Queensland: "s 9A ins 1995 No. 38 s 35"
    assert any(a["affected_uri"] == QLD + "act-1992-026#sec.9A" and a["type"] == "inserted"
               and a["affecting_uri"] == QLD + "act-1995-038#sec.35" for a in amd)
    # Queensland: section 10A cites the Evidence Act 1977 in its words
    assert (QLD + "act-1992-026#sec.10A", QLD + "act-1977-047") in out.citations
    assert out.acts[QLD + "act-1977-047"]["title"] == "Evidence Act 1977"
    assert out.citations[(QLD + "act-1992-026#sec.10A", QLD + "act-1977-047")]["via"] == "text"


def test_every_edge_has_both_ends_and_amendments_find_their_provision():
    out = parsed()
    acts, provisions = set(out.acts), {p["uri"] for p in out.provisions}
    assert all(p["act_uri"] in acts for p in out.provisions)
    assert all(c["from_uri"] in provisions and c["to_act_uri"] in acts for c in out.citations.values())
    for a in out.amendments.values():
        assert a["affecting_act_uri"] in acts and a["affected_act_uri"] in acts
        assert a["affected_provision_uri"] is None or a["affected_provision_uri"] in provisions
    held = [a for a in out.amendments.values() if a["affected_provision_uri"]]
    assert len(held) > 0.7 * len(out.amendments)                       # most changes are to a section
    sub = next(a for a in out.amendments.values() if a["affected_uri"] == UK + "ukpga/1978/30/section/17/2")
    assert sub["affected_provision_uri"] == UK + "ukpga/1978/30/section/17"


def test_the_output_is_the_same_each_time(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    counts = parse.write(parsed(), a)
    parse.write(parsed(), b)
    assert counts == {k: sum(1 for _ in open(a / f"{k}.jsonl", encoding="utf-8")) for k in counts}
    for name in counts:
        assert (a / f"{name}.jsonl").read_bytes() == (b / f"{name}.jsonl").read_bytes(), name
    row = json.loads((a / "amendments.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert set(row) == {"id", "jurisdiction", "type", "affected_uri", "affected_provision_uri", "affected_act_uri",
                        "affecting_act_uri", "affecting_uri", "applied", "in_force_date"}
