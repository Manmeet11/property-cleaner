from datetime import date

import pytest

from propclean.normalize import infer_date_orders, normalize_date


def read(raw, others=(), source=None, by_source=False):
    """Normalize `raw` as part of an import that also contains `others`."""
    rows = [(d, source) for d in [raw, *others]]
    decisions = infer_date_orders(rows, group_by_source=by_source)
    return normalize_date(raw, decisions, source=source, group_by_source=by_source)


@pytest.mark.parametrize("raw, expected", [
    ("2026-03-09", date(2026, 3, 9)),
    ("2026/05/03", date(2026, 5, 3)),
    ("2026-03-09 00:00:00", date(2026, 3, 9)),
    ("17-11-2026", date(2026, 11, 17)),     # 17 can only be a day
    ("5/25/2026", date(2026, 5, 25)),       # 25 can only be a day
    ("05-05-2026", date(2026, 5, 5)),       # same either way
    ("Mar 5, 2026", date(2026, 3, 5)),
    ("5th March 2026", date(2026, 3, 5)),
])
def test_unambiguous_dates(raw, expected):
    assert read(raw).value == expected


def test_iso_is_unchanged_and_not_logged():
    assert read("2026-03-09").issues == []


def test_ambiguous_date_uses_unanimous_evidence_from_same_separator():
    result = read("02-04-2026", others=["17-11-2026", "25-12-2026"])
    assert result.value == date(2026, 4, 2)
    assert result.issues[0].rule == "date.order_inferred"
    assert "2 other dates" in result.issues[0].reason


def test_evidence_from_another_separator_does_not_count():
    # Slashes prove month-first; that says nothing about dashes.
    result = read("02-04-2026", others=["5/25/2026"])
    assert result.value is None
    assert result.issues[0].rule == "date.ambiguous"


def test_no_evidence_goes_to_review_with_both_readings():
    result = read("02-04-2026", others=["03-04-2026", "2026-01-01"])
    issue = result.issues[0]
    assert result.value is None and issue.review
    assert issue.detail["candidates"] == ["2026-02-04", "2026-04-02"]
    assert "no date in this import" in issue.reason


def test_conflicting_evidence_goes_to_review():
    result = read("02-04-2026", others=["17-11-2026", "11-17-2026"])
    assert result.issues[0].rule == "date.ambiguous"
    assert "disagree" in result.issues[0].reason


def test_evidence_can_be_kept_per_source():
    rows = [("02-04-2026", "Legacy System"), ("17-11-2026", "Legacy System"),
            ("02-04-2026", "Partner Feed"), ("11-17-2026", "Partner Feed")]
    decisions = infer_date_orders(rows, group_by_source=True)
    legacy = normalize_date("02-04-2026", decisions, source="Legacy System", group_by_source=True)
    partner = normalize_date("02-04-2026", decisions, source="Partner Feed", group_by_source=True)
    assert legacy.value == date(2026, 4, 2)
    assert partner.value == date(2026, 2, 4)


@pytest.mark.parametrize("raw", ["31-31-2026", "2026-02-30", "00-00-2026", "13/13/2026"])
def test_impossible_dates_are_cleared(raw):
    result = read(raw)
    assert result.value is None and result.issues[0].rule == "date.invalid"


@pytest.mark.parametrize("raw", ["3/5/26", "46100", "last tuesday"])
def test_unsupported_formats_are_flagged_not_guessed(raw):
    result = read(raw)
    assert result.value is None and result.issues[0].rule == "date.unrecognized"
