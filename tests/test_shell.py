"""The shell is the same on the report and the map, and its script is allowed by the page policy."""
import base64
import hashlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import runs, shell  # noqa: E402
from pipewright.theme import TOKENS  # noqa: E402


def test_the_script_hash_is_the_hash_of_the_inline_script():
    page = shell.frame("report", "<p>rail</p>", "<p>main</p>", "Report sections")
    inline = re.search(r"<script>(.*?)</script>", page, re.S).group(1)
    sha = base64.b64encode(hashlib.sha256(inline.encode("utf-8")).digest()).decode()
    assert shell.script_hash() == f"'sha256-{sha}'"


def test_the_open_tab_is_marked_and_the_map_tabs_are_hash_links_in_the_map():
    report = shell.top_bar("report")
    assert '<a href="index.html" data-tab="report" aria-current="page">' in report
    assert 'href="pipeline-map.html#target" data-tab="target">' in report
    in_map = shell.top_bar("current")
    assert 'href="#current" data-tab="current" aria-current="page"' in in_map and 'href="index.html"' in in_map


def test_the_panel_button_controls_the_left_panel():
    page = shell.frame("current", "", "", "Map controls")
    assert 'id="railbtn"' in page and 'aria-controls="rail"' in page and '<aside id="rail" class="rail" aria-label="Map controls">' in page
    assert page.index('id="rail"') < page.index("<script>") < page.index('<main id="main"')   # the script runs before the main area is drawn


def test_every_colour_in_the_shell_is_a_theme_token():
    used = set(re.findall(r"var\(--([a-z0-9_-]+)", shell.CSS)) - {"top", "rail-w"}
    assert used <= set(TOKENS)


def run(analysis, name, title, pages=True):
    d = analysis / name
    (d / "html").mkdir(parents=True)
    (d / "SCOPE.yml").write_text(f"system: {name}\ntitle: {title!r}\n", encoding="utf-8")
    if pages:
        (d / "html" / "index.html").write_text("", encoding="utf-8")
    return d


def test_the_selector_lists_the_pipelines_with_pages_and_the_current_one(tmp_path):
    hold = tmp_path / "hold" / ".modernise" / "analysis"          # a holding workspace with more than one run
    run(hold, "acme", "Permits ingestion")
    run(hold, "legislation", "legislation")
    new = run(hold, "new", "New one", pages=False)
    run(hold, "empty", "", pages=False)
    assert shell.pipelines(new, "new") == [("acme", "Permits ingestion", "../../acme/html/"),
                                           ("legislation", "Legislation", "../../legislation/html/"), ("new", "New one", "")]


def test_the_selector_finds_runs_in_other_repositories_through_the_run_index(tmp_path):
    acme = run(tmp_path / "org" / "acme-dbt" / ".modernise" / "analysis", "acme", "Permits")
    leg = run(tmp_path / "org" / "legislation-dbt" / ".modernise" / "analysis", "legislation", "Legislation")
    runs.register("acme", acme)
    runs.register("legislation", leg)
    assert shell.pipelines(leg, "legislation") == [("acme", "Permits", "../../../../../acme-dbt/.modernise/analysis/acme/html/"),
                                                   ("legislation", "Legislation", "")]


def test_a_run_on_another_drive_gets_a_file_url(tmp_path, monkeypatch):
    def other_drive(path, start):
        raise ValueError("path is on mount 'D:', start on mount 'C:'")
    monkeypatch.setattr(shell.os.path, "relpath", other_drive)
    link = shell.html_link(tmp_path / "a", tmp_path / "b b")
    assert link.startswith("file:") and link.endswith("/b%20b/html/")


def test_the_selector_opens_the_same_page_of_another_pipeline():
    pipes = [("acme", "Permits ingestion", "../../acme/html/"), ("legislation", "Legislation", "")]
    report = shell.top_bar("report", system="legislation", pipes=pipes)
    assert '<a href="../../acme/html/index.html">Permits ingestion<small>acme</small></a>' in report
    assert '<a href="index.html" aria-current="page">Legislation</a>' in report
    assert "<span>Legislation</span>" in report
    assert 'href="../../acme/html/pipeline-map.html#current"' in shell.top_bar("current", system="legislation", pipes=pipes)
    assert 'id="pipes"' not in shell.top_bar("report")


def test_the_files_tab_shows_only_when_the_pipeline_has_files():
    assert 'data-tab="files"' not in shell.top_bar("report")
    assert '<a href="pipeline-map.html#files" data-tab="files">' in shell.top_bar("report", files=True)
    assert 'href="#files" data-tab="files"' in shell.top_bar("current", files=True)
