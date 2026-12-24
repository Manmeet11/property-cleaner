from datetime import date, datetime, timezone

import pytest

from propclean.pipeline import run_import, summarize
from propclean.report import (date_notes, fixes_table, format_time, headline, quality, quality_history, source_trends,
                              upgrade)
from propclean.schema import map_columns, read_csv, to_canonical_rows


@pytest.fixture(scope="module")
def summary(rules, data_dir):
    headers, rows = read_csv(data_dir / "messy-properties.csv")
    result = run_import(to_canonical_rows(rows, map_columns(headers, rules)), rules, today=date(2026, 12, 23))
    return summarize(result, rules)


def test_headline(summary):
    assert headline(summary) == ("187 rows arrived from 5 sources and became 120 properties; 67 rows were "
                                 "duplicates of others. 94 are ready to use; 26 properties need a decision.")


def test_headline_singular_and_all_ready():
    s = {"records_in": 1, "properties": 1, "properties_ready": 1, "records_rejected": 0,
         "sources": {"County Records": {}}, "problems": []}
    assert headline(s) == "1 row arrived from 1 source and became 1 property. All of them are ready to use."


def test_headline_mentions_rejections():
    s = {"records_in": 3, "properties": 1, "properties_ready": 1, "records_rejected": 2,
         "sources": {"A": {}}, "problems": []}
    assert "2 rows couldn't be matched to a house and were rejected." in headline(s)


def test_fixes_table(summary):
    table = {r["Problem"]: r for r in fixes_table(summary)}
    assert table["Impossible values"] == {"Problem": "Impossible values", "Found": 20, "Fixed automatically": 10,
                                          "Left empty or flagged": 5, "Needs a person": 5}
    assert sum(r["Needs a person"] for r in table.values()) == summary["review_items"]


def test_old_format_reports_still_show():
    old = {"records_in": 2, "properties": 1, "properties_ready": 1, "records_rejected": 0, "sources": {"A": {}},
           "problems": [{"problem": "Duplicate records", "before": 1, "after": 0}]}
    assert upgrade(old)["upgraded_from_old_format"]
    assert fixes_table(old)[0]["Fixed automatically"] == 1
    assert "1 row was a duplicate of another" in headline(old)


def _q(id, kind, quality, rows=187, status="applied", at=None):
    return {"id": id, "kind": kind, "status": status, "filename": f"f{id}.csv",
            "imported_at": at or datetime(2026, 12, 24, 6, 16, tzinfo=timezone.utc),
            "summary": {"arrival_quality": quality, "records_in": rows}}


def test_quality_compares_with_the_previous_regular_import():
    current = _q(3, "regular", 86.5)
    imports = [current, _q(2, "reference", 100.0), _q(1, "regular", 80.7)]
    assert quality(current, imports) == {"value": 86.5, "previous": 80.7, "delta": 5.8, "note": None}
    assert quality(imports[2], imports)["delta"] is None                  # first import
    assert quality(imports[1], imports)["note"] == "Reference data isn't compared with other imports."


def test_a_tiny_file_is_not_compared():
    tiny = _q(2, "regular", 0.0, rows=3)
    result = quality(tiny, [tiny, _q(1, "regular", 80.7)])
    assert result["delta"] is None and result["note"] == "Too few rows to compare (3 rows; needs 5)."


def test_comparison_skips_earlier_tiny_files():
    current = _q(3, "regular", 85.0)
    imports = [current, _q(2, "regular", 0.0, rows=1), _q(1, "regular", 80.0)]
    assert quality(current, imports)["previous"] == 80.0


def test_chart_has_one_point_per_import_labelled_by_date():
    imports = [_q(1, "regular", 80.7, at=datetime(2026, 12, 24, 6, 16, tzinfo=timezone.utc)),
               _q(2, "regular", 20.0, at=datetime(2026, 12, 24, 14, 5, tzinfo=timezone.utc)),
               _q(3, "regular", 0.0, rows=2), _q(4, "reference", 100.0)]
    points = quality_history(imports, "America/Los_Angeles")
    assert [(p["import"], p["quality"]) for p in points] == [("#1 Dec 23", 80.7), ("#2 Dec 24", 20.0)]


def test_times_are_shown_in_the_viewers_timezone():
    stored = datetime(2026, 12, 24, 6, 16, tzinfo=timezone.utc)
    assert format_time(stored, "America/Los_Angeles") == "Dec 23, 22:16"
    assert format_time(stored.replace(tzinfo=None), "America/Los_Angeles") == "Dec 23, 22:16"   # SQLite
    assert format_time(stored, "Not/AZone") == "Dec 24, 06:16"                                # falls back to UTC


def test_date_notes(summary):
    notes = date_notes(summary)
    assert "Dates written with '-' were read day first: 25 of them can only be read that way" in notes[0]
    assert "month first: 19" in notes[1]


def _imp(i, kind, sources, status="applied"):
    return {"id": i, "kind": kind, "status": status,
            "summary": {"sources": {n: {"records": 10, "arrival_quality": q, "problems": {}} for n, q in sources.items()}}}


def test_source_trends_compare_with_the_last_regular_import():
    current = _imp(4, "regular", {"Partner Feed": 80.0, "Manual Entry": 90.0, "New Feed": 50.0})
    earlier = [current,
               _imp(3, "reference", {"Partner Feed": 100.0}),            # reference imports don't count
               _imp(2, "regular", {"Partner Feed": 74.2}),
               _imp(1, "regular", {"Manual Entry": 90.2, "Partner Feed": 10.0})]
    rows = {r["Source"]: r for r in source_trends(current, earlier)}
    assert rows["Partner Feed"]["Compared with last time"] == "Better by 5.8 points (was 74.2%)"
    assert rows["Manual Entry"]["Compared with last time"] == "No change"
    assert rows["New Feed"]["Compared with last time"] == "First import from this source"
    assert [r["Source"] for r in source_trends(current, earlier)][0] == "New Feed"   # worst first


def test_rolled_back_imports_are_ignored_in_trends():
    current = _imp(3, "regular", {"Partner Feed": 80.0})
    earlier = [_imp(2, "regular", {"Partner Feed": 20.0}, status="rolled_back"), _imp(1, "regular", {"Partner Feed": 70.0})]
    assert source_trends(current, earlier)[0]["Compared with last time"] == "Better by 10 points (was 70%)"


def test_history_rows():
    from propclean.report import history_rows
    events = [{"at": datetime(2026, 12, 24, 6, 16, tzinfo=timezone.utc), "actor": "rules:abc123", "entity": "record",
               "entity_id": "1:5", "field": "list_price", "rule": "number.format", "action": "fixed",
               "before": "$144,000.0", "after": 144000, "reason": "Removed currency symbols."},
              {"at": datetime(2026, 12, 24, 7, 0, tzinfo=timezone.utc), "actor": "user:Manmeet", "entity": "property",
               "entity_id": "k", "field": "list_price", "rule": "review.decided", "action": "changed",
               "before": None, "after": 322000, "reason": "Matches the listing"}]
    rows = history_rows(events, "America/Los_Angeles")
    assert rows[0]["Who"] == "Manmeet" and rows[0]["To"] == "322000" and rows[0]["When"] == "Dec 23, 23:00"
    assert rows[1] == {"When": "Dec 23, 22:16", "Who": "Rules (abc123)", "What": "Fixed", "Field": "list_price",
                       "From": "$144,000.0", "To": "144000", "Why": "Removed currency symbols.",
                       "Rule": "number.format", "Record": "1:5"}


def test_a_source_with_few_rows_is_not_compared_and_goes_last():
    current = {"id": 3, "kind": "regular", "status": "applied", "summary": {"sources": {
        "Partner Feed": {"records": 1, "arrival_quality": 0.0, "problems": {}},
        "County Records": {"records": 40, "arrival_quality": 90.0, "problems": {}}}}}
    earlier = [current, {"id": 1, "kind": "regular", "status": "applied", "summary": {"sources": {
        "Partner Feed": {"records": 31, "arrival_quality": 74.2, "problems": {}},
        "County Records": {"records": 38, "arrival_quality": 84.2, "problems": {}}}}}]
    rows = source_trends(current, earlier)
    assert [r["Source"] for r in rows] == ["County Records", "Partner Feed"]
    assert rows[1]["Compared with last time"] == "Too few rows to compare (1 row; needs 5)"
    assert rows[0]["Compared with last time"] == "Better by 5.8 points (was 84.2%)"


def test_a_source_is_compared_with_its_last_import_that_had_enough_rows():
    def imp(i, rows, q):
        return {"id": i, "kind": "regular", "status": "applied",
                "summary": {"sources": {"Partner Feed": {"records": rows, "arrival_quality": q, "problems": {}}}}}
    current = imp(3, 30, 80.0)
    assert source_trends(current, [current, imp(2, 2, 0.0), imp(1, 31, 74.2)])[0]["Compared with last time"] \
        == "Better by 5.8 points (was 74.2%)"
    assert source_trends(current, [current, imp(2, 2, 0.0)])[0]["Compared with last time"] \
        == "No earlier import with at least 5 rows from this source"
