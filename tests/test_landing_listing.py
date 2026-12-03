"""A stage listing must sort file dates as times, and count the files in each folder."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from discover_db import file_time, folder_stats  # noqa: E402


def test_dates_sort_as_times_not_as_text():
    # As text, "Wed, 8 Jul" sorts after "Mon, 3 Aug". As times, 3 Aug is newer.
    dates = sorted(file_time(d) for d in ("Wed, 8 Jul 2026 07:46:33 GMT", "Mon, 3 Aug 2026 03:11:05 GMT", "Wed, 3 Jun 2026 02:12:04 GMT"))
    assert dates[0] == "2026-06-03T02:12:04+00:00" and dates[-1] == "2026-08-03T03:11:05+00:00"


def test_a_date_that_is_not_a_date_is_kept_as_text():
    assert file_time("not a date") == "not a date"


def test_folders_below_the_stage_url():
    rows = [{"name": "s3://raw/legislation/rss/act/a.xml", "size": 10, "last_modified": "Fri, 10 Apr 2026 01:10:00 GMT"},
            {"name": "s3://raw/legislation/rss/bill/b.xml", "size": 5, "last_modified": "Sat, 11 Apr 2026 01:10:00 GMT"},
            {"name": "s3://raw/legislation/reference/x.pdf", "size": 7, "last_modified": "Mon, 11 May 2026 09:00:00 GMT"},
            {"name": "s3://raw/top.txt", "size": 1, "last_modified": "Mon, 11 May 2026 09:00:00 GMT"}]
    folders, total = folder_stats(rows, "s3://raw/")
    by = {f["folder"]: f for f in folders}
    assert total == 3 and set(by) == {"legislation/rss", "legislation/reference", "."}
    rss = by["legislation/rss"]
    assert rss["files"] == 2 and rss["bytes"] == 15 and rss["days"] == 2
    assert rss["first"].startswith("2026-04-10") and rss["last"].startswith("2026-04-11")


def test_a_stage_on_a_folder_counts_its_files_at_the_top():
    rows = [{"name": "s3://example-legislation-landing/PERMITS_TMP/SALES.csv.gz", "size": 3, "last_modified": "Mon, 3 Aug 2026 03:11:05 GMT"}]
    folders, total = folder_stats(rows, "s3://example-legislation-landing/PERMITS_TMP")
    assert total == 1 and folders[0]["folder"] == "." and folders[0]["files"] == 1
