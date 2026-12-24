from datetime import date

import pytest

from propclean.review import EditRefused, choices_for, parse_edit, priority, show, suggest, track_record

TODAY = date(2026, 12, 23)


def item(rule, field="list_price", action="flagged", before=None, after=None, detail=None, id=1):
    return {"id": id, "rule": rule, "field": field, "action": action, "before": before, "after": after,
            "detail": detail or {}}


def summary(choices):
    return [(c.decision, c.label, c.value) for c in choices]


TIE = {"options": [{"value": "$322,000", "raw": 322000, "sources": ["Legacy System"]},
                   {"value": "$341,000", "raw": 341000, "sources": ["County Records"]}]}
SAMPLE_TRACK = {"Legacy System": (2, 2), "County Records": (0, 2), "Partner Feed": (2, 2)}


def test_tie_suggests_the_source_with_the_better_record_on_this_field(rules):
    tie = item("merge.conflict", detail=TIE)
    assert summary(choices_for(tie, None, rules, SAMPLE_TRACK)) == [
        ("approve", "Use $322,000 (Legacy System), suggested", 322000),
        ("edit", "Use $341,000 (County Records)", 341000)]
    assert suggest(tie, SAMPLE_TRACK, rules).explanation == (
        "Suggested because, when sources disagreed on a price before, the final value matched "
        "Legacy System 2 of 2, County Records 0 of 2.")


@pytest.mark.parametrize("track, why", [
    ({}, "not every source here has disagreed on a price at least 2 times"),
    ({"Legacy System": (2, 2), "County Records": (1, 1)}, "not every source"),
    ({"Legacy System": (2, 3), "County Records": (2, 3)}, "equal track records"),
])
def test_no_suggestion_without_enough_evidence(rules, track, why):
    tie = item("merge.conflict", detail=TIE)
    result = suggest(tie, track, rules)
    assert result.value is None and why in result.explanation
    assert all(c.decision == "edit" for c in choices_for(tie, None, rules, track))


def test_old_items_without_raw_values_still_get_buttons(rules):
    old_tie = item("merge.conflict", detail={"options": [{"value": "$322,000", "sources": ["Legacy System"]},
                                                         {"value": "$341,000", "sources": ["County Records"]}],
                                             "suggestion": "$341,000"})
    assert [c.value for c in choices_for(old_tie, None, rules, SAMPLE_TRACK)] == [322000, 341000]
    old_change = item("merge.proposed_change", before="$189,000", after="$199,000")
    assert [c.value for c in choices_for(old_change, 189000, rules)] == [199000, 189000]


def test_track_record_counts_only_settled_disagreements():
    supplied = {
        "a": [("Legacy System", 218000), ("County Records", 206000), ("Partner Feed", 218000)],   # disagreement
        "b": [("Legacy System", 100000), ("County Records", 100000)],                           # agreement: not counted
        "c": [("Legacy System", 150000), ("County Records", None)],                             # $12 cleared: not counted
        "d": [("Legacy System", 322000), ("County Records", 341000)],                           # unsettled tie
        "e": [("Legacy System", 90000), ("Legacy System", 90000), ("County Records", 95000)],   # once per source
    }
    finals = {"a": 218000, "b": 100000, "c": 150000, "d": None, "e": 90000}
    assert track_record(supplied, finals) == {"Legacy System": (2, 2), "County Records": (0, 2), "Partner Feed": (1, 1)}


def test_sample_file_track_record(rules, data_dir):
    from propclean.pipeline import run_import
    from propclean.schema import map_columns, read_csv, to_canonical_rows
    headers, rows = read_csv(data_dir / "messy-properties.csv")
    result = run_import(to_canonical_rows(rows, map_columns(headers, rules)), rules, today=TODAY)
    supplied = {k: [(r.values["source"], r.values["list_price"]) for r in recs] for k, recs in result.groups.items()}
    finals = {p.key: p.values["list_price"] for p in result.properties}
    assert track_record(supplied, finals) == {"Agent Spreadsheet": (1, 1), "County Records": (0, 2),
                                              "Legacy System": (2, 2), "Partner Feed": (2, 2)}


def test_years_are_shown_without_a_thousands_separator(rules):
    assert show("year_built", 2009) == "2009"
    assert show("list_price", 2009) == "$2,009" and show("sqft", 2009) == "2,009"
    from propclean.validate import check_bounds
    _, issues = check_bounds({"year_built": 2031}, rules, TODAY)
    assert issues[0].reason == "Year built 2031 is above the maximum of 2027. Cleared."


def test_proposed_change_approve_takes_new_reject_keeps_old(rules):
    change = item("merge.proposed_change", detail={"old": 189000, "new": 199000})
    assert summary(choices_for(change, 189000, rules)) == [
        ("approve", "Accept $199,000", 199000), ("reject", "Keep $189,000", 189000)]


def test_truncated_zip_offers_its_candidates(rules):
    z = item("zip.truncated", field="zip", action="cleared", detail={"candidates": ["64140", "64141"]})
    assert [c.value for c in choices_for(z, None, rules)] == ["64140", "64141"]


def test_ambiguous_date_offers_both_readings_as_dates(rules):
    d = item("date.ambiguous", field="listed_date", action="cleared",
             detail={"candidates": ["2026-02-04", "2026-04-02"]})
    assert [c.value for c in choices_for(d, None, rules)] == [date(2026, 2, 4), date(2026, 4, 2)]
    assert choices_for(d, None, rules)[0].label == "Use Feb 4, 2026"


def test_missing_critical_value_can_only_be_typed(rules):
    assert choices_for(item("merge.missing", action="flagged"), None, rules) == []


def test_cleared_culprit_can_be_restored_but_not_left_empty_when_critical(rules):
    culprit = item("ratio.culprit", action="cleared", before=1890000)
    assert summary(choices_for(culprit, None, rules)) == [("reject", "Restore $1,890,000", 1890000)]


def test_cleared_culprit_on_a_non_critical_field_can_stay_empty(rules):
    culprit = item("ratio.culprit", field="arv_estimate", action="cleared", before=2750000)
    assert [c.label for c in choices_for(culprit, None, rules)] == ["Restore $2,750,000", "Leave it empty"]


def test_flagged_value_can_be_kept_and_cleared_only_if_not_critical(rules):
    outlier = item("history.outlier", after=400000)
    assert summary(choices_for(outlier, 400000, rules)) == [("approve", "Keep $400,000", 400000)]
    arv = item("ratio.unresolved", field="arv_estimate", after=2750000)
    assert [c.label for c in choices_for(arv, 2750000, rules)] == ["Keep $2,750,000", "Clear it"]


def test_no_choice_ever_empties_a_critical_field(rules):
    for rule, action in [("merge.conflict", "flagged"), ("merge.proposed_change", "flagged"),
                         ("ratio.culprit", "cleared"), ("ratio.unresolved", "flagged"),
                         ("history.outlier", "flagged"), ("zip.state_mismatch", "flagged"),
                         ("merge.missing", "flagged"), ("number.unparseable", "cleared")]:
        for f in ("list_price", "zip"):
            for c in choices_for(item(rule, field=f, action=action, before=1, after=1,
                                      detail={"old": 1, "new": 2}), 1, rules):
                assert c.value is not None, (rule, f, c.label)


def test_queue_order_puts_duplicates_and_prices_first():
    items = [item("zip.truncated", id=1), item("merge.missing", id=2), item("duplicate.possible", id=3),
             item("merge.conflict", id=4)]
    assert [i["id"] for i in sorted(items, key=priority)] == [3, 4, 2, 1]


# --- typed edits ------------------------------------------------------------

@pytest.mark.parametrize("field, text, values, expected", [
    ("zip", "64141", {"state": "MO"}, "64141"),
    ("zip", " 64141-1234 ", {"state": "MO"}, "64141"),
    ("list_price", "$215,000", {}, 215000),
    ("list_price", "215k", {}, 215000),
    ("beds", "3", {}, 3),
    ("listed_date", "2026-03-09", {}, date(2026, 3, 9)),
    ("listed_date", "17-11-2026", {}, date(2026, 11, 17)),
    ("property_type", "sfr", {}, "Single Family"),
])
def test_good_edits(rules, field, text, values, expected):
    assert parse_edit(field, text, values, rules, today=TODAY) == expected


@pytest.mark.parametrize("field, text, values, message", [
    ("zip", "6414", {"state": "MO"}, "last digit is missing"),
    ("zip", "76114", {"state": "MO"}, "isn't in MO's ZIP range"),
    ("zip", "hello", {"state": "MO"}, "isn't a ZIP"),
    ("list_price", "12", {}, "below the minimum"),
    ("list_price", "9999999", {}, "placeholder"),
    ("list_price", "about 200k", {}, "isn't a number"),
    ("listed_date", "05-04-2026", {}, "YYYY-MM-DD"),
    ("address", "1 Main St", {}, "decides which house"),
    ("list_price", "  ", {}, "Type a value"),
])
def test_edits_go_through_the_same_checks_as_imports(rules, field, text, values, message):
    with pytest.raises(EditRefused, match=message):
        parse_edit(field, text, values, rules, today=TODAY)


def test_fractions_are_shown_without_trailing_zeros():
    assert show("baths", 2.5) == "2.5" and show("baths", 2.25) == "2.25" and show("baths", 2.0) == "2"
    assert show("list_price", 1234.5) == "$1,234.50"            # money keeps its cents
