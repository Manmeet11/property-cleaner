"""Smoke tests: the app runs and shows the right report. Uses Streamlit's
headless test runner against a SQLite database."""
import csv
import io
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from propclean.report import to_csv
from propclean.store import Store

APP = str(Path(__file__).resolve().parent.parent / "app.py")


@pytest.fixture
def db_url(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'app.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    return url


@pytest.fixture
def imported(db_url, rules, data_dir):
    store = Store.from_url(db_url, create=True)
    store.apply_import((data_dir / "messy-properties.csv").read_bytes(), "messy-properties.csv", rules,
                       today=date(2026, 12, 23), actor="user:Manmeet")
    return store


def run():
    return AppTest.from_file(APP, default_timeout=30).run()


def test_app_without_a_database_explains_what_to_do(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    at = run()
    assert "No database is configured" in at.error[0].value


def test_empty_app_invites_an_import(db_url):
    at = run()
    assert not at.exception
    assert "No imports yet" in at.info[0].value
    assert next(b for b in at.button if b.label == "Import file").disabled


def test_report_after_an_import(imported):
    at = run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "187 rows arrived from 5 sources and became 120 properties" in text
    captions = " ".join(c.value for c in at.caption)
    assert "Imported by Manmeet" in captions and "read day first" in captions
    assert len(at.dataframe) == 2
    assert any(b.label == "Open the review queue (26 open now)" for b in at.button)
    assert at.metric[0].value == "80.7%" and not at.metric[0].delta        # first import: nothing to compare


def open_queue(name=None):
    at = run()
    if name:
        at.text_input(key="user_name").input(name).run()
    next(b for b in at.button if b.label.startswith("Open the review queue")).click().run()
    assert not at.exception and at.title[0].value == "Review queue"
    return at


def test_queue_starts_with_the_price_tie(imported):
    at = open_queue()
    assert at.markdown[0].value == "#### 4347 Ash Ave, Indianapolis: price"
    labels = [b.label for b in at.button]
    assert "Use $322,000 (Legacy System), suggested" in labels and "Use $341,000 (County Records)" in labels
def test_decisions_need_a_name(imported):
    at = open_queue()
    assert next(b for b in at.button if b.label.startswith("Use $341,000")).disabled
    assert "Enter your name" in at.warning[0].value


def test_choosing_a_value_resolves_the_item(imported):
    at = open_queue("Manmeet")
    next(b for b in at.button if b.label.startswith("Use $322,000")).click().run()
    assert not at.exception
    assert "is now $322,000" in at.success[0].value
    assert len(imported.review_items()) == 25
    p030 = next(p for p in imported.properties() if p["data"]["address"] == "4347 Ash Ave")
    assert p030["data"]["list_price"] == 322000 and p030["status"] == "ready"


def test_a_bad_typed_value_is_refused_with_the_reason(imported):
    at = open_queue("Manmeet")
    item_id = next(i["id"] for i in imported.review_items() if i["rule"] == "merge.conflict")
    at.text_input(key=f"edit-{item_id}").input("12").run()
    next(b for b in at.button if b.label == "Save this value").click().run()
    assert "below the minimum" in at.error[0].value
    assert len(imported.review_items()) == 26


def test_skip_moves_to_the_next_item(imported):
    at = open_queue()
    first = at.markdown[0].value
    next(b for b in at.button if b.label == "Skip for now").click().run()
    assert at.markdown[0].value != first


def test_export_csv(imported):
    rows = imported.export_rows(status="ready")
    parsed = list(csv.DictReader(io.StringIO(to_csv(rows))))
    assert len(parsed) == 94
    assert list(parsed[0])[:3] == ["property_key", "status", "sources"]
    assert all(r["status"] == "ready" and r["zip"] for r in parsed)


def test_second_import_shows_the_change_and_a_trend(imported, rules):
    clean_rows = ("address,city,state,zip,list_price,source\n"
                  "1 Elm St,Dallas,TX,75236,189000,Partner Feed\n"
                  "2 Elm St,Dallas,TX,75236,195000,Partner Feed\n").encode()
    imported.apply_import(clean_rows, "week2.csv", rules, today=date(2026, 12, 30), actor="user:Manmeet")
    at = run()
    assert not at.exception
    assert at.metric[0].value == "100%"
    assert at.metric[0].delta == "+19.3 points since last import"
    assert len(at.get("vega_lite_chart")) == 1


def test_property_page_shows_its_history(imported):
    at = open_queue()
    next(b for b in at.button if b.label == "Open this property's page and history").click().run()
    assert not at.exception and at.title[0].value == "Properties"
    assert at.markdown[0].value == "### 4347 Ash Ave, Indianapolis"
    history = at.dataframe[1].value
    assert {"property.created", "merge.conflict"} <= set(history["Rule"])
    assert len(at.dataframe[2].value) == 2                               # its two records, as received


def test_duplicate_review(db_url, rules):
    store = Store.from_url(db_url, create=True)
    for row in ("3954 Magnolia St,Atlanta,GA,30361,144000,County Records",
                "3945 Magnolia St,Atlanta,GA,30361,144000,Partner Feed"):
        store.apply_import(f"address,city,state,zip,list_price,source\n{row}\n".encode(), row[:4] + ".csv", rules,
                           today=date(2026, 12, 23), actor="user:Manmeet")
    at = open_queue("Manmeet")
    assert at.markdown[0].value == "#### Are these the same house?"
    labels = [b.label for b in at.button]
    assert {"Same house: keep 3954 Magnolia St", "Same house: keep 3945 Magnolia St", "Different houses"} <= set(labels)
    next(b for b in at.button if b.label == "Same house: keep 3954 Magnolia St").click().run()
    assert not at.exception and "Merged 3945 Magnolia St into 3954 Magnolia St" in at.success[0].value
    assert [p["data"]["address"] for p in store.properties()] == ["3954 Magnolia St"]
