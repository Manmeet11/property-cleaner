from datetime import date

import pytest

from propclean.rules import RulesError, load_rules
from propclean.rules_edit import (apply_edits, describe_changes, editable_limits, editable_ratios, editable_settings,
                                  editable_vocab, editable_year, preview, text_to_vocab, vocab_to_text)
from propclean.schema import map_columns, read_csv, to_canonical_rows

TODAY = date(2026, 12, 23)


def flat(groups):
    return [row for rows in groups.values() for row in rows]


def ratios_with(rules, name, **change):
    rows = flat(editable_ratios(rules.raw))
    for r in rows:
        if r["key"] == name:
            r.update(change)
    return rows


def test_editing_nothing_gives_the_same_rules(rules):
    same = apply_edits(rules.raw, limits=flat(editable_limits(rules.raw)), ratios=flat(editable_ratios(rules.raw)),
                       vocab=editable_vocab(rules.raw), settings=editable_settings(rules.raw),
                       year=editable_year(rules.raw, TODAY), today=TODAY)
    assert same.fingerprint == rules.fingerprint
    assert describe_changes(rules.raw, same.raw) == []


def test_raising_the_price_per_sqft_limit(rules):
    new = apply_edits(rules.raw, ratios=ratios_with(rules, "price_per_sqft", **{"Highest allowed": 1000}))
    assert new.raw["validation"]["ratios"]["price_per_sqft"]["max"] == 1000
    assert describe_changes(rules.raw, new.raw) == ["Price per sqft, highest allowed: $600 → $1,000"]
    assert rules.raw["validation"]["ratios"]["price_per_sqft"]["max"] == 600          # original untouched


def test_changing_a_price_limit_is_described_in_dollars(rules):
    limits = flat(editable_limits(rules.raw))
    next(r for r in limits if r["key"] == "list_price")["Lowest allowed"] = 5000
    new = apply_edits(rules.raw, limits=limits)
    assert describe_changes(rules.raw, new.raw) == ["Price, lowest allowed: $10,000 → $5,000"]


def test_limits_are_grouped_by_unit(rules):
    groups = editable_limits(rules.raw)
    assert [r["key"] for r in groups["money"]] == ["list_price", "arv_estimate", "repair_estimate", "rent_estimate_monthly"]
    assert [r["key"] for r in groups["size"]] == ["sqft", "lot_sqft"]
    assert [r["key"] for r in groups["count"]] == ["beds", "baths", "days_listed"]
    assert "year_built" not in [r["key"] for r in flat(groups)]


def test_year_built_is_shown_and_edited_as_real_years(rules):
    assert editable_year(rules.raw, TODAY) == {"earliest": 1700, "latest": 2027}
    new = apply_edits(rules.raw, year={"earliest": 1800, "latest": 2030}, today=TODAY)
    assert new.raw["validation"]["absolute"]["year_built"] == {"min": 1800, "max_years_ahead": 4}
    assert describe_changes(rules.raw, new.raw, TODAY) == ["Year built, earliest year: 1700 → 1800",
                                                           "Year built, latest year: 2027 → 2030"]


@pytest.mark.parametrize("year, message", [
    ({"earliest": 1700, "latest": 2020}, "must be 2026 or later"),
    ({"earliest": 2028, "latest": 2027}, "earliest year is after the latest"),
])
def test_bad_years_are_refused(rules, year, message):
    with pytest.raises(RulesError, match=message):
        apply_edits(rules.raw, year=year, today=TODAY)


def test_share_checks_are_edited_as_percentages(rules):
    shares = {r["key"]: r for r in editable_ratios(rules.raw)["share"]}
    assert (shares["price_to_arv"]["Lowest allowed"], shares["price_to_arv"]["Highest allowed"]) == (40, 120)
    assert (shares["rent_to_arv"]["Lowest allowed"], shares["rent_to_arv"]["Highest allowed"]) == (0.3, 2)
    new = apply_edits(rules.raw, ratios=ratios_with(rules, "price_to_arv", **{"Lowest allowed": 50}))
    assert new.raw["validation"]["ratios"]["price_to_arv"]["min"] == 0.5
    assert describe_changes(rules.raw, new.raw) == ["Price ÷ ARV, lowest allowed: 40% → 50%"]


@pytest.mark.parametrize("change, message", [
    ({"Lowest allowed": 700}, "must be below the highest"),
    ({"Lowest allowed": "lots"}, "isn't a number"),
    ({"Lowest allowed": None}, "enter a number"),
])
def test_bad_ratio_edits_are_refused(rules, change, message):
    with pytest.raises(RulesError, match=message):
        apply_edits(rules.raw, ratios=ratios_with(rules, "price_per_sqft", **change))


def test_vocab_text_round_trip(rules):
    text = vocab_to_text(rules.raw["cities"])
    assert "Fort Worth: ft worth" in text and "\nAtlanta\n" in f"\n{text}\n"
    assert text_to_vocab(text, "Cities") == {k: v or [] for k, v in rules.raw["cities"].items()}


def test_adding_a_city_spelling(rules):
    vocab = editable_vocab(rules.raw)
    vocab["cities"] += "\nPhoenix: phx, pheonix"
    new = apply_edits(rules.raw, vocab=vocab)
    assert new.city_aliases["pheonix"] == "Phoenix"
    assert describe_changes(rules.raw, new.raw) == ["City spellings: added Phoenix (phx, pheonix)"]


def test_one_spelling_for_two_cities_is_refused(rules):
    vocab = editable_vocab(rules.raw)
    vocab["cities"] += "\nKeller: kc"
    with pytest.raises(RulesError, match="'kc' is listed for both"):
        apply_edits(rules.raw, vocab=vocab)


def test_a_new_column_header_spelling(rules):
    vocab = editable_vocab(rules.raw)
    vocab["columns.aliases"] = vocab["columns.aliases"].replace("zip: ", "zip: zip5, ")
    new = apply_edits(rules.raw, vocab=vocab)
    assert map_columns(["address", "city", "state", "ZIP5"], new).mapping["ZIP5"] == "zip"


def test_required_columns_cannot_lose_their_definition(rules):
    vocab = editable_vocab(rules.raw)
    vocab["columns.aliases"] = "\n".join(l for l in vocab["columns.aliases"].splitlines()
                                         if not l.startswith("address"))
    with pytest.raises(RulesError, match="Required columns"):
        apply_edits(rules.raw, vocab=vocab)


def test_settings(rules):
    settings = editable_settings(rules.raw)
    settings["merge.suggestion_min_disagreements"] = 3
    settings["dates.group_inference_by_source"] = True
    new = apply_edits(rules.raw, settings=settings)
    assert describe_changes(rules.raw, new.raw) == [
        "Disagreements a source needs before its value is suggested: 2 → 3",
        "Work out day/month order separately for each source: off → on"]
    settings["validation.history.max_robust_z"] = -1
    with pytest.raises(RulesError, match="can't be negative"):
        apply_edits(rules.raw, settings=settings)


def test_preview_shows_what_a_change_would_do(rules, data_dir):
    headers, rows = read_csv(data_dir / "test-unseen.csv")
    canonical = to_canonical_rows(rows, map_columns(headers, rules))
    raised = apply_edits(rules.raw, ratios=ratios_with(rules, "price_per_sqft", **{"Highest allowed": 1000}))
    result = preview(canonical, rules, raised, today=TODAY)
    table = {r["Measure"]: (r["Current rules"], r["With your changes"]) for r in result["table"]}
    assert table["Review items"] == (6, 4)      # as a fresh import; the two Boston flags go away
    assert result["closed"] == [("14 Beacon St", "list_price", "ratio.unresolved"),
                                ("14 Beacon St", "sqft", "ratio.unresolved")]
    assert result["opened"] == []


# --- storing rules ------------------------------------------------------------

def test_defaults_until_someone_saves(store, rules):
    assert store.active_rules(rules).fingerprint == rules.fingerprint
    assert store.rule_history() == []


def test_saved_rules_are_in_force_and_kept(store, rules):
    raised = apply_edits(rules.raw, ratios=ratios_with(rules, "price_per_sqft", **{"Highest allowed": 1000}))
    store.save_rules(raised, actor="user:Manmeet", note="Boston condos run above $600/sqft", previous=rules)
    assert store.active_rules(rules).fingerprint == raised.fingerprint
    [latest] = store.rule_history()
    assert (latest["activated_by"], latest["note"]) == ("user:Manmeet", "Boston condos run above $600/sqft")


def test_restoring_an_earlier_version(store, rules):
    raised = apply_edits(rules.raw, ratios=ratios_with(rules, "price_per_sqft", **{"Highest allowed": 1000}))
    store.save_rules(raised, actor="user:a", note="raise", previous=rules)
    store.save_rules(rules, actor="user:b", note="back to the defaults", previous=raised)
    assert store.active_rules(rules).fingerprint == rules.fingerprint
    assert [h["note"] for h in store.rule_history()] == ["back to the defaults", "raise"]


def test_a_reason_is_required(store, rules):
    with pytest.raises(ValueError, match="Say why"):
        store.save_rules(rules, actor="user:a", note="  ", previous=rules)


def test_imports_use_the_rules_in_force(store, rules, data_dir):
    raised = apply_edits(rules.raw, ratios=ratios_with(rules, "price_per_sqft", **{"Highest allowed": 1000}))
    store.save_rules(raised, actor="user:a", note="raise", previous=rules)
    active = store.active_rules(rules)
    store.apply_import((data_dir / "test-unseen.csv").read_bytes(), "u.csv", active, today=TODAY, actor="user:a")
    assert store.imports()[0]["rules_fingerprint"] == raised.fingerprint
    assert not [i for i in store.review_items() if i["property_key"].startswith("14 beacon")]


def test_preview_rows_come_from_a_stored_import(store, rules, data_dir):
    store.apply_import((data_dir / "test-unseen.csv").read_bytes(), "u.csv", rules, today=TODAY, actor="user:a")
    rows = store.import_rows(store.imports()[0]["id"])
    assert len(rows) == 10 and rows[0]["address"] == "14 Beacon St" and rows[0]["zip"] == "2108"


def test_rules_saved_before_a_setting_existed_still_edit(rules):
    import copy
    older = copy.deepcopy(rules.raw)
    del older["report"]                         # saved before "too few rows" existed
    settings = editable_settings(older, rules.raw)
    assert settings["report.min_rows_to_compare"] == 5
    new = apply_edits(older, settings=settings)
    assert new.raw["report"]["min_rows_to_compare"] == 5
