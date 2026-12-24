"""Review actions against the database. Run on Postgres with TEST_DATABASE_URL."""
from datetime import date

import pytest

from propclean.store import ReviewConflict

TODAY = date(2026, 12, 23)
ME, YOU = "user:Manmeet", "user:Priya"
HEADER = "address,city,state,zip,list_price,source"


def csv(*rows):
    return ("\n".join([HEADER, *rows]) + "\n").encode()


def apply(store, rules, content, name="f.csv"):
    return store.apply_import(content, name, rules, today=TODAY, actor=ME, allow_repeat=True)


def one_item(store, **match):
    items = [i for i in store.review_items() if all(i[k] == v for k, v in match.items())]
    assert len(items) == 1, items
    return items[0]


def prop(store, address):
    return next(p for p in store.properties() if p["data"]["address"] == address)


def events(store, key, rule):
    return [e for e in store.history(key) if e["rule"] == rule]


# --- field decisions ------------------------------------------------------------

def test_choosing_a_tied_price_makes_the_property_ready(store, rules):
    apply(store, rules, csv("4347 Ash Ave,Dallas,TX,75236,322000,Legacy System",
                            "4347 Ash Ave,Dallas,TX,75236,341000,County Records"))
    item = one_item(store, rule="merge.conflict")
    store.resolve_field_item(item["id"], "edit", 322000, actor=ME, rules=rules, note="Matches the listing")
    p = prop(store, "4347 Ash Ave")
    assert p["data"]["list_price"] == 322000 and p["status"] == "ready"
    assert p["field_sources"]["list_price"] == ["reviewer"]
    resolved = store.review_item(item["id"])
    assert (resolved["status"], resolved["resolved_by"]) == ("edited", ME)
    [change] = events(store, p["key"], "review.decided")
    assert (change["actor"], change["before"], change["after"], change["reason"]) == \
        (ME, None, 322000, "Matches the listing")


def test_the_same_tie_in_a_later_import_keeps_the_decision(store, rules):
    rows = csv("4347 Ash Ave,Dallas,TX,75236,322000,Legacy System", "4347 Ash Ave,Dallas,TX,75236,341000,County Records")
    apply(store, rules, rows)
    store.resolve_field_item(one_item(store, rule="merge.conflict")["id"], "edit", 322000, actor=ME, rules=rules)
    apply(store, rules, rows)
    assert prop(store, "4347 Ash Ave")["data"]["list_price"] == 322000
    assert store.review_items() == []


def test_rejected_change_is_not_asked_again(store, rules):
    apply(store, rules, csv("100 Oak St,Dallas,TX,75236,189000,County Records"))
    apply(store, rules, csv("100 Oak St,Dallas,TX,75236,199000,Partner Feed"))
    store.resolve_field_item(one_item(store, rule="merge.proposed_change")["id"], "reject", 189000,
                             actor=ME, rules=rules)
    apply(store, rules, csv("100 Oak St,Dallas,TX,75236,199000,Partner Feed"))
    assert store.review_items() == []
    apply(store, rules, csv("100 Oak St,Dallas,TX,75236,205000,Partner Feed"))      # a new value is a new question
    assert one_item(store, rule="merge.proposed_change")["after"] == "$205,000"


def test_accepted_change_becomes_the_approved_value(store, rules):
    apply(store, rules, csv("100 Oak St,Dallas,TX,75236,189000,County Records"))
    apply(store, rules, csv("100 Oak St,Dallas,TX,75236,199000,Partner Feed"))
    store.resolve_field_item(one_item(store, rule="merge.proposed_change")["id"], "approve", 199000,
                             actor=ME, rules=rules)
    assert prop(store, "100 Oak St")["data"]["list_price"] == 199000
    apply(store, rules, csv("100 Oak St,Dallas,TX,75236,189000,County Records"))     # the old value is now the change
    assert one_item(store, rule="merge.proposed_change")["after"] == "$189,000"


def test_picking_a_zip_candidate(store, rules):
    apply(store, rules, csv("1 Elm St,Kansas City,MO,6414,150000,Partner Feed"))
    store.resolve_field_item(one_item(store, rule="zip.truncated")["id"], "edit", "64141", actor=ME, rules=rules)
    p = prop(store, "1 Elm St")
    assert p["data"]["zip"] == "64141" and p["status"] == "ready"


def test_a_decision_closes_other_items_on_the_same_field(store, rules):
    apply(store, rules, csv("1 Elm St,Kansas City,MO,6414,150000,Partner Feed"))
    apply(store, rules, csv("1 Elm St,Kansas City,MO,6413,150000,County Records"))
    items = [i for i in store.review_items() if i["field"] == "zip"]
    store.resolve_field_item(items[0]["id"], "edit", "64141", actor=ME, rules=rules)
    assert store.review_items() == []


def test_a_critical_field_cannot_be_left_empty(store, rules):
    apply(store, rules, csv("1 Elm St,Kansas City,MO,64141,,Partner Feed"))
    with pytest.raises(ValueError, match="exclude the property instead"):
        store.resolve_field_item(one_item(store, rule="merge.missing")["id"], "approve", None, actor=ME, rules=rules)


def test_dates_are_stored_and_read_back_as_dates(store, rules):
    apply(store, rules, ("address,city,state,zip,list_price,listed_date\n"
                         "1 Elm St,Dallas,TX,75236,150000,05-04-2026\n").encode())
    item = one_item(store, rule="date.ambiguous")
    store.resolve_field_item(item["id"], "edit", date(2026, 4, 5), actor=ME, rules=rules)
    assert prop(store, "1 Elm St")["data"]["listed_date"] == date(2026, 4, 5)


# --- two people, one item -----------------------------------------------------------

def test_the_second_person_is_told_and_nothing_changes(store, rules):
    apply(store, rules, csv("4347 Ash Ave,Dallas,TX,75236,322000,Legacy System",
                            "4347 Ash Ave,Dallas,TX,75236,341000,County Records"))
    item = one_item(store, rule="merge.conflict")
    store.resolve_field_item(item["id"], "edit", 322000, actor=ME, rules=rules)
    with pytest.raises(ReviewConflict, match="Already resolved .*by Manmeet"):
        store.resolve_field_item(item["id"], "approve", 341000, actor=YOU, rules=rules)
    assert prop(store, "4347 Ash Ave")["data"]["list_price"] == 322000


# --- excluding ------------------------------------------------------------------------

def test_excluding_keeps_a_property_out_of_clean_data(store, rules):
    apply(store, rules, csv("1 Elm St,Dallas,TX,75236,,Partner Feed", "480 Pine Ave,Dallas,TX,75236,150000,Partner Feed"))
    key = prop(store, "1 Elm St")["key"]
    store.exclude_property(key, actor=ME, reason="Demolished in 2025")
    assert prop(store, "1 Elm St")["status"] == "excluded"
    assert store.review_items() == []
    assert [r["address"] for r in store.export_rows(status="ready")] == ["480 Pine Ave"]
    assert events(store, key, "property.excluded")[0]["reason"] == "Demolished in 2025"


def test_excluded_stays_excluded_through_later_imports(store, rules):
    apply(store, rules, csv("1 Elm St,Dallas,TX,75236,,Partner Feed"))
    store.exclude_property(prop(store, "1 Elm St")["key"], actor=ME, reason="Not ours")
    apply(store, rules, csv("1 Elm St,Dallas,TX,7523,,County Records"))
    assert prop(store, "1 Elm St")["status"] == "excluded" and store.review_items() == []


def test_including_again_reopens_its_items(store, rules):
    apply(store, rules, csv("1 Elm St,Dallas,TX,75236,,Partner Feed"))
    key = prop(store, "1 Elm St")["key"]
    store.exclude_property(key, actor=ME, reason="Not sure")
    store.include_property(key, actor=ME, rules=rules)
    assert prop(store, "1 Elm St")["status"] == "needs_review"
    assert one_item(store, rule="merge.missing")["status"] == "open"


# --- possible duplicates ----------------------------------------------------------------

def near_duplicates(store, rules):
    apply(store, rules, csv("3954 Magnolia St,Atlanta,GA,30361,144000,County Records"))
    apply(store, rules, ("address,city,state,zip,list_price,beds,source\n"
                         "3945 Magnolia St,Atlanta,GA,30361,149000,3,Partner Feed\n").encode())
    return one_item(store, kind="possible_duplicate")


def test_different_houses_is_remembered(store, rules):
    item = near_duplicates(store, rules)
    store.resolve_duplicate(item["id"], same=False, actor=ME, rules=rules)
    assert store.review_items() == []
    assert {p["status"] for p in store.properties()} == {"ready"}
    apply(store, rules, csv("3945 Magnolia St,Atlanta,GA,30361,149000,Agent Spreadsheet"))
    assert store.review_items(kind="possible_duplicate") == []


def test_same_house_merges_records_and_keeps_the_chosen_address(store, rules):
    item = near_duplicates(store, rules)
    keep = prop(store, "3954 Magnolia St")["key"]
    store.resolve_duplicate(item["id"], same=True, keep=keep, actor=ME, rules=rules)
    [p] = store.properties()
    assert p["key"] == keep and p["data"]["address"] == "3954 Magnolia St"
    assert p["data"]["beds"] == 3                                          # filled from the merged house
    assert p["data"]["list_price"] == 144000                               # the kept house's value stands
    assert p["sources"] == ["County Records", "Partner Feed"] and len(p["record_ids"]) == 2
    assert len(store.records_for(keep)) == 2
    assert one_item(store, rule="merge.proposed_change")["after"] == "$149,000"   # the difference is asked
    assert events(store, keep, "property.merged")


def test_same_house_link_applies_to_later_imports(store, rules):
    item = near_duplicates(store, rules)
    keep = prop(store, "3954 Magnolia St")["key"]
    store.resolve_duplicate(item["id"], same=True, keep=keep, actor=ME, rules=rules)
    apply(store, rules, csv("3945 Magnolia St,Atlanta,GA,30361,144000,Legacy System"))
    assert [p["key"] for p in store.properties()] == [keep]
    assert len(store.records_for(keep)) == 3


def test_track_record_learns_from_reviewers(store, rules, data_dir):
    store.apply_import((data_dir / "messy-properties.csv").read_bytes(), "messy.csv", rules, today=TODAY, actor=ME)
    assert store.track_record("list_price")["County Records"] == (0, 2)
    tie = one_item(store, rule="merge.conflict")
    store.resolve_field_item(tie["id"], "approve", 322000, actor=ME, rules=rules)
    record = store.track_record("list_price")
    assert record["Legacy System"] == (3, 3) and record["County Records"] == (0, 3)


def test_excluded_properties_do_not_count(store, rules):
    apply(store, rules, csv("1 Elm St,Dallas,TX,75236,150000,Legacy System", "1 Elm St,Dallas,TX,75236,150000,Partner Feed",
                            "1 Elm St,Dallas,TX,75236,160000,County Records"))
    assert store.track_record("list_price")["County Records"] == (0, 1)
    store.exclude_property(prop(store, "1 Elm St")["key"], actor=ME, reason="Not ours")
    assert store.track_record("list_price") == {}
