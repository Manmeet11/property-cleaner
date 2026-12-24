"""data/test-unseen.csv: things the sample data doesn't have, imported on top of
the messy file (the state of a database that has been in use). Each test is one
row of the expected-outcomes table in README.md ("Trying it on unseen data"). Runs on Postgres too."""
from datetime import date

import pytest

from propclean.store import ImportRefused

TODAY = date(2026, 12, 23)


@pytest.fixture
def loaded(store, rules, data_dir):
    store.apply_import((data_dir / "messy-properties.csv").read_bytes(), "messy-properties.csv", rules,
                       today=TODAY, actor="user:test")
    before = {i["id"] for i in store.review_items()}
    outcome = store.apply_import((data_dir / "test-unseen.csv").read_bytes(), "test-unseen.csv", rules,
                                 today=TODAY, actor="user:test")
    new_items = [i for i in store.review_items() if i["id"] not in before]
    return store, outcome, new_items


def house(store, address):
    return next(p for p in store.properties() if p["data"]["address"] == address)


def items_for(items, address_start):
    return sorted((i["field"], i["rule"]) for i in items if i["property_key"].startswith(address_start.lower()))


def test_summary(loaded):
    store, outcome, items = loaded
    s = outcome.summary
    assert (s["records_in"], s["properties"], s["records_rejected"], s["properties_ready"]) == (10, 8, 1, 1)
    assert len(items) == 8 == s["review_items"]
    assert s["arrival_quality"] == 20.0
    assert store.imports()[0]["columns"]["ignored"] == ["Notes"]


def test_rows_1_2_boston_leading_zero_and_duplicate_and_price_band(loaded):
    store, _, items = loaded
    p = house(store, "14 Beacon St")
    assert p["data"]["zip"] == "02108" and p["data"]["city"] == "Boston" and p["data"]["property_type"] == "Condo"
    assert p["sources"] == ["County Records", "Partner Feed"]
    assert p["data"]["listed_date"] == date(2026, 11, 2)                         # the earlier of the two
    assert items_for(items, "14 beacon") == [("list_price", "ratio.unresolved"), ("sqft", "ratio.unresolved")]


def test_row_3_newark_leading_zero_and_ambiguous_date(loaded):
    store, _, items = loaded
    p = house(store, "220 Broad St")
    assert p["data"]["zip"] == "07102" and p["data"]["status"] == "Active" and p["data"]["listed_date"] is None
    [(field, rule)] = items_for(items, "220 broad")
    assert (field, rule) == ("listed_date", "date.ambiguous")
    item = next(i for i in items if i["rule"] == "date.ambiguous" and "220 broad" in i["property_key"])
    assert item["detail"]["candidates"] == ["2026-03-04", "2026-04-03"]


def test_row_4_hoboken_zip_kept_and_ambiguous_date(loaded):
    store, _, items = loaded
    p = house(store, "1 Hudson Pl")
    assert p["data"]["zip"] == "07030" and p["data"]["property_type"] == "Townhouse"
    assert items_for(items, "1 hudson") == [("listed_date", "date.ambiguous")]


def test_row_5_phoenix_impossible_price(loaded):
    store, _, items = loaded
    p = house(store, "4410 E Camelback Rd")
    assert p["data"]["city"] == "Phoenix" and p["data"]["list_price"] is None
    assert items_for(items, "4410 e camelback") == [("list_price", "merge.missing")]


def test_row_6_phoenix_price_out_of_line(loaded):
    store, _, items = loaded
    p = house(store, "77 W Roosevelt St")
    assert p["data"]["list_price"] is None and p["data"]["status"] == "Pending"
    assert items_for(items, "77 w roosevelt") == [("list_price", "ratio.culprit")]


def test_row_7_denver_new_source_is_ready(loaded):
    store, _, items = loaded
    p = house(store, "1800 Larimer St Unit 12B")
    assert p["status"] == "ready" and p["sources"] == ["Zillow Export"]
    assert items_for(items, "1800 larimer") == []


def test_row_8_approved_price_is_not_overwritten(loaded):
    store, _, items = loaded
    p = house(store, "2765 Walnut Dr")
    assert p["data"]["list_price"] == 147000 and p["status"] == "needs_review"
    assert p["data"]["listed_date"] == date(2026, 5, 3)                        # earliest date kept, no question
    assert items_for(items, "2765 walnut") == [("list_price", "merge.proposed_change")]


def test_row_9_near_duplicate(loaded):
    store, _, items = loaded
    [item] = [i for i in items if i["kind"] == "possible_duplicate"]
    keys = {item["property_key"], item["other_key"]}
    assert {house(store, "2658 Juniper Ct")["key"], house(store, "2685 Juniper Ct")["key"]} == keys
    assert house(store, "2658 Juniper Ct")["data"]["city"] == "Fort Worth"
    assert house(store, "2685 Juniper Ct")["status"] == "needs_review"


def test_row_10_no_address_is_rejected(loaded):
    store, outcome, _ = loaded
    assert outcome.summary["records_rejected"] == 1
    assert not [p for p in store.properties() if p["data"].get("zip") == "80205"]


def test_same_file_twice_is_refused(loaded, rules, data_dir):
    store, _, _ = loaded
    with pytest.raises(ImportRefused, match="already imported"):
        store.apply_import((data_dir / "test-unseen.csv").read_bytes(), "again.csv", rules, today=TODAY, actor="user:t")


def test_file_without_an_address_column_is_refused(store, rules, data_dir):
    with pytest.raises(ImportRefused, match="Missing required column 'address'"):
        store.apply_import((data_dir / "test-missing-address.csv").read_bytes(), "x.csv", rules,
                           today=TODAY, actor="user:t")
    assert store.imports() == []
