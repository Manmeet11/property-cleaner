"""Storage tests. They run on SQLite by default and on Postgres when
TEST_DATABASE_URL is set (see conftest.py)."""
from datetime import date

import pytest
from sqlalchemy import func, select

from propclean import db
from propclean.store import ImportRefused, Store

TODAY = date(2026, 12, 23)
ME = "user:test"


def csv_bytes(*rows, header="address,city,state,zip,list_price,source"):
    return ("\n".join([header, *rows]) + "\n").encode()


def count(store, table, *where):
    with store.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(table).where(*where)).scalar()


@pytest.fixture
def messy(data_dir):
    return (data_dir / "messy-properties.csv").read_bytes()


@pytest.fixture
def reference(data_dir):
    return (data_dir / "properties.csv").read_bytes()


def apply(store, rules, content, name="file.csv", **kw):
    return store.apply_import(content, name, rules, today=TODAY, actor=ME, **kw)


# --- a full import ------------------------------------------------------------

def test_messy_import_is_stored(store, rules, messy):
    out = apply(store, rules, messy, "messy-properties.csv")
    assert (out.properties_created, out.properties_updated) == (120, 0)
    assert count(store, db.records) == 187
    assert count(store, db.properties) == 120
    assert count(store, db.properties, db.properties.c.status == "ready") == 94
    assert out.review_opened == 26 and len(store.review_items()) == 26
    assert store.imports()[0]["summary"]["properties"] == 120


def test_raw_rows_are_kept_exactly_as_received(store, rules, messy):
    apply(store, rules, messy)
    with store.engine.connect() as conn:
        row = conn.execute(select(db.records).where(db.records.c.id == "1:5")).mappings().one()
    assert row["raw"]["list_price"] == "$144,000.0" and row["raw"]["zip"] == ""
    assert row["data"]["list_price"] == 144000


def test_values_come_back_with_their_types(store, rules, messy):
    apply(store, rules, messy)
    prop = store.properties()[0]
    assert isinstance(prop["data"]["listed_date"], date)


def test_every_property_can_explain_its_history(store, rules, messy):
    apply(store, rules, messy)
    key = next(p["key"] for p in store.properties() if p["data"]["address"] == "9678 Magnolia Ct")
    events = store.history(key)
    rules_seen = {e["rule"] for e in events}
    assert "property.created" in rules_seen
    assert "number.format" in rules_seen               # '$144,000.0' on one of its records
    assert "bounds.too_low" in rules_seen              # the $1,200 price on another
    assert all(e["actor"].startswith("rules:") for e in events)


def test_export(store, rules, messy):
    apply(store, rules, messy)
    rows = store.export_rows()
    assert len(rows) == 120 and {"status", "sources", "property_key", "zip"} <= set(rows[0])
    assert len(store.export_rows(status="ready")) == 94


# --- refusing bad imports -----------------------------------------------------

@pytest.mark.parametrize("content, message", [
    (b"", "empty"),
    (b"street,zip\n1 Main St,75236\n", "Missing required column"),
    (b"address,city,state\n", "no data"),
])
def test_bad_files_are_refused_and_nothing_is_saved(store, rules, content, message):
    with pytest.raises(ImportRefused, match=message):
        apply(store, rules, content)
    assert count(store, db.imports) == 0 and count(store, db.records) == 0


def test_the_same_file_twice_is_refused(store, rules, messy):
    apply(store, rules, messy)
    with pytest.raises(ImportRefused, match="already imported"):
        apply(store, rules, messy)
    assert count(store, db.imports) == 1


def test_a_failure_mid_import_leaves_nothing_behind(store, rules, messy, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("simulated failure while writing review items")
    monkeypatch.setattr(Store, "_update_review_items", boom)
    with pytest.raises(RuntimeError):
        apply(store, rules, messy)
    for table in (db.imports, db.records, db.properties, db.audit_events, db.review_items):
        assert count(store, table) == 0, table.name


# --- imports building on earlier ones ------------------------------------------

def test_reimporting_the_same_data_changes_nothing(store, rules, messy):
    """Proves stored values round-trip exactly (dates included): a second
    identical import finds no changes and opens no new review items."""
    apply(store, rules, messy)
    out = apply(store, rules, messy, allow_repeat=True)
    assert out.properties_created == 0 and out.review_opened == 0
    changes = count(store, db.audit_events, db.audit_events.c.import_id == out.import_id,
                    db.audit_events.c.action == "changed")
    assert changes == 0
    assert len(store.review_items()) == 26


def test_reference_first_settles_the_price_tie(store, rules, reference, messy):
    apply(store, rules, reference, kind="reference")
    apply(store, rules, messy)
    p030 = next(p for p in store.properties() if p["data"]["address"] == "4347 Ash Ave")
    assert p030["data"]["list_price"] == 322000
    assert not [i for i in store.review_items() if i["property_key"] == p030["key"]]


def test_a_later_import_settles_an_open_item(store, rules):
    apply(store, rules, csv_bytes("100 Oak St,Dallas,TX,7523,189000,Partner Feed"))
    [item] = store.review_items()
    assert item["rule"] == "zip.truncated"
    assert store.properties()[0]["status"] == "needs_review"

    apply(store, rules, csv_bytes("100 OAK STREET,dallas,tx,75236,189000,County Records"))
    assert store.review_items() == []
    assert store.review_items(status="resolved_by_import")[0]["id"] == item["id"]
    prop = store.properties()[0]
    assert prop["data"]["zip"] == "75236" and prop["status"] == "ready"
    assert prop["sources"] == ["County Records", "Partner Feed"] and len(prop["record_ids"]) == 2


def test_a_later_import_cannot_overwrite_an_approved_price(store, rules):
    apply(store, rules, csv_bytes("100 Oak St,Dallas,TX,75236,189000,County Records"))
    apply(store, rules, csv_bytes("100 Oak St,Dallas,TX,75236,199000,Partner Feed"))
    prop = store.properties()[0]
    assert prop["data"]["list_price"] == 189000 and prop["status"] == "needs_review"
    [item] = store.review_items()
    assert (item["rule"], item["before"], item["after"]) == ("merge.proposed_change", "$189,000", "$199,000")


def test_near_duplicate_across_imports(store, rules):
    apply(store, rules, csv_bytes("3954 Magnolia St,Atlanta,GA,30361,144000,County Records"))
    apply(store, rules, csv_bytes("3945 Magnolia St,Atlanta,GA,30361,144000,Partner Feed"))
    [item] = store.review_items(kind="possible_duplicate")
    assert {item["property_key"], item["other_key"]} == {p["key"] for p in store.properties()}
    assert all(p["status"] == "needs_review" for p in store.properties())


def test_rules_version_is_recorded(store, rules, messy):
    apply(store, rules, messy)
    assert store.imports()[0]["rules_fingerprint"] == rules.fingerprint
    assert count(store, db.rule_versions) == 1


def test_reset_empties_everything_and_the_store_keeps_working(store, rules, messy):
    apply(store, rules, messy)
    db.reset(store.engine)
    assert count(store, db.imports) == 0 and count(store, db.properties) == 0
    apply(store, rules, messy)                       # the same file imports again after a reset
    assert count(store, db.properties) == 120
