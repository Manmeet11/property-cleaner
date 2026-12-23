import pytest

from propclean.rules import Rules, RulesError, load_rules
from propclean.schema import SchemaError, map_columns, read_csv


def test_reads_everything_as_text_so_leading_zeros_survive():
    _, rows = read_csv(b"address,city,state,zip\n1 Main St,Boston,MA,02108\n")
    assert rows[0]["zip"] == "02108"


def test_handles_excel_bom_semicolons_and_blank_rows():
    headers, rows = read_csv("\ufeffaddress;city;state\n1 Main St;Boston;MA\n;;\n".encode())
    assert headers == ["address", "city", "state"] and len(rows) == 1


def test_short_rows_are_padded():
    _, rows = read_csv(b"address,city,state,zip\n1 Main St,Boston,MA\n")
    assert rows[0]["zip"] == ""


@pytest.mark.parametrize("content, message", [
    (b"", "empty"),
    (b"address,city,address\n1,2,3\n", "Duplicate"),
])
def test_unreadable_files_are_refused(content, message):
    with pytest.raises(SchemaError, match=message):
        read_csv(content)


def test_header_spellings_map_to_standard_fields(rules):
    mapping = map_columns(["Street Address", "City", "ST", "ZIP Code", "Asking Price", "notes"], rules)
    assert mapping.mapping == {"Street Address": "address", "City": "city", "ST": "state",
                               "ZIP Code": "zip", "Asking Price": "list_price"}
    assert mapping.unknown == ["notes"] and mapping.ok


def test_missing_required_column_blocks_import(rules):
    mapping = map_columns(["address", "zip"], rules)
    assert not mapping.ok
    assert set(mapping.missing_required) == {"city", "state"}


def test_two_columns_meaning_the_same_field_block_import(rules):
    mapping = map_columns(["address", "city", "state", "zip", "postal code"], rules)
    assert not mapping.ok and mapping.conflicts == {"zip": ["zip", "postal code"]}


def test_rules_fingerprint_changes_when_rules_change(rules):
    edited = dict(rules.raw, dates={"group_inference_by_source": True})
    assert Rules.from_dict(edited).fingerprint != rules.fingerprint


def test_one_spelling_for_two_cities_is_refused(rules):
    bad = dict(rules.raw, cities={"Kansas City": ["kc"], "Key City": ["kc"]})
    with pytest.raises(RulesError, match="kc"):
        Rules.from_dict(bad)


def test_required_column_must_be_defined():
    with pytest.raises(RulesError):
        Rules.from_dict({"columns": {"required": ["address"], "aliases": {"city": []}}})


def test_default_rules_load():
    assert load_rules().version >= 1
