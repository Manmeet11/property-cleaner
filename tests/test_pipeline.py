"""The whole import on the sample files, checked against the clean reference."""
from datetime import date

import pytest

from propclean.normalize import normalize_batch
from propclean.pipeline import run_import, summarize
from propclean.schema import map_columns, read_csv, to_canonical_rows
from propclean.validate import HistoryBaseline

TODAY = date(2026, 12, 23)
SKIP = {"record_id", "id", "source", "listed_date"}


def rows(rules, path):
    headers, data = read_csv(path)
    return to_canonical_rows(data, map_columns(headers, rules))


@pytest.fixture(scope="module")
def reference(rules, data_dir):
    return normalize_batch(rows(rules, data_dir / "properties.csv"), rules).records


@pytest.fixture(scope="module")
def result(rules, data_dir):
    return run_import(rows(rules, data_dir / "messy-properties.csv"), rules, today=TODAY)


@pytest.fixture(scope="module")
def summary(result, rules):
    return summarize(result, rules)


def test_merged_reference_houses_match_the_clean_file(result, reference):
    """The answer-key test: 30 houses, every field, exactly, except one
    genuine tie that is left for a person."""
    props = {p.key: p for p in result.properties}
    left_for_review = []
    for ref in reference:
        prop = props[ref.match_key]
        for f, expected in ref.values.items():
            if f in SKIP:
                continue
            if prop.values.get(f) is None:
                left_for_review.append((ref.values["id"], f))
            else:
                assert prop.values[f] == expected, (ref.values["id"], f)
    assert left_for_review == [("P030", "list_price")]


def test_the_tie_offers_both_prices(result, reference):
    p030 = next(r for r in reference if r.values["id"] == "P030")
    prop = next(p for p in result.properties if p.key == p030.match_key)
    issue = next(i for i in prop.issues if i.rule == "merge.conflict")
    assert {o["value"] for o in issue.detail["options"]} == {"$322,000", "$341,000"}


def test_headline_numbers(summary):
    assert summary["records_in"] == 187
    assert summary["records_rejected"] == 0
    assert summary["properties"] == 120
    assert summary["review_items"] == 26        # 12 truncated ZIPs, 8 no ZIP, 5 no price, 1 tie
    assert summary["properties_ready"] == 94


def test_problem_outcomes(summary):
    table = {row["problem"]: (row["found"], row["fixed"], row["left"], row["needs_person"])
             for row in summary["problems"]}
    assert table["City names"] == (66, 66, 0, 0)
    assert table["Duplicate records"] == (67, 67, 0, 0)
    # 20 impossible values: 10 replaced from a duplicate, 5 sqft left empty, 5 prices need a person
    assert table["Impossible values"] == (20, 10, 5, 5)
    assert table["Sources disagree"] == (3, 2, 0, 1)
    assert table["ZIP codes"] == (20, 8, 0, 12)
    assert table["Missing values"] == (59, 25, 26, 8)


def test_every_row_adds_up(summary):
    for row in summary["problems"]:
        assert row["found"] == row["fixed"] + row["left"] + row["needs_person"], row


def test_needs_a_person_matches_the_review_queue(result, summary):
    """The column total, the review item count and the properties not ready all agree."""
    total = sum(row["needs_person"] for row in summary["problems"])
    open_items = sum(1 for p in result.properties for i in p.issues if i.review) + len(result.candidates)
    assert total == open_items == summary["review_items"] == 26


def test_a_cleared_price_counts_under_its_cause_not_missing_values(result):
    issue = next(i for p in result.properties for i in p.issues
                 if i.rule == "merge.missing" and i.field == "list_price")
    assert issue.detail["cause_rule"].startswith("bounds.")
    assert "below the minimum" in issue.reason or "placeholder" in issue.reason


def test_every_source_gets_an_arrival_score(summary):
    assert set(summary["sources"]) == {"County Records", "Partner Feed", "Agent Spreadsheet",
                                       "Legacy System", "Manual Entry"}
    assert all(0 <= s["arrival_quality"] <= 100 for s in summary["sources"].values())


def test_no_near_duplicates_in_the_sample(result):
    assert result.candidates == []


def test_ready_means_nothing_to_decide(result, rules):
    from propclean.dedupe import is_ready
    assert all(is_ready(p, rules) == (not p.needs_review) for p in result.properties)


def _history_flags(result):
    return {p.key: [i for i in p.issues if i.rule == "history.outlier"] for p in result.properties
            if any(i.rule == "history.outlier" for i in p.issues)}


def test_history_flags_each_house_once_not_each_record(rules, data_dir, reference):
    # Three houses share the reference set's priciest numbers ($324/sqft against a
    # Texas-wide median of $92); one of them has two records.
    baseline = HistoryBaseline.from_properties([r.values for r in reference], rules)
    result = run_import(rows(rules, data_dir / "messy-properties.csv"), rules, today=TODAY, history=baseline)
    flags = _history_flags(result)
    assert len(flags) == 3 and all(len(f) == 1 for f in flags.values())
    assert not any(i.rule == "history.outlier" for r in result.records for i in r.issues)


def test_history_skips_prices_already_approved(rules, data_dir, reference):
    baseline = HistoryBaseline.from_properties([r.values for r in reference], rules)
    existing = {r.match_key: r.values for r in reference}
    result = run_import(rows(rules, data_dir / "messy-properties.csv"), rules, today=TODAY,
                        history=baseline, existing=existing)
    flags = _history_flags(result)
    assert len(flags) == 2                                   # the approved reference house is skipped
    assert not set(flags) & set(existing)


def test_second_import_against_approved_reference_settles_the_tie(rules, data_dir, reference):
    """With the reference loaded as approved data, P030's price is no longer
    a tie: the approved $322,000 stands, and the split is recorded."""
    existing = {r.match_key: r.values for r in reference}
    result = run_import(rows(rules, data_dir / "messy-properties.csv"), rules, today=TODAY, existing=existing)
    p030 = next(r for r in reference if r.values["id"] == "P030")
    prop = next(p for p in result.properties if p.key == p030.match_key)
    assert prop.values["list_price"] == 322000
    assert not any(i.rule == "merge.conflict" for i in prop.issues)
    assert any(i.rule == "merge.kept_approved" for i in prop.issues)


def test_import_is_repeatable(rules, data_dir, summary):
    again = run_import(rows(rules, data_dir / "messy-properties.csv"), rules, today=TODAY)
    assert summarize(again, rules) == summary
