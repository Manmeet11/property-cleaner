import pytest

from propclean.normalize import (match_key, normalize_address, normalize_city, normalize_property_type,
                                 normalize_source, normalize_state, smart_title)


# --- casing -----------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("KANSAS CITY", "Kansas City"),
    ("winston-salem", "Winston-Salem"),
    ("MCALLEN", "McAllen"),
    ("123 W 3RD ST", "123 W 3rd St"),
    ("o'neil  ave", "O'Neil Ave"),
])
def test_smart_title(raw, expected):
    assert smart_title(raw) == expected


# --- city -------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected, rule", [
    ("Atlanta", "Atlanta", None),
    ("ATLANTA", "Atlanta", "city.format"),
    ("Houston ", "Houston", "city.format"),
    ("Ft Worth", "Fort Worth", "city.alias"),
    ("Ft. Worth", "Fort Worth", "city.alias"),
    ("Kansas Cty", "Kansas City", "city.alias"),
    ("san antonio", "San Antonio", "city.format"),   # unknown cities are fine, just tidied
])
def test_city(rules, raw, expected, rule):
    result = normalize_city(raw, rules)
    assert result.value == expected
    assert [i.rule for i in result.issues] == ([rule] if rule else [])


def test_unknown_city_is_not_flagged(rules):
    assert all(i.action == "fixed" for i in normalize_city("SAN ANTONIO", rules).issues)


# --- source and other vocabularies -------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("county_records", "County Records"),
    ("LEGACY", "Legacy System"),
    ("agent spreadsheet", "Agent Spreadsheet"),
    ("Agent Listing", "Agent Spreadsheet"),
    ("manual entry", "Manual Entry"),
    ("Partner Feed", "Partner Feed"),
])
def test_known_sources(rules, raw, expected):
    result = normalize_source(raw, rules)
    assert result.value == expected
    assert all(i.action == "fixed" for i in result.issues)


def test_unknown_source_is_flagged_so_new_feeds_get_noticed(rules):
    result = normalize_source("zillow scrape", rules)
    assert result.value == "Zillow Scrape"
    assert [i.rule for i in result.issues] == ["source.unknown"]
    assert result.issues[0].action == "flagged"


def test_property_type_alias(rules):
    assert normalize_property_type("SFR", rules).value == "Single Family"


# --- state ------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [("TX", "TX"), ("tx", "TX"), (" Texas ", "TX"), ("Mo.", "MO")])
def test_state(raw, expected):
    assert normalize_state(raw).value == expected


def test_unknown_state_is_cleared_with_original_kept():
    result = normalize_state("Texxas")
    assert result.value is None
    assert result.issues[0].action == "cleared"
    assert result.issues[0].before == "Texxas"


# --- address ----------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("2765 Walnut Dr", "2765 Walnut Dr"),
    ("1238 ASH DR", "1238 Ash Dr"),
    ("3954 Magnolia Street", "3954 Magnolia St"),
    ("923 Birch Avenue", "923 Birch Ave"),
    ("  5244   Sycamore St. ", "5244 Sycamore St"),
    ("100 north main street", "100 N Main St"),
    ("100 North St", "100 North St"),          # 'North' is the street name here
    ("12 Lane Avenue", "12 Lane Ave"),          # only the last word is a street type
    ("500 Main Street North", "500 Main St N"),
    ("77 Elm St apt 4b", "77 Elm St Unit 4B"),
    ("77 Elm St, #4B", "77 Elm St Unit 4B"),
    ("77 ELM STREET SUITE 200", "77 Elm St Unit 200"),
])
def test_address_display_form(raw, expected):
    assert normalize_address(raw).value == expected


def test_address_change_is_logged_with_before_and_after():
    issue = normalize_address("1238 ASH DR").issues[0]
    assert (issue.rule, issue.before, issue.after) == ("address.format", "1238 ASH DR", "1238 Ash Dr")


# --- identity key -----------------------------------------------------------

def _key(rules, address, city, state):
    return match_key(normalize_address(address).value, normalize_city(city, rules).value,
                     normalize_state(state).value)


def test_spelling_variants_of_one_house_share_a_key(rules):
    variants = [("3954 MAGNOLIA ST", "ATLANTA", "GA"), ("3954 Magnolia Street", "atlanta ", "ga"),
                ("3954 Magnolia St.", "Atlanta", "Georgia")]
    assert len({_key(rules, *v) for v in variants}) == 1


def test_units_in_one_building_are_different_houses(rules):
    assert _key(rules, "77 Elm St Apt 1", "Dallas", "TX") != _key(rules, "77 Elm St Apt 2", "Dallas", "TX")


def test_same_address_in_different_cities_is_different(rules):
    assert _key(rules, "10 Main St", "Dallas", "TX") != _key(rules, "10 Main St", "Houston", "TX")


def test_near_miss_house_numbers_are_not_merged_by_the_key(rules):
    # 3954 vs 3945 is decided by a person, never by the key (see DECISIONS.md).
    assert _key(rules, "3954 Magnolia St", "Atlanta", "GA") != _key(rules, "3945 Magnolia St", "Atlanta", "GA")


def test_no_key_without_address_city_and_state(rules):
    assert match_key("10 Main St", None, "TX") is None
