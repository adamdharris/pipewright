"""Content packs (packs.py): folders of policy, checks and plan content laid over the plugin's own."""
import os
import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import packs  # noqa: E402
from pipewright import policy as P  # noqa: E402
from pipewright.core import PLUGIN_ROOT  # noqa: E402


def write(d: Path, rel: str, data) -> Path:
    f = d / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return f


def plugin(rel: str) -> dict:
    return yaml.safe_load((PLUGIN_ROOT / rel).read_text(encoding="utf-8"))


def test_no_pack_gives_the_plugin_content():
    assert packs.dirs() == [PLUGIN_ROOT]
    for rel in ("checks/catalogue.yml", "checks/repo_catalogue.yml", "plan/approach.yml", "plan/phases.yml",
                "plan/critic.yml", "preflight/questions.yml"):
        assert packs.load(rel) == plugin(rel), rel
    assert packs.fingerprint() == []


def test_a_pack_overrides_a_check_by_id_and_adds_one(tmp_path, monkeypatch):
    write(tmp_path / "pack", "checks/catalogue.yml", {"checks": [
        {"id": "no-data-quality-controls", "basis": "Our team requires tests on every model."},
        {"id": "team-only-check", "title": "A team check", "function": "no_data_quality_controls"}]})
    monkeypatch.setenv("PIPEWRIGHT_PACKS", str(tmp_path / "pack"))
    base = plugin("checks/catalogue.yml")["checks"]
    got = packs.load("checks/catalogue.yml")["checks"]
    assert [c["id"] for c in got] == [c["id"] for c in base] + ["team-only-check"]
    over = next(c for c in got if c["id"] == "no-data-quality-controls")
    old = next(c for c in base if c["id"] == "no-data-quality-controls")
    assert over == {**old, "basis": "Our team requires tests on every model."}


def test_later_pack_wins_and_scope_packs_are_relative_to_the_workspace(tmp_path, monkeypatch):
    write(tmp_path / "a", "plan/critic.yml", {"status": "a", "lenses": [{"id": "cost", "text": "from a"}]})
    write(tmp_path / "ws" / "b", "plan/critic.yml", {"status": "b"})
    monkeypatch.setenv("PIPEWRIGHT_PACKS", str(tmp_path / "a"))
    got = packs.load("plan/critic.yml", {"packs": ["b"]}, tmp_path / "ws")
    assert packs.dirs({"packs": ["b"]}, tmp_path / "ws") == [PLUGIN_ROOT, (tmp_path / "a").resolve(), (tmp_path / "ws" / "b").resolve()]
    assert got["status"] == "b"
    assert next(x for x in got["lenses"] if x["id"] == "cost")["text"] == "from a"


def test_a_missing_pack_stops_the_run(tmp_path):
    with pytest.raises(SystemExit, match="Content pack not found"):
        packs.dirs({"packs": ["nowhere"]}, tmp_path)


def test_a_pack_adds_a_policy_source_and_cannot_weaken_autonomy(tmp_path):
    pack = tmp_path / "pack"
    write(pack, "policy/team.yml", {"source": "TP", "kind": "team_paper", "title": "Team paper", "doc": "team:paper.md", "status": "agreed",
                                    "rules": [{"id": "TP-L1", "text": "Land files once.", "areas": ["load"]}]})
    write(pack, "policy/autonomy.yml", {"max_items": 99, "min_confidence": 0.9, "escalate": {"words": ["regulator"]}})
    base = P.load()
    pol = P.load(scope={"packs": [str(pack)]})
    assert set(pol.rules) == set(base.rules) | {"TP-L1"}
    assert pol.rules["TP-L1"]["source"] == "TP" and pol.sources["TP"]["title"] == "Team paper"
    assert pol.autonomy["max_items"] == base.autonomy["max_items"]          # 99 would be weaker
    assert pol.autonomy["min_confidence"] == 0.9                            # stricter is kept
    assert "regulator" in pol.autonomy["escalate"]["words"]


def test_a_pack_source_with_a_known_key_replaces_it(tmp_path):
    write(tmp_path / "pack", "policy/vendor.yml", {"source": "V", "kind": "vendor", "title": "Our vendor digest", "status": "agreed",
                                                    "rules": [{"id": "V-OURS-1", "text": "One rule.", "areas": ["load"]}]})
    pol = P.load(scope={"packs": [str(tmp_path / "pack")]})
    assert [r for r in pol.rules if r.startswith("V-")] == ["V-OURS-1"]
    assert pol.sources["V"]["title"] == "Our vendor digest"


def test_the_fingerprint_follows_the_pack_content(tmp_path):
    f = write(tmp_path / "pack", "checks/catalogue.yml", {"checks": []})
    scope = {"packs": [str(tmp_path / "pack")]}
    one = packs.fingerprint(scope)
    f.write_text("checks: []\r\n", encoding="utf-8", newline="")
    assert packs.fingerprint(scope) == one            # a line end change is not a content change
    f.write_text("checks: [{id: x}]\n", encoding="utf-8")
    assert packs.fingerprint(scope) != one
    assert one[0]["path"] == str((tmp_path / "pack").resolve())
    two = packs.fingerprint(scope)
    write(tmp_path / "pack", "archive/notes.yml", {"not": "content"})
    assert packs.fingerprint(scope) == two            # only the content that pipewright reads counts


def test_rules_rank_by_the_kind_of_their_source_not_its_name(tmp_path):
    for key, kind, status in (("ACME", "vendor", "agreed"), ("HOW", "practice", "draft"), ("PAPER", "team_paper", "agreed"),
                              ("DRAFT", "team_paper", "draft")):
        write(tmp_path, f"{key.lower()}.yml", {"source": key, "kind": kind, "status": status,
                                               "rules": [{"id": f"{key}-1", "text": "A rule.", "areas": ["load"]}]})
    write(tmp_path, "autonomy.yml", plugin("policy/autonomy.yml"))
    pol = P.load(tmp_path)
    rank = pol.autonomy["rank"]
    assert pol.rank_of_rule("ACME-1") == rank["vendor"]
    assert pol.rank_of_rule("HOW-1") == rank["practice"]
    assert pol.rank_of_rule("PAPER-1") == rank["agreed_rule"]
    assert pol.rank_of_rule("DRAFT-1") == rank["draft_rule"]
    assert pol.sources["ACME"]["kind"] == "vendor"


@pytest.mark.parametrize("data, says", [
    ({"source": "TP", "rules": []}, "kind None is not one of"),
    ({"source": "TP", "kind": "paper", "rules": []}, "kind 'paper' is not one of"),
    ({"source": "tp", "kind": "team_paper", "rules": []}, "source 'tp' does not match"),
    ({"source": "TP", "kind": "team_paper", "rules": [{"id": "OTHER-1"}]}, "rule ID 'OTHER-1' must be TP-<ID>"),
    ({"source": "TP", "kind": "team_paper", "rules": [{"id": "TP-lower"}]}, "rule ID 'TP-lower' must be TP-<ID>"),
])
def test_a_policy_file_must_name_its_kind_and_prefix_its_rule_ids(tmp_path, data, says):
    write(tmp_path, "x.yml", data)
    with pytest.raises(SystemExit, match=re.escape(says)):
        P.load(tmp_path)


def test_conventions_merge_the_ticket_key_by_key_and_set_the_infra_folders(tmp_path, monkeypatch):
    from pipewright import conventions
    default = conventions.load()
    assert not default.ticket_required and default.valid_ticket("ABC-123") and not default.valid_ticket("abc")
    assert default.infra_re.search("terraform/main.py") and not default.infra_re.search("cloudinfra-core/main.py")
    write(tmp_path / "a", "conventions.yml", {"ticket": {"required": True}})
    write(tmp_path / "b", "conventions.yml", {"ticket": {"label": "Jira key"}, "infra_folders": [r"cloudinfra[\w-]*"]})
    monkeypatch.setenv("PIPEWRIGHT_PACKS", os.pathsep.join([str(tmp_path / "a"), str(tmp_path / "b")]))
    cv = conventions.load()
    assert cv.ticket_required and cv.ticket_label == "Jira key" and cv.valid_ticket("ABC-123")
    assert cv.infra_re.search("cloudinfra-core/main.py") and not cv.infra_re.search("terraform/main.py")
