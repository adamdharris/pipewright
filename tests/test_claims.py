"""The claim validator must stop unsupported statements from becoming findings."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_claims import validate  # noqa: E402

MODEL = {"entities": [{"id": "obj:A"}, {"id": "obj:B"}],
         "relations": [{"id": "reads:obj:A->obj:B", "confidence": "inferred"}, {"id": "writes:obj:A->obj:B", "confidence": "observed"}]}
CHECKS = {"results": [{"check": "c1", "status": "fired"}]}
EVIDENCE = {"R-1"}


def errors(claims):
    return validate(claims, MODEL, EVIDENCE, CHECKS)["errors"]


def test_finding_needs_evidence():
    assert any("must cite evidence" in e for e in errors([{"id": "F1", "class": "FINDING", "statement": "x", "entities": ["obj:A"]}]))


def test_finding_on_inferred_relations_only_is_refused():
    c = {"id": "F1", "class": "FINDING", "statement": "x", "evidence": ["R-1"], "entities": ["obj:A"], "relations": ["reads:obj:A->obj:B"]}
    assert any("must be an ASSUMPTION" in e for e in errors([c]))


def test_finding_with_observed_relation_passes():
    c = {"id": "F1", "class": "FINDING", "statement": "x", "evidence": ["R-1"], "entities": ["obj:A"],
         "relations": ["reads:obj:A->obj:B", "writes:obj:A->obj:B"], "checks": ["c1"]}
    assert errors([c]) == []


def test_unknown_references_are_refused():
    c = {"id": "F1", "class": "FINDING", "statement": "x", "evidence": ["R-404"], "entities": ["obj:Z"]}
    errs = errors([c])
    assert any("evidence R-404" in e for e in errs) and any("entity obj:Z" in e for e in errs)


def test_assumption_and_unknown_need_their_fields():
    errs = errors([{"id": "A1", "class": "ASSUMPTION", "statement": "x"}, {"id": "U1", "class": "UNKNOWN", "statement": "y"}])
    assert any("basis" in e for e in errs) and any("how to resolve" in e for e in errs)


def test_a_fired_check_needs_a_finding_that_cites_it():
    c = {"id": "A1", "class": "ASSUMPTION", "statement": "x", "basis": "b", "if_wrong": "w", "checks": ["c1"]}
    assert "check c1 fired, but no FINDING cites it" in errors([c])
    assert "check c1 fired, but no FINDING cites it" not in errors([{"id": "F1", "class": "FINDING", "statement": "x", "evidence": ["R-1"], "checks": ["c1"]}])
