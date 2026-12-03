"""The open-questions board: each question of the plan is on exactly one card, in the right column."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_plan import plan  # noqa: E402
from pipewright.questions import COLUMNS, question_id  # noqa: E402
from render_html import board  # noqa: E402
from test_plan import CHECKS, MODEL, PHASES  # noqa: E402

UNKNOWN = {"id": "U-1", "class": "UNKNOWN", "statement": "who writes the files", "entities": ["obj:RAW.T"], "resolve_by": "ask the exporter"}
LOOSE = {"id": "U-2", "class": "UNKNOWN", "statement": "an object in no item", "entities": [], "resolve_by": "find it"}


def item(i, status, **over):
    return {"id": i, "area": "raw_storage", "target": f"target of {i}", "status": status, "source": ["P1"], **over}


def board_of(*items, claims=()):
    out, errs = plan(MODEL, list(claims), CHECKS, {"sources": {"P1": {"doc": "d"}}, "items": list(items)}, PHASES)
    assert errs == []
    return out, {c["id"]: c for c in out["questions"]}


def test_every_blocker_and_question_is_on_exactly_one_card():
    """Fails if a blocker or a Q# of the target drops off the board, or is on two cards."""
    out, cards = board_of(item("T-1", "open", question="Q#a1-prod. Which account?"),
                          item("T-2", "proposed", question="Q#b2-name"),
                          item("T-3", "proposed", current=["schema:RAW"]),
                          item("T-4", "decided", record="decisions/D-007-x.md", question="Q#c3-done"),
                          claims=[UNKNOWN, LOOSE])
    expected = set()
    for i in out["items"]:
        for b in i["blockers"]:
            expected.add(b["claim"] if b["kind"] == "unknown" else question_id(i["question"]) or i["id"])
        if i["target_status"] == "decided" and i["question"]:
            expected.add(question_id(i["question"]))
    expected.add("U-2")
    ids = [c["id"] for c in out["questions"]]
    assert sorted(ids) == sorted(set(ids)) and set(ids) == expected
    assert out["counts"]["questions"]["cards"] == len(ids)


def test_the_column_comes_from_the_status_and_the_record():
    """Fails if a proposal with a decision record is not shown as waiting for its owner, or a decided question stays open."""
    _, cards = board_of(item("T-1", "open", question="Q#a1-prod. Which account?"),
                        item("T-2", "proposed"),
                        item("T-3", "proposed", record="decisions/D-030-raw.md", confirm_by="the platform architect"),
                        item("T-4", "decided", record="decisions/D-007-x.md", question="Q#c3-done"))
    assert cards["Q#a1-prod"]["column"] == "open" and cards["Q#a1-prod"]["blocks"]
    assert cards["T-2"]["column"] == "proposed" and not cards["T-2"]["blocks"] and cards["T-2"]["owners"] == []
    assert cards["T-3"]["column"] == "awaiting owner" and cards["T-3"]["records"] == ["D-030"]
    assert cards["T-3"]["owners"] == ["the platform architect"]
    assert cards["Q#c3-done"]["column"] == "closed"


def test_items_with_one_question_share_a_card_in_the_least_advanced_column():
    """Fails if one question shows once for each item, or the card hides that one item is still open."""
    _, cards = board_of(item("T-1", "proposed", record="decisions/D-001-a.md", question="Q#r1-raw-db"),
                        item("T-2", "open", question="Q#r1-raw-db: which database?"))
    c = cards["Q#r1-raw-db"]
    assert c["items"] == ["T-1", "T-2"] and c["column"] == "open" and c["text"].startswith("Q#r1-raw-db: which")
    assert set(c["kinds"]) == {"agreement", "decision"}


def test_an_unknown_does_not_take_the_owner_of_the_item_it_blocks_and_a_bare_id_shows_the_target():
    """Fails if a card names the owner or the record of an item that it only blocks, or shows a Q# ID as its only text."""
    _, cards = board_of(item("T-1", "proposed", current=["schema:RAW"], record="decisions/D-002-z.md", confirm_by="the DBA",
                             question="Q#r9-name"), claims=[UNKNOWN])
    assert cards["U-1"]["owners"] == [] and cards["U-1"]["records"] == [] and cards["U-1"]["items"] == ["T-1"]
    assert cards["Q#r9-name"]["owners"] == ["the DBA"] and cards["Q#r9-name"]["text"] == "target of T-1"


def test_an_unknown_blocks_only_through_an_item():
    """Fails if an UNKNOWN that no item names is lost, or is shown as a blocker."""
    _, cards = board_of(item("T-1", "proposed", current=["schema:RAW"]), claims=[UNKNOWN, LOOSE])
    assert cards["U-1"]["blocks"] and cards["U-1"]["items"] == ["T-1"] and cards["U-1"]["ask"] == "ask the exporter"
    assert not cards["U-2"]["blocks"] and cards["U-2"]["items"] == [] and cards["U-2"]["column"] == "open"


def test_an_empty_confirm_by_is_an_error_and_a_list_gives_each_owner():
    """Fails if a target can give an owner field with no role in it, or a card loses one of two owners."""
    for bad in (" ", [], ["a", ""], 3):
        errs = plan(MODEL, [], CHECKS, {"sources": {"P1": {"doc": "d"}}, "items": [item("T-1", "proposed", confirm_by=bad)]}, PHASES)[1]
        assert any("confirm_by" in e for e in errs), bad
    _, cards = board_of(item("T-1", "proposed", question="Q#x"), item("T-2", "proposed", question="Q#x", confirm_by=["RAMCATE", "the DBA"]))
    assert cards["Q#x"]["owners"] == ["RAMCATE", "the DBA"]


def test_the_html_board_has_one_column_for_each_state_and_one_card_for_each_question():
    """Fails if the board loses a card, or a filter has no value for a card owner."""
    out, cards = board_of(item("T-1", "open", question="Q#a1-prod. Which account?"),
                          item("T-2", "proposed", record="decisions/D-002-b.md", confirm_by="the DBA <ops>"),
                          claims=[LOOSE])
    page = board(out)
    assert re.findall(r'<section class="qcol ([a-z-]+)"', page) == [k.replace(" ", "-") for k in COLUMNS]
    assert page.count('<article class="qcard') == len(cards)
    assert "<option>the DBA &lt;ops&gt;</option>" in page and 'data-owner="the DBA &lt;ops&gt;"' in page   # escaped


def test_text_that_looks_like_a_tag_stays_text_in_the_html():
    """Fails if the report drops <ENV> from APP_<ENV>_DB, or lets HTML in a target text into the page."""
    from render_html import md_html
    out = md_html("One database APP_<ENV>_DB.\n\n<script>alert(1)</script>\n\n| T |\n|---|\n| `APP_<ENV>_DB` <b>x</b> |")
    assert "APP_&lt;ENV&gt;_DB" in out and "<script" not in out and "<b>" not in out and "<code>APP_&lt;ENV&gt;_DB</code>" in out


def test_a_proposal_gets_confirm_as_written_and_target_options_are_checked():
    """Fails if a proposed question has no recommended answer, or a target can give 5 options or two recommended ones."""
    _, cards = board_of(item("T-1", "proposed", record="decisions/D-001-a.md",
                             options=[{"answer": "Use Iceberg", "source": "RS#option-3"}]),
                        item("T-2", "open", question="Q#k", options=[{"answer": "A"}, {"answer": "B", "recommended": True}]),
                        item("T-3", "decided", record="r", question="Q#done"))
    assert [(o["answer"], o["recommended"]) for o in cards["T-1"]["options"]] == [("Confirm as written", True), ("Use Iceberg", False)]
    assert [o["answer"] for o in cards["Q#k"]["options"]] == ["A", "B"] and cards["Q#k"]["options"][1]["recommended"]
    assert cards["Q#done"]["options"] == []
    for bad in ([{"answer": str(n)} for n in range(5)], [{"answer": "a", "recommended": True}, {"answer": "b", "recommended": True}],
                [{"source": "x"}], "A", [{"answer": "Confirm as written"}]):
        errs = plan(MODEL, [], CHECKS, {"sources": {"P1": {"doc": "d"}}, "items": [item("T-1", "proposed", options=bad)]}, PHASES)[1]
        assert any("option" in e for e in errs), bad


def test_each_item_of_a_card_gets_its_answer_panel_and_the_card_links_to_it():
    """Fails if an item in the plan has no panel for its question, or a closed question can still be answered."""
    from render_html import with_panels
    out, _ = board_of(item("T-AB-1", "proposed", question="Q#x"), item("T-AB-2", "proposed", question="Q#x"),
                      item("T-AB-3", "decided", record="r", question="Q#done"))
    body = ('<h2>Phase 1</h2><h3 id="t-ab-1-a">T-AB-1 (a)</h3><p>x</p><h3 id="t-ab-2-a">T-AB-2 (a)</h3><p>y</p>'
            '<h3 id="t-ab-3-a">T-AB-3 (a)</h3>')
    page = with_panels(body, out)
    assert page.count('<div class="qpanel" data-card="Q#x"') == 2 and 'data-card="Q#done"' not in page
    assert "also on T-AB-2" in page and "also on T-AB-1" in page and 'value="1" data-answer="Confirm as written"' in page
    assert page.index('data-card="Q#x"') < page.index("T-AB-2 (a)")       # under its own item, not the next one
    assert 'href="#plan-full/t-ab-1-a">Answer</a>' in board(out, {"T-AB-1": "t-ab-1-a", "T-AB-2": "t-ab-2-a"})


def answers_file(out, *answers, **over):
    return {"system": "toy", "target_sha256": (out.get("inputs") or {}).get("target_sha256"), "by": "Ann (DBA)",
            "answers": list(answers), **over}


def test_an_answers_file_becomes_round_entries_and_cannot_decide_by_itself():
    """Fails if the file can make a decision, change the text of an option, or lose an item of a shared question."""
    from pipewright.questions import answer_entries
    out, cards = board_of(item("T-1", "proposed", question="Q#x"), item("T-2", "proposed", question="Q#x"), item("T-3", "proposed"))
    q = cards["Q#x"]["text"]
    f = answers_file(out, {"card": "Q#x", "question": q, "choice": "1", "answer": "something else", "verdict": "decided"},
                     {"card": "T-3", "question": cards["T-3"]["text"], "choice": "not sure"})
    entries, errs, _ = answer_entries(out, f, "toy", can_decide={"T-2"})
    assert errs == []
    assert [(e["item"], e["answer"], e["verdict"]) for e in entries] == [
        ("T-1", "Confirm as written", "proposed"), ("T-2", "Confirm as written", "decided"), ("T-3", None, "discuss")]
    assert all(e["recommended"] == "Confirm as written" and "Ann (DBA)" in e["note"] for e in entries)


def test_a_bad_answers_file_gives_errors_and_no_entries():
    """Fails if an answer to a changed, closed, unknown or repeated question, or a choice that is not an option, gets through."""
    from pipewright.questions import answer_entries
    out, cards = board_of(item("T-1", "proposed"), item("T-3", "decided", record="r", question="Q#done"))
    t = cards["T-1"]["text"]
    cases = {
        "no question": {"card": "T-9", "question": "x", "choice": "1"},
        "closed": {"card": "Q#done", "question": cards["Q#done"]["text"], "choice": "1"},
        "changed": {"card": "T-1", "question": t + " (old)", "choice": "1"},
        "not an option": {"card": "T-1", "question": t, "choice": "7"},
        "'other' needs": {"card": "T-1", "question": t, "choice": "other", "answer": " "},
    }
    for word, a in cases.items():
        entries, errs, _ = answer_entries(out, answers_file(out, a), "toy")
        assert entries == [] or errs, word
        assert any(word in e for e in errs), (word, errs)
    _, errs, _ = answer_entries(out, answers_file(out, {"card": "T-1", "question": t, "choice": "1"}, {"card": "T-1", "question": t, "choice": "1"}), "toy")
    assert any("twice" in e for e in errs)
    _, errs, _ = answer_entries(out, answers_file(out, system="other", by=""), "toy")
    assert any("system" in e for e in errs) and any("'by'" in e for e in errs)
    _, errs, _ = answer_entries(out, [1, 2], "toy")
    assert errs


def test_an_answer_to_an_unknown_is_a_fact_on_each_item_it_blocks():
    """Fails if the answer to an UNKNOWN is recorded as a proposal, or on only one of its items."""
    from pipewright.questions import answer_entries
    out, cards = board_of(item("T-1", "proposed", current=["schema:RAW"]), claims=[UNKNOWN])
    f = answers_file(out, {"card": "U-1", "question": cards["U-1"]["text"], "choice": "other", "answer": "The RnLS team (S-001)."})
    entries, errs, _ = answer_entries(out, f, "toy", can_decide={"T-1"})
    assert errs == [] and [(e["item"], e["verdict"], e["answer"]) for e in entries] == [("T-1", "fact", "The RnLS team (S-001).")]
