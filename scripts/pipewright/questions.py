"""The open questions of a plan: one card for each question, in one column of the board.

PLAN calls questions() and writes the cards to plan.json "questions". REPORT and the HTML board
read them from there and do not compute a column themselves.

A card comes from the blockers and the target status of the plan items, and from the UNKNOWN claims:
  decision, conflict  an open item, or an item with a conflict         column "open"
  unknown             an UNKNOWN claim (with or without an item)       column "open"
  critic              a kept critic finding that the item does not list column "open"
  agreement           a proposed item with no decision record          column "proposed"
                      a proposed item with a decision record           column "awaiting owner"
  decided             a decided item that has a "question"             column "closed"
Items that name the same question ("question: Q#<id> ...") share one card. The card is in the
column of its least advanced item. A card "blocks" if one of its blockers makes an item blocked.
The text is the "question" of the item, or its target when the question is only a Q# ID.
The owners and the records come only from the items that the card is about (decision, conflict,
agreement, decided), not from the items that an unknown or a critic finding blocks.
The options are the answers that a person can choose on the HTML report: the "options" of the first
item of the card that has them (up to 4, each with "answer" and optional "source" and "recommended"),
and, for a card in "proposed" or "awaiting owner", "Confirm as written" first. "Confirm as written"
is the recommended option if no target option is recommended. "Not sure" and "Other" are always there.
The owners are the "confirm_by" of the target items: one role, or a list of roles. A card with no
owner shows "not named".
"""
from __future__ import annotations

import re

from pipewright import critic_findings as cf

COLUMNS = ("open", "proposed", "awaiting owner", "closed")
HARD = ("decision", "conflict", "unknown")
QID = re.compile(r"^(Q#[\w-]+)")
RECORD = re.compile(r"\b(D-\d+)\b")
NOT_NAMED = "not named"
CONFIRM = "Confirm as written"
MAX_OPTIONS = 4


def question_id(text: str | None) -> str | None:
    """The Q# ID at the start of a question, for example Q#l13-prod-account."""
    m = QID.match((text or "").strip())
    return m.group(1) if m else None


def owners_of(item: dict) -> list[str]:
    """The roles in "confirm_by": a string or a list of strings."""
    v = item.get("confirm_by")
    vals = [v] if isinstance(v, str) else v if isinstance(v, list) else []   # PLAN reports any other value as an error
    return [x for x in vals if isinstance(x, str) and x.strip()]


def options_of(item: dict) -> list[dict]:
    """The valid "options" of a target item. PLAN reports the others as errors."""
    v = item.get("options")
    return [o for o in v if isinstance(o, dict) and isinstance(o.get("answer"), str) and o["answer"].strip()] if isinstance(v, list) else []


def options_errors(v) -> list[str]:
    """What is wrong with the "options" of a target item: a list of 1 to 4 answers, at most one recommended."""
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_OPTIONS:
        return [f"'options' must be a list of 1 to {MAX_OPTIONS} answers"]
    errs = [f"option {n}: needs an 'answer'" for n, o in enumerate(v, 1)
            if not (isinstance(o, dict) and isinstance(o.get("answer"), str) and o["answer"].strip())]
    if sum(1 for o in v if isinstance(o, dict) and o.get("recommended")) > 1:
        errs.append("only one option can be 'recommended'")
    errs += [f"option {n}: '{CONFIRM}' is added for a proposed item: do not list it" for n, o in enumerate(v, 1)
             if isinstance(o, dict) and str(o.get("answer", "")).strip() == CONFIRM]
    return errs


def questions(items: list[dict], claims: list[dict]) -> list[dict]:
    cards: dict[str, dict] = {}

    def add(key: str, kind: str, column: str, text: str, item: dict | None = None, ask: str | None = None, blocks: bool = False,
            own: bool = True):
        c = cards.setdefault(key, {"id": key, "kinds": [], "column": column, "text": text, "ask": ask,
                                   "owners": [], "items": [], "phases": [], "records": [], "blocks": False, "options": []})
        if COLUMNS.index(column) < COLUMNS.index(c["column"]):
            c["column"], c["text"] = column, text      # the least advanced item gives the column and the text
        if kind not in c["kinds"]:
            c["kinds"].append(kind)
        c["blocks"] = c["blocks"] or blocks
        if item:
            if item["id"] not in c["items"]:
                c["items"].append(item["id"])
            if item.get("phase") is not None and (item["phase"], item.get("phase_title")) not in c["phases"]:
                c["phases"].append((item["phase"], item.get("phase_title")))
            for o in owners_of(item) if own else ():
                if o not in c["owners"]:
                    c["owners"].append(o)
            if own and not c["options"]:
                c["options"] = [{"answer": o["answer"].strip(), "source": o.get("source"), "recommended": bool(o.get("recommended"))}
                                for o in options_of(item)]
            for r in RECORD.findall(item.get("record") or "") if own else ():
                if r not in c["records"]:
                    c["records"].append(r)

    for i in items:
        q = i.get("question")
        key = question_id(q) or i["id"]
        text = q if q and q.strip() != key else i["target"]   # a bare Q# ID says nothing: show the target
        for b in i["blockers"]:
            if b["kind"] in ("decision", "conflict"):
                add(key, b["kind"], "open", b["text"], i, blocks=True)
            elif b["kind"] == "unknown":
                add(b["claim"], "unknown", "open", b["text"], i, blocks=True, own=False)
            elif b["kind"] == "critic":
                add(b["finding"], "critic", "open", b["text"], i, ask=b.get("recommendation") or None, blocks=cf.is_hard(b), own=False)
            elif b["kind"] == "agreement":
                add(key, "agreement", "awaiting owner" if i.get("record") else "proposed", text, i)
        if i.get("target_status") == "decided" and q:
            add(key, "decided", "closed", text, i)
    for c in claims:                                   # an UNKNOWN that no item names is still a question
        if c["class"] == "UNKNOWN":
            add(c["id"], "unknown", "open", c["statement"], blocks=False)
            cards[c["id"]]["ask"] = c.get("resolve_by")

    out = []
    for c in cards.values():
        phases = sorted(c.pop("phases"))
        if c["column"] in ("proposed", "awaiting owner"):
            c["options"].insert(0, {"answer": CONFIRM, "source": ", ".join(c["records"]) or None,
                                    "recommended": not any(o["recommended"] for o in c["options"])})
        if c["column"] == "closed":
            c["options"] = []
        out.append({**c, "phase": phases[0][0] if phases else None, "phase_title": phases[0][1] if phases else None})
    return sorted(out, key=lambda c: (COLUMNS.index(c["column"]), not c["blocks"], c["phase"] or 99, c["id"]))


def counts(cards: list[dict]) -> dict:
    return {"cards": len(cards), "by_column": {k: sum(1 for c in cards if c["column"] == k) for k in COLUMNS},
            "blocking": sum(1 for c in cards if c["blocks"])}


MAX_TEXT = 2000
CHOICES = ("not sure", "other")


def answer_entries(plan: dict, data, system: str, can_decide: set[str] | None = None) -> tuple[list[dict], list[str], list[str]]:
    """Check an answers file that the HTML report downloaded, and make the entries of a grill-me round.

    The file is input from outside: each answer must name an open card of this plan, with the same
    question text, and one of its options, "not sure" or "other" with a text. The answer text of an
    option comes from the plan, not from the file. The file cannot make a decision: an answer is
    "decided" only for the items in can_decide (given by the person who records the round), else "proposed".
    "not sure" is "discuss". An answer to a card that is only an UNKNOWN is a "fact". Returns (entries, errors, warnings). Use the entries only if there is no error.
    """
    errs, warns, out = [], [], []
    if not isinstance(data, dict) or not isinstance(data.get("answers"), list):
        return [], ["the file is not an answers file of the report: it needs an 'answers' list"], []
    if data.get("system") != system:
        errs.append(f"the file is for system '{data.get('system')}', not '{system}'")
    if data.get("target_sha256") != (plan.get("inputs") or {}).get("target_sha256"):
        warns.append("the report of the file is from an earlier TARGET.yml. Each answer is checked against the current questions.")
    by = data.get("by")
    if not isinstance(by, str) or not by.strip() or len(by) > 200:
        errs.append("'by' must name who answered (up to 200 characters)")
        by = ""
    cards = {c["id"]: c for c in plan.get("questions") or []}
    can = can_decide or set()
    seen = set()
    for n, a in enumerate(data["answers"], 1):
        if not isinstance(a, dict):
            errs.append(f"answer {n}: not an object")
            continue
        cid = a.get("card")
        c = cards.get(cid) if isinstance(cid, str) else None
        where = f"answer {n} ({cid})"
        if not c:
            errs.append(f"{where}: no question of the plan has this ID")
            continue
        if cid in seen:
            errs.append(f"{where}: the file answers this question twice")
            continue
        seen.add(cid)
        if c["column"] == "closed":
            errs.append(f"{where}: the question is closed")
            continue
        if a.get("question") != c["text"]:
            errs.append(f"{where}: the question changed after the answer. Answer it again on the current report")
            continue
        choice, opts = a.get("choice"), c.get("options") or []
        if isinstance(choice, str) and choice.isdigit() and 1 <= int(choice) <= len(opts):
            answer = opts[int(choice) - 1]["answer"]
        elif choice == "other":
            answer = a.get("answer")
            if not isinstance(answer, str) or not answer.strip() or len(answer) > MAX_TEXT:
                errs.append(f"{where}: 'other' needs an answer of 1 to {MAX_TEXT} characters")
                continue
            answer = "".join(ch for ch in answer.strip() if ch.isprintable() or ch in "\n\t")
        elif choice == "not sure":
            answer = None
        else:
            errs.append(f"{where}: choice '{choice}' is not an option of the question, 'not sure' or 'other'")
            continue
        rec = next((o["answer"] for o in opts if o["recommended"]), None)
        for item in c["items"] or [cid]:
            verdict = ("discuss" if answer is None else "fact" if c["kinds"] == ["unknown"]
                       else "decided" if item in can else "proposed")
            out.append({"item": item, "question": c["text"], "recommended": rec, "answer": answer, "verdict": verdict,
                        "card": cid, "note": f"Answered on the report by {by.strip()} ({str(a.get('at') or '')[:10]}), question {cid}."})
    return out, errs, warns
