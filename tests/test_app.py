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
    assert any("matched Legacy System 2 of 2, County Records 0 of 2" in c.value for c in at.caption)


def test_decisions_need_a_name(imported):
    at = open_queue()
    assert next(b for b in at.button if b.label.startswith("Use $322,000")).disabled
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
    rows = "".join(f"{n} Elm St,Dallas,TX,75236,{180000 + n * 1000},Partner Feed\n" for n in range(1, 6))
    imported.apply_import(("address,city,state,zip,list_price,source\n" + rows).encode(), "week2.csv", rules,
                          today=date(2026, 12, 30), actor="user:Manmeet")
    at = run()
    assert not at.exception
    assert at.metric[0].value == "100%"
    assert at.metric[0].delta == "+19.3 points since last import"
    assert len(at.get("vega_lite_chart")) == 1
    assert any("One point per import with at least 5 rows" in c.value for c in at.caption)


def test_a_tiny_import_is_not_compared(imported, rules):
    tiny = "address,city,state,zip,list_price,source\n1 Elm St,Dallas,TX,75236,180000,Partner Feed\n"
    imported.apply_import(tiny.encode(), "tiny.csv", rules, today=date(2026, 12, 30), actor="user:Manmeet")
    at = run()
    assert not at.exception and not at.metric[0].delta
    assert any("Too few rows to compare (1 row; needs 5)." == c.value for c in at.caption)
    assert len(at.get("vega_lite_chart")) == 0                       # one comparable import: nothing to chart
    sources = at.dataframe[1].value
    assert list(sources["Compared with last time"]) == ["Too few rows to compare (1 row; needs 5)"]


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


@pytest.fixture
def unseen(imported, rules, data_dir):
    imported.apply_import((data_dir / "test-unseen.csv").read_bytes(), "test-unseen.csv", rules,
                          today=date(2026, 12, 23), actor="user:Manmeet")
    return imported


def open_rules_from_boston(name="Manmeet"):
    at = open_queue(name)
    at.selectbox[0].set_value("Numbers that don't add up").run()
    assert at.markdown[0].value.startswith("#### 14 Beacon St, Boston")
    assert any("Price per sqft is $676" in m.value for m in at.markdown)
    next(b for b in at.button if b.label == "Open the Rules page").click().run()
    assert not at.exception and at.title[0].value == "Rules"
    return at


def test_rules_page_from_a_review_item(unseen):
    at = open_rules_from_boston()
    assert any("defaults from rules.yaml" in c.value for c in at.caption)
    assert any("No changes yet" in c.value for c in at.caption)


def test_changing_a_setting_preview_and_save(unseen, rules):
    at = open_rules_from_boston()
    at.number_input(key=f"setting-merge.suggestion_min_disagreements-{rules.fingerprint}").set_value(3).run()
    assert any("Disagreements a source needs before its value is suggested: 2 → 3" in m.value for m in at.markdown)
    next(b for b in at.button if b.label.startswith("Preview on the last import")).click().run()
    assert not at.exception and any(len(d.value) == 4 for d in at.dataframe)
    save = next(b for b in at.button if b.label == "Put these rules in force")
    assert save.disabled                                                      # no reason given yet
    at.text_input(key=f"rules-note-{rules.fingerprint}").input("Need more history before suggesting").run()
    next(b for b in at.button if b.label == "Put these rules in force").click().run()
    assert not at.exception and "The new rules are in force" in at.success[0].value
    active = unseen.active_rules(rules)
    assert active.raw["merge"]["suggestion_min_disagreements"] == 3
    assert unseen.rule_history()[0]["activated_by"] == "user:Manmeet"


def test_a_bad_spelling_list_explains_the_problem(unseen, rules):
    at = open_rules_from_boston()
    area = at.text_area(key=f"vocab-cities-{rules.fingerprint}")
    area.input(area.value + "\nKeller: kc").run()
    assert "'kc' is listed for both" in at.error[0].value


def test_rules_page_shows_year_built_as_a_year(unseen, rules):
    at = open_rules_from_boston()
    latest = at.number_input(key=f"year-max-{rules.fingerprint}")
    assert latest.value == date.today().year + 1
    latest.set_value(date.today().year + 4).run()
    assert any(f"Year built, latest year: {date.today().year + 1} → {date.today().year + 4}" in m.value
               for m in at.markdown)


def test_rules_page_works_with_rules_saved_by_an_earlier_version(unseen, rules):
    import copy
    from propclean.rules import Rules
    older = copy.deepcopy(rules.raw)
    del older["report"]
    unseen.save_rules(Rules.from_dict(older), actor="user:Manmeet", note="saved earlier", previous=rules)
    at = open_rules_from_boston()
    assert not at.exception
    assert at.number_input(key=f"setting-report.min_rows_to_compare-{Rules.from_dict(older).fingerprint}").value == 5


# --- phones -------------------------------------------------------------------------

def test_tables_keep_their_first_column_in_view(imported):
    import json
    at = run()
    pinned = [json.loads(d.proto.columns) for d in at.dataframe]
    assert pinned[0]["Problem"]["pinned"] and pinned[1]["Source"]["pinned"]


def test_name_can_be_entered_on_the_queue_page_itself(imported):
    at = open_queue()                                     # no name in the sidebar
    first = next(b for b in at.button if b.label.startswith("Use $322,000"))
    assert first.disabled
    at.text_input(key="name-review").input("Manmeet").run()
    assert not at.exception
    assert not next(b for b in at.button if b.label.startswith("Use $322,000")).disabled
    assert at.text_input(key="user_name").value == "Manmeet"           # the sidebar box shows it too


def test_duplicate_view_marks_missing_values_with_a_dash(db_url, rules):
    store = Store.from_url(db_url, create=True)
    for row in ("3954 Magnolia St,Atlanta,GA,30361,144000,,County Records",
                "3945 Magnolia St,Atlanta,GA,30361,144000,1800,Partner Feed"):
        store.apply_import(f"address,city,state,zip,list_price,sqft,source\n{row}\n".encode(), row[:4] + ".csv",
                           rules, today=date(2026, 12, 23), actor="user:Manmeet")
    at = open_queue()
    comparison = at.dataframe[0].value
    sqft = comparison[comparison["Field"] == "Square footage"].iloc[0]
    assert (sqft["First"], sqft["Second"], sqft["Same?"]) in {("empty", "1,800", "–"), ("1,800", "empty", "–")}
