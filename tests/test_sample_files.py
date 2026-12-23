"""Run normalization over the provided files and check the outcomes we
established while exploring the data. The clean reference file doubles as an
answer key: good data must come through untouched, and every reference house
must be findable in the messy file by its key."""
from collections import Counter

import pytest

from propclean.normalize import normalize_batch
from propclean.schema import map_columns, read_csv, to_canonical_rows


def load(rules, path):
    headers, rows = read_csv(path)
    mapping = map_columns(headers, rules)
    assert mapping.ok, mapping.problems()
    return normalize_batch(to_canonical_rows(rows, mapping), rules)


@pytest.fixture(scope="module")
def messy(rules, data_dir):
    return load(rules, data_dir / "messy-properties.csv")


@pytest.fixture(scope="module")
def clean(rules, data_dir):
    return load(rules, data_dir / "properties.csv")


def rule_counts(batch):
    return Counter(i.rule for r in batch.records for i in r.issues)


def test_good_data_is_never_flagged(clean):
    flagged = [i for r in clean.records for i in r.issues if i.action != "fixed"]
    assert flagged == []


def test_cities_collapse_to_seven(messy):
    assert {r.values["city"] for r in messy.records} == {
        "Atlanta", "Dallas", "Fort Worth", "Houston", "Indianapolis", "Kansas City", "Memphis"}


def test_sources_collapse_to_five(messy):
    assert {r.values["source"] for r in messy.records} == {
        "County Records", "Partner Feed", "Agent Spreadsheet", "Legacy System", "Manual Entry"}


def test_187_rows_are_120_houses(messy):
    assert len(messy.records) == 187
    assert len({r.match_key for r in messy.records}) == 120


def test_every_reference_house_is_found_in_the_messy_file_with_its_duplicates(messy, clean):
    messy_keys = Counter(r.match_key for r in messy.records)
    for ref in clean.records:
        assert messy_keys[ref.match_key] >= 2, ref.values["address"]


def test_source_id_is_not_used_for_identity(messy):
    # P031 appears on three different houses; they must stay three houses.
    p031 = {r.match_key for r in messy.records if r.values.get("id") == "P031"}
    assert len(p031) == 3


def test_zip_outcomes(messy):
    counts = rule_counts(messy)
    assert counts["zip.truncated"] == 15
    assert counts["zip.plus4_trimmed"] == 5
    assert counts["zip.leading_zero_restored"] == 0   # none of these states start with 0
    assert sum(r.values["zip"] is None for r in messy.records) == 12 + 15


def test_every_date_is_resolved_from_evidence(messy):
    decisions = {g[-1]: d for g, d in messy.date_decisions.items()}
    assert decisions["-"].order == "DMY" and decisions["-"].day_first_evidence == 25
    assert decisions["/"].order == "MDY" and decisions["/"].month_first_evidence == 19
    assert all(r.values["listed_date"] is not None for r in messy.records)
    assert rule_counts(messy)["date.ambiguous"] == 0


def test_formatted_numbers_are_parsed(messy):
    assert rule_counts(messy)["number.format"] == 17     # 12 prices + 5 sqft
    assert all(isinstance(r.values["list_price"], (int, float)) for r in messy.records)


def test_every_change_keeps_the_original_value(messy):
    for record in messy.records:
        for issue in record.issues:
            assert issue.before is not None and issue.reason


def test_normalization_is_stable(rules, messy):
    """Running the cleaned values through again changes nothing further
    (apart from dates and numbers, which are now typed values)."""
    rows = [{k: ("" if v is None else str(v)) for k, v in r.values.items()} for r in messy.records]
    again = normalize_batch(rows, rules)
    assert [r.match_key for r in again.records] == [r.match_key for r in messy.records]
    assert not [i for r in again.records for i in r.issues if i.field in ("city", "address", "source")]
