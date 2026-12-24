from datetime import date

import pytest

from propclean.dedupe import (Property, find_possible_duplicates, group_records, is_ready, merge_property,
                              one_edit_apart, split_address)
from propclean.normalize import normalize_record
from propclean.rules import load_rules
from propclean.validate import validate_record

RULES = load_rules()

TODAY = date(2026, 12, 23)
BASE = {"address": "100 Oak St", "city": "Dallas", "state": "TX", "zip": "75236",
        "list_price": "189000", "beds": "3", "baths": "2", "sqft": "1950"}


def rec(rid, source, **changes):
    row = {**BASE, "record_id": rid, "source": source, **changes}
    return validate_record(normalize_record(row, RULES), RULES, today=TODAY)


def merge(records, **kw):
    return merge_property(records[0].match_key, records, RULES, **kw)


def rules_of(prop):
    return {(i.field, i.rule) for i in prop.issues}


# --- grouping ---------------------------------------------------------------

def test_spelling_variants_group_together():
    records = [rec("R1", "County Records"), rec("R2", "LEGACY", address="100 OAK STREET", city="dallas")]
    assert len(group_records(records)) == 1


def test_rejected_records_are_not_grouped():
    assert group_records([rec("R1", "County Records", address="")]) == {}


def test_confirmed_links_join_groups_and_follow_chains():
    a, b, c = rec("R1", "Partner Feed"), rec("R2", "Partner Feed", address="101 Oak St"), \
        rec("R3", "Partner Feed", address="102 Oak St")
    groups = group_records([a, b, c], key_links={c.match_key: b.match_key, b.match_key: a.match_key})
    assert list(groups) == [a.match_key] and len(groups[a.match_key]) == 3


def test_link_loops_do_not_hang():
    a, b = rec("R1", "Partner Feed"), rec("R2", "Partner Feed", address="101 Oak St")
    group_records([a, b], key_links={a.match_key: b.match_key, b.match_key: a.match_key})


# --- merging: agreement, majority, ties ---------------------------------------

def test_agreeing_sources_merge_quietly():
    prop = merge([rec("R1", "County Records"), rec("R2", "Partner Feed")])
    assert prop.values["list_price"] == 189000 and prop.issues == []
    assert prop.sources == ["County Records", "Partner Feed"]


def test_majority_wins_and_overruled_source_is_named():
    prop = merge([rec("R1", "Agent Spreadsheet", list_price="218000"), rec("R2", "Legacy System", list_price="218000"),
                  rec("R3", "Partner Feed", list_price="218000"), rec("R4", "County Records", list_price="206000")])
    assert prop.values["list_price"] == 218000
    issue = next(i for i in prop.issues if i.rule == "merge.majority")
    assert "3 of 4" in issue.reason and "County Records said $206,000" in issue.reason
    assert not prop.needs_review


def test_tie_goes_to_review_with_both_options():
    prop = merge([rec("R1", "Legacy System", list_price="322000"), rec("R2", "County Records", list_price="341000")])
    assert prop.values["list_price"] is None and prop.needs_review
    issue = next(i for i in prop.issues if i.rule == "merge.conflict")
    assert {o["value"] for o in issue.detail["options"]} == {"$322,000", "$341,000"}
    assert "suggestion" not in issue.detail       # suggestions come from track records, at review time
    assert not is_ready(prop, RULES)


def test_invalid_value_is_ignored_and_filled_from_duplicate():
    prop = merge([rec("R1", "Manual Entry", list_price="1200"), rec("R2", "County Records")])
    assert prop.values["list_price"] == 189000
    assert ("list_price", "merge.filled") in rules_of(prop)
    assert not prop.needs_review


def test_blank_filled_from_duplicate():
    prop = merge([rec("R1", "Partner Feed", beds=""), rec("R2", "County Records")])
    assert prop.values["beds"] == 3 and ("beds", "merge.filled") in rules_of(prop)


def test_earliest_listing_date_is_used_without_a_conflict():
    prop = merge([rec("R1", "Partner Feed", listed_date="2026-06-01"),
                  rec("R2", "County Records", listed_date="2026-03-09")])
    assert prop.values["listed_date"] == date(2026, 3, 9)
    assert not prop.needs_review and ("listed_date", "merge.earliest") in rules_of(prop)


# --- merging: what stays open -------------------------------------------------

def test_truncated_zip_solved_by_a_duplicate():
    prop = merge([rec("R1", "Partner Feed", zip="7523"), rec("R2", "County Records")])
    assert prop.values["zip"] == "75236" and not prop.needs_review


def test_truncated_zip_on_a_single_record_stays_open():
    prop = merge([rec("R1", "Partner Feed", zip="7523")])
    issue = next(i for i in prop.issues if i.rule == "zip.truncated")
    assert issue.review and issue.detail["record_id"] == "R1"
    assert ("zip", "merge.missing") not in rules_of(prop)       # not double-counted


def test_missing_critical_field_needs_review_but_missing_beds_does_not():
    no_price = merge([rec("R1", "Partner Feed", list_price="")])
    assert ("list_price", "merge.missing") in rules_of(no_price) and no_price.needs_review
    no_beds = merge([rec("R1", "Partner Feed", beds="")])
    assert ("beds", "merge.missing") in rules_of(no_beds) and not no_beds.needs_review
    assert is_ready(no_beds, RULES)


# --- merging across imports and with decisions ---------------------------------

def test_approved_value_is_not_overwritten_by_a_new_import():
    prop = merge([rec("R9", "County Records", list_price="199000")], existing={"list_price": 189000})
    assert prop.values["list_price"] == 189000
    issue = next(i for i in prop.issues if i.rule == "merge.proposed_change")
    assert (issue.before, issue.after, issue.review) == ("$189,000", "$199,000", True)


def test_approved_value_survives_a_tie_in_a_new_import():
    prop = merge([rec("R8", "Legacy System", list_price="199000"), rec("R9", "County Records", list_price="209000")],
                 existing={"list_price": 189000})
    assert prop.values["list_price"] == 189000


def test_empty_approved_field_is_filled_without_review():
    prop = merge([rec("R9", "County Records")], existing={"list_price": None})
    assert prop.values["list_price"] == 189000 and not prop.needs_review


def test_reviewer_decision_wins_and_closes_the_item():
    records = [rec("R1", "Legacy System", list_price="322000"), rec("R2", "County Records", list_price="341000")]
    prop = merge(records, decisions={"list_price": 322000})
    assert prop.values["list_price"] == 322000 and not prop.needs_review
    assert prop.field_sources["list_price"] == ["reviewer"]


def test_merge_is_repeatable():
    records = [rec("R1", "Legacy System", list_price="322000"), rec("R2", "County Records", list_price="1200")]
    assert merge(records).values == merge(records).values


# --- near-duplicates ----------------------------------------------------------

@pytest.mark.parametrize("a, b, expected", [
    ("3954", "3945", True), ("3954", "3955", True), ("3954", "395", True), ("3954", "39540", True),
    ("3954", "3954", False), ("3954", "4953", False), ("100", "200", True), ("100", "210", False),
])
def test_one_edit_apart(a, b, expected):
    assert one_edit_apart(a, b) is expected


def test_split_address():
    parts = split_address("3954 Magnolia St Unit 4B")
    assert (parts.number, parts.name, parts.suffix, parts.unit) == ("3954", "magnolia", "St", "4B")


def prop(address, city="Atlanta", state="GA", **values):
    return Property(key=f"{address.lower()}|{city.lower()}|{state}",
                    values={"address": address, "city": city, "state": state, **values},
                    record_ids=[], sources=[], field_sources={})


@pytest.mark.parametrize("a, b", [
    ("3954 Magnolia St", "3945 Magnolia St"),
    ("3954 Magnolia St", "3954 Magnolai St"),
    ("3954 Magnolia St", "3954 Magnolia Ave"),
])
def test_near_misses_are_suggested(a, b):
    candidates = find_possible_duplicates([prop(a, beds=3), prop(b, beds=3)])
    assert len(candidates) == 1 and candidates[0].evidence["beds"]["match"]


@pytest.mark.parametrize("a, b", [
    ("3954 Magnolia St", "3954 Maple St"),               # different street
    ("3954 Magnolia St", "3712 Magnolia St"),            # different house
    ("3954 Magnolia St Unit 1", "3954 Magnolia St Unit 2"),
])
def test_different_houses_are_not_suggested(a, b):
    assert find_possible_duplicates([prop(a), prop(b)]) == []


def test_different_city_is_not_suggested():
    assert find_possible_duplicates([prop("3954 Magnolia St"), prop("3945 Magnolia St", city="Dallas", state="TX")]) == []


def test_pair_marked_different_is_not_asked_again():
    a, b = prop("3954 Magnolia St"), prop("3945 Magnolia St")
    assert find_possible_duplicates([a, b], known_distinct={frozenset((a.key, b.key))}) == []


def test_neighbours_with_different_buildings_are_not_suggested():
    a = prop("3954 Magnolia St", sqft=1800, year_built=1990)
    b = prop("3956 Magnolia St", sqft=2400, year_built=1990)
    assert find_possible_duplicates([a, b]) == []


def test_unknown_or_matching_buildings_are_still_suggested():
    a = prop("3954 Magnolia St", sqft=1800, beds=3)
    b = prop("3945 Magnolia St", sqft=1800)                 # beds unknown on one side: no contradiction
    assert len(find_possible_duplicates([a, b])) == 1
