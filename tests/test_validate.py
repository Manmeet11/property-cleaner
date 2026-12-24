from datetime import date

import pytest

from propclean.normalize import normalize_record
from propclean.validate import HistoryBaseline, check_bounds, check_ratios, is_placeholder, validate_record

TODAY = date(2026, 12, 23)

# A believable house: every ratio sits inside its band.
GOOD = {"list_price": 189000, "arv_estimate": 275000, "sqft": 1950, "rent_estimate_monthly": 2200,
        "beds": 3, "baths": 2, "year_built": 1980, "lot_sqft": 6000}


def house(**changes):
    return {**GOOD, **changes}


# --- layer 1 ----------------------------------------------------------------

@pytest.mark.parametrize("x, expected", [
    (9999999, True), (99999, True), (1234567, True), (11111, True),
    (9999, False), (189000, False), (100000, False), (1.5, False), ("9999999", False),
])
def test_placeholder(rules, x, expected):
    assert is_placeholder(x, rules.raw["validation"]["placeholders"]) is expected


@pytest.mark.parametrize("field, bad, rule", [
    ("list_price", 12, "bounds.too_low"),
    ("list_price", 1200, "bounds.too_low"),
    ("list_price", 9999999, "bounds.placeholder"),
    ("sqft", 120, "bounds.too_low"),
    ("sqft", 45000, "bounds.too_high"),
    ("year_built", 2031, "bounds.too_high"),
])
def test_impossible_values_are_cleared_with_original_kept(rules, field, bad, rule):
    values, issues = check_bounds(house(**{field: bad}), rules, TODAY)
    assert values[field] is None
    assert [(i.field, i.rule, i.action, i.before) for i in issues] == [(field, rule, "cleared", bad)]


def test_year_limit_moves_with_today(rules):
    _, issues = check_bounds(house(year_built=2027), rules, TODAY)
    assert issues == []                                   # next year is allowed (new builds)


def test_zero_beds_is_allowed(rules):
    assert check_bounds(house(beds=0), rules, TODAY)[1] == []


def test_good_house_passes(rules):
    assert check_bounds(GOOD, rules, TODAY)[1] == [] and check_ratios(GOOD, rules)[1] == []


# --- layer 2 ----------------------------------------------------------------

@pytest.mark.parametrize("field, bad", [
    ("list_price", 1890000),       # extra zero
    ("arv_estimate", 2750000),     # extra zero
    ("rent_estimate_monthly", 22000),   # rent is only checked against ARV, but ARV passes elsewhere
])
def test_single_wrong_field_is_identified(rules, field, bad):
    values, issues = check_ratios(house(**{field: bad}), rules)
    assert [(i.field, i.rule) for i in issues] == [(field, "ratio.culprit")]
    assert values[field] is None and issues[0].before == bad and issues[0].review


def test_sqft_typo_that_passes_bounds_is_identified(rules):
    # 1,950 typed as 19,500: inside the sqft bounds, but out of line with price and ARV.
    values, issues = check_ratios(house(sqft=19500), rules)
    assert [(i.field, i.rule) for i in issues] == [("sqft", "ratio.culprit")]


def test_ratios_skip_fields_cleared_by_layer_1(rules):
    # sqft=120 is cleared first, so price/sqft is never computed and the good price is safe.
    values, _ = check_bounds(house(sqft=120), rules, TODAY)
    values, issues = check_ratios(values, rules)
    assert issues == [] and values["list_price"] == 189000


def test_unclear_culprit_flags_all_and_clears_nothing(rules):
    # Only price and ARV present: one failing ratio, either could be wrong.
    values, issues = check_ratios({"list_price": 189000, "arv_estimate": 2750000}, rules)
    assert {(i.field, i.rule, i.action) for i in issues} == {
        ("list_price", "ratio.unresolved", "flagged"), ("arv_estimate", "ratio.unresolved", "flagged")}
    assert values["list_price"] == 189000 and values["arv_estimate"] == 2750000


def test_moderate_error_that_only_breaks_one_ratio_goes_to_review(rules):
    # Price 3x too high: fails price/ARV, but price/sqft's wide band still passes.
    values, issues = check_ratios(house(list_price=567000), rules)
    assert all(i.rule == "ratio.unresolved" and i.review for i in issues)
    assert values["list_price"] == 567000


# --- layer 3 ----------------------------------------------------------------

def approved(city, state, ppsf_values):
    return [{"city": city, "state": state, "list_price": p * 1000, "sqft": 1000} for p in ppsf_values]


def test_history_needs_enough_properties(rules):
    baseline = HistoryBaseline.from_properties(approved("Dallas", "TX", [100] * 9), rules)
    assert baseline.level_for({"city": "Dallas", "state": "TX"}) is None


def test_history_falls_back_to_state(rules):
    props = approved("Dallas", "TX", range(90, 96)) + approved("Houston", "TX", range(100, 106))
    baseline = HistoryBaseline.from_properties(props, rules)
    assert baseline.level_for({"city": "Dallas", "state": "TX"}) == ("state", "TX")


def test_history_prefers_city(rules):
    baseline = HistoryBaseline.from_properties(approved("Dallas", "TX", range(90, 102)), rules)
    assert baseline.level_for({"city": "Dallas", "state": "TX"})[0] == "city"


def test_history_flags_outlier_but_keeps_value(rules):
    baseline = HistoryBaseline.from_properties(approved("Dallas", "TX", range(90, 102)), rules)
    issue = baseline.check({"city": "Dallas", "state": "TX", "list_price": 400000, "sqft": 1000})
    assert issue.rule == "history.outlier" and issue.action == "flagged" and issue.after == 400000
    assert baseline.check({"city": "Dallas", "state": "TX", "list_price": 97000, "sqft": 1000}) is None


def test_reference_file_switches_on_texas_only(rules, data_dir):
    from propclean.schema import map_columns, read_csv, to_canonical_rows
    from propclean.normalize import normalize_batch
    headers, rows = read_csv(data_dir / "properties.csv")
    ref = normalize_batch(to_canonical_rows(rows, map_columns(headers, rules)), rules).records
    baseline = HistoryBaseline.from_properties([r.values for r in ref], rules)
    on = {st for st in ("TX", "GA", "MO", "TN", "IN")
          if baseline.level_for({"city": "Nowhere", "state": st})}
    assert on == {"TX"}


# --- whole record -----------------------------------------------------------

def test_unidentifiable_record_is_rejected(rules):
    record = normalize_record({"address": "", "city": "Dallas", "state": "TX"}, rules)
    result = validate_record(record, rules, today=TODAY)
    assert result.rejected and "address" in result.rejected


def test_future_listing_date_is_flagged(rules):
    record = normalize_record({"address": "1 Main St", "city": "Dallas", "state": "TX",
                               "listed_date": "2026-12-27"}, rules)
    result = validate_record(record, rules, today=TODAY)
    assert [i.rule for i in result.issues] == ["date.future"]


def test_validation_does_not_modify_its_input(rules):
    record = normalize_record({"address": "1 Main St", "city": "Dallas", "state": "TX",
                               "list_price": "12"}, rules)
    validate_record(record, rules, today=TODAY)
    assert record.values["list_price"] == 12
