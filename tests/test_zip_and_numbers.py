import pytest

from propclean.normalize import normalize_zip, parse_number


# --- ZIP --------------------------------------------------------------------

def test_good_zip_unchanged():
    result = normalize_zip("76114", "TX")
    assert result.value == "76114" and result.issues == []


@pytest.mark.parametrize("raw", ["75236-9363", "752369363"])
def test_zip_plus4_trimmed(raw):
    result = normalize_zip(raw, "TX")
    assert result.value == "75236"
    assert result.issues[0].rule == "zip.plus4_trimmed"


def test_spreadsheet_float_zip():
    assert normalize_zip("76114.0", "TX").value == "76114"


def test_leading_zero_restored_where_state_zips_start_with_zero():
    result = normalize_zip("2108", "MA")
    assert result.value == "02108"
    assert result.issues[0].rule == "zip.leading_zero_restored"
    assert result.issues[0].action == "fixed"


def test_two_lost_zeros_restored_for_puerto_rico():
    assert normalize_zip("601", "PR").value == "00601"


@pytest.mark.parametrize("raw, state", [("6414", "MO"), ("3035", "GA"), ("7523", "TX"), ("1001", "NY")])
def test_lost_last_digit_goes_to_review_with_candidates(raw, state):
    result = normalize_zip(raw, state)
    issue = result.issues[0]
    assert result.value is None
    assert issue.rule == "zip.truncated" and issue.review
    assert issue.detail["candidates"] == [f"{raw}{d}" for d in range(10)]
    assert issue.before == raw


def test_short_zip_already_starting_with_zero_is_not_padded():
    # Spreadsheets strip every leading zero, so '0210' lost its last digit, not a zero.
    assert normalize_zip("0210", "MA").issues[0].rule == "zip.truncated"


def test_short_zip_without_state_cannot_be_resolved():
    result = normalize_zip("6414", None)
    assert result.value is None and result.issues[0].rule == "zip.short_no_state"


def test_zip_outside_state_range_is_flagged_not_changed():
    result = normalize_zip("76114", "GA")
    assert result.value == "76114"
    assert result.issues[0].rule == "zip.state_mismatch" and result.issues[0].review


def test_texas_885_prefix_is_valid():
    assert normalize_zip("88510", "TX").issues == []


@pytest.mark.parametrize("raw", ["", "  ", None, "N/A"])
def test_missing_zip_is_empty(raw):
    assert normalize_zip(raw, "TX").value is None


@pytest.mark.parametrize("raw", ["ABCDE", "123456", "12"])
def test_garbage_zip_cleared(raw):
    result = normalize_zip(raw, "TX")
    assert result.value is None and result.issues[0].action == "cleared"


# --- numbers ----------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("147000", 147000),
    ("156000.0", 156000),
    ("1.5", 1.5),
    ("$144,000.0", 144000),
    ("2,630 sqft", 2630),
    ("1,575 sq ft", 1575),
    ("$250k", 250000),
    ("1.2M", 1200000),
    (2035, 2035),
])
def test_parse_number(raw, expected):
    assert parse_number(raw, "list_price").value == expected


def test_plain_number_with_trailing_zero_is_not_logged_as_a_change():
    assert parse_number("156000.0", "list_price").issues == []


def test_formatted_number_is_logged():
    issue = parse_number("$144,000.0", "list_price").issues[0]
    assert (issue.rule, issue.before, issue.after) == ("number.format", "$144,000.0", 144000)


@pytest.mark.parametrize("raw", ["1,5", "12,34", "about 3", "2.5.1"])
def test_ambiguous_or_garbage_numbers_are_refused(raw):
    # '1,5' could be 1.5 written European-style; reading it as 15 would be a silent error.
    result = parse_number(raw, "baths")
    assert result.value is None and result.issues[0].rule == "number.unparseable"


def test_implausible_but_wellformed_number_passes_normalization():
    # Normalization reads $12 as 12; validation decides it's not a real price.
    assert parse_number("12", "list_price").value == 12
