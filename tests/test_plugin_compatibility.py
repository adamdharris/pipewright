"""Static compatibility tests for VS Code, Claude Code, and Copilot CLI plugin integration.

Verifies manifests, skill frontmatters, manual invocation controls,
directory-relative root resolution, script paths independent of cwd and environment,
question tool contracts, command labeling, and safety gates.
"""

import json
import re
from pathlib import Path
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"
EXPECTED_SKILLS = {
    "architecture-review",
    "compare-runs",
    "debate",
    "explain",
    "grill-me",
    "plan-critic",
    "preflight",
    "run",
    "status",
}


def load_skill(skill_name: str):
    skill_path = SKILLS_DIR / skill_name / "SKILL.md"
    assert skill_path.is_file(), f"Missing SKILL.md for {skill_name}"
    content = skill_path.read_text(encoding="utf-8")
    parts = content.split("---", 2)
    assert len(parts) >= 3, f"Invalid frontmatter in {skill_path}"
    frontmatter = yaml.safe_load(parts[1])
    body = parts[2]
    return frontmatter, body, skill_path


def test_plugin_manifest_unchanged():
    manifest_path = REPO_ROOT / ".claude-plugin" / "plugin.json"
    assert manifest_path.is_file()
    data = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert data.get("name") == "pipewright"
    assert isinstance(data.get("version"), str) and data.get("version")
    assert isinstance(data.get("description"), str) and data.get("description")
    assert isinstance(data.get("author"), dict) and data.get("author")
    assert "$schema" not in data
    assert "openai" not in data


def test_marketplace_manifest_unchanged():
    marketplace_path = REPO_ROOT / ".claude-plugin" / "marketplace.json"
    assert marketplace_path.is_file()
    data = json.loads(marketplace_path.read_text(encoding="utf-8"))

    assert data.get("name") == "pipewright"
    assert isinstance(data.get("owner"), dict) and data.get("owner")
    plugins = data.get("plugins", [])
    assert len(plugins) == 1
    plugin = plugins[0]
    assert plugin.get("name") == "pipewright"
    assert plugin.get("source") == "./"


def test_skills_exist_and_names_match():
    found_skills = {p.name for p in SKILLS_DIR.iterdir() if p.is_dir()}
    assert found_skills == EXPECTED_SKILLS

    for skill_name in EXPECTED_SKILLS:
        fm, body, path = load_skill(skill_name)
        assert fm.get("name") == skill_name, f"Skill {skill_name} name mismatch in frontmatter"
        assert ":" not in fm.get("name"), "Skill name must not contain namespace prefix"
        assert "/" not in fm.get("name"), "Skill name must not contain slash prefix"
        for key in fm.keys():
            assert "openai" not in key.lower()


def test_skill_frontmatter_controls_and_hints():
    manual_only = {"compare-runs", "debate", "grill-me", "plan-critic", "run"}
    for skill_name in EXPECTED_SKILLS:
        fm, body, path = load_skill(skill_name)
        if skill_name in manual_only:
            assert fm.get("disable-model-invocation") is True, (
                f"Skill {skill_name} must retain disable-model-invocation: true"
            )
        else:
            assert fm.get("disable-model-invocation") is not True

        if skill_name == "run":
            assert fm.get("argument-hint") == "[system] [--stale | --from <step> | --only <step>] [--skip-db]"
        else:
            assert "argument-hint" not in fm


def test_script_path_resolution_independent_of_cwd_and_env(monkeypatch, tmp_path):
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)

    for skill_name in EXPECTED_SKILLS:
        fm, body, path = load_skill(skill_name)
        skill_dir = path.resolve().parent
        plugin_root = skill_dir.parent.parent
        assert plugin_root == REPO_ROOT
        scripts_dir = plugin_root / "scripts"
        assert scripts_dir.is_dir()

        referenced_scripts = re.findall(r'<plugin>/scripts/([a-zA-Z0-9_]+\.py)', body)
        assert referenced_scripts, f"Skill {skill_name} does not reference any <plugin>/scripts/*.py"
        for script_name in referenced_scripts:
            script_file = scripts_dir / script_name
            assert script_file.is_file(), f"Referenced script {script_name} not found in {scripts_dir}"


def test_root_instructions_in_markdown():
    for skill_name in EXPECTED_SKILLS:
        fm, body, path = load_skill(skill_name)
        lower_body = body.lower()
        assert "two folder" in lower_body or "two level" in lower_body, (
            f"Skill {skill_name} must instruct ascending two folders/levels from the loaded file"
        )
        assert "optional" in lower_body or "not guaranteed" in lower_body, (
            f"Skill {skill_name} must state CLAUDE_PLUGIN_ROOT is optional or not guaranteed"
        )
        assert "workspace" in lower_body, (
            f"Skill {skill_name} must clearly distinguish plugin root from workspace"
        )


def test_question_tool_portability_in_grill_me():
    fm, body, path = load_skill("grill-me")
    assert "vscode_askquestions" in body.lower()
    assert "ask_user" in body.lower()
    assert "askuserquestion" in body.lower()
    assert "stop" in body.lower()
    assert "4 questions" in body.lower() or "up to 4" in body.lower()


def test_question_tool_portability_in_preflight():
    fm, body, path = load_skill("preflight")
    assert "vscode_askquestions" in body.lower()
    assert "ask_user" in body.lower()
    assert "askuserquestion" in body.lower()
    assert "stop" in body.lower()
    assert "8 questions" in body.lower()
    assert "follow-up" in body.lower()


def test_pipewright_run_labeling_and_cli_reference():
    for skill_name in ["preflight", "status"]:
        fm, body, path = load_skill(skill_name)
        if "/pipewright:run" in body:
            assert "vs code" in body.lower() or "claude" in body.lower(), (
                f"Skill {skill_name} must label /pipewright:run with client context"
            )
            assert "/skills list" in body or "/skills info" in body, (
                f"Skill {skill_name} must refer CLI users to /skills list or /skills info"
            )


def test_safety_gates_preserved():
    _, run_body, _ = load_skill("run")
    assert "ask before assess" in run_body.lower()
    assert "--skip-db" in run_body

    _, status_body, _ = load_skill("status")
    assert "assess queries the database" in status_body.lower()

    _, compare_body, _ = load_skill("compare-runs")
    assert "--apply" in compare_body
    assert "approved" in compare_body.lower()

    _, grill_body, _ = load_skill("grill-me")
    assert "checkpoint" in grill_body.lower()
    assert "rollback" in grill_body.lower()


def test_no_em_dashes_in_skills():
    em_dash = "\u2014"
    for skill_name in EXPECTED_SKILLS:
        fm, body, path = load_skill(skill_name)
        assert em_dash not in path.read_text(encoding="utf-8"), (
            f"Em dash found in {path}"
        )
