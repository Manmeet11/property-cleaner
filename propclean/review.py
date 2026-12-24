"""What a reviewer can do with each kind of review item, and what each choice
sets the field to. Pure functions; the store applies them and the app shows
them, so labels and effects can't drift apart.

Two rules hold for every item:
  * No choice leaves a critical field (price, ZIP, ...) empty: a property
    without one can never be ready. Excluding the property is the way out.
  * Typed edits go through the same normalization and bounds checks as
    imported data, so a person can't enter a value the rules would reject.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .normalize import (normalize_date, normalize_property_type, normalize_status, normalize_zip, parse_number,
                        NUMERIC_FIELDS)
from .pipeline import _problem_type
from .rules import Rules
from .validate import LABELS, check_bounds, fmt, lowered

# Shown first: these change which house is which, or the price.
PRIORITY = {"duplicate.possible": 0, "merge.conflict": 1, "merge.proposed_change": 1, "history.outlier": 2,
            "ratio.culprit": 2, "ratio.unresolved": 2, "merge.missing": 3, "zip.truncated": 4}


def priority(item: dict) -> tuple:
    return (PRIORITY.get(item["rule"], 5), item["id"])


def label(field_name: str | None) -> str:
    if not field_name:
        return "Property"
    return LABELS.get(field_name, field_name.replace("_", " ").capitalize())


def show(field_name: str | None, value: Any) -> str:
    if value is None:
        return "empty"
    if isinstance(value, date):
        return f"{value:%b} {value.day}, {value.year}"
    return fmt(field_name or "", value)


@dataclass(frozen=True)
class Choice:
    decision: str     # approve | reject | edit (picking a listed value counts as an edit)
    label: str
    value: Any


def critical_fields(rules: Rules) -> set[str]:
    return set((rules.raw.get("merge") or {}).get("critical_fields") or [])


TrackRecord = dict[str, tuple[int, int]]     # source -> (matched the final value, disagreements)


@dataclass(frozen=True)
class Suggestion:
    value: Any               # None: no suggestion
    explanation: str


def _option_value(field_name: str, option: dict) -> Any:
    # Items saved before raw values were stored only have the display text.
    return _typed(field_name, option["raw"]) if "raw" in option else from_display(field_name, option["value"])


def track_record(supplied: dict[str, list[tuple[str, Any]]], finals: dict[str, Any]) -> TrackRecord:
    """For one field: each source's (matched, disagreements).

    supplied: property key -> (source, value) pairs from its records.
    finals:   property key -> the property's final value.
    A disagreement is a property whose records hold two or more different
    usable values (values cleared as invalid don't count) and whose final
    value is settled, by majority or by a reviewer. Each source counts once
    per property.
    """
    matched: dict[str, int] = {}
    total: dict[str, int] = {}
    for key, pairs in supplied.items():
        final = finals.get(key)
        distinct = {repr(v) for _, v in pairs if v is not None}
        if final is None or len(distinct) < 2:
            continue
        for source, value in {(s, repr(v)) for s, v in pairs if v is not None and s}:
            total[source] = total.get(source, 0) + 1
            matched[source] = matched.get(source, 0) + (value == repr(final))
    return {s: (matched[s], total[s]) for s in total}


def suggest(item: dict, track: TrackRecord, rules: Rules) -> Suggestion:
    """For a tie between sources: suggest the value whose source has matched
    the final value most often when sources disagreed on this field before.
    Every tied source needs enough history; otherwise no suggestion."""
    f = item["field"]
    minimum = (rules.raw.get("merge") or {}).get("suggestion_min_disagreements", 2)
    noun = lowered(label(f))

    def rate(source: str) -> float | None:
        matched, total = track.get(source, (0, 0))
        return matched / total if total >= minimum else None

    def record(source: str) -> str:
        matched, total = track.get(source, (0, 0))
        return f"{source} {matched} of {total}"

    scored = []
    for o in (item.get("detail") or {}).get("options", []):
        rates = [r for r in map(rate, o["sources"]) if r is not None]
        scored.append((max(rates) if rates else None, o))
    sources = [s for _, o in scored for s in o["sources"]]
    evidence = ", ".join(record(s) for s in sources)
    if not scored or any(score is None for score, _ in scored):
        return Suggestion(None, f"No suggestion: not every source here has disagreed on a {noun} at least "
                                f"{minimum} times before ({evidence}).")
    scored.sort(key=lambda so: so[0], reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return Suggestion(None, f"No suggestion: these sources have equal track records ({evidence}).")
    best = scored[0][1]
    return Suggestion(_option_value(f, best),
                      f"Suggested because, when sources disagreed on a {noun} before, the final value matched "
                      f"{evidence}.")


def choices_for(item: dict, current: Any, rules: Rules, track: TrackRecord | None = None) -> list[Choice]:
    """The buttons for one field item. Typing a value is always possible too.
    `track` is each source's record on this field (see Store.track_record)."""
    f, rule, detail = item["field"], item["rule"], item.get("detail") or {}
    critical = f in critical_fields(rules)
    out: list[Choice] = []

    if rule == "merge.conflict":
        suggested = suggest(item, track or {}, rules).value
        for o in detail.get("options", []):
            value = _option_value(f, o)
            if value is None:
                continue
            is_suggested = suggested is not None and value == suggested
            out.append(Choice("approve" if is_suggested else "edit",
                              f"Use {show(f, value)} ({', '.join(o['sources'])})" + (", suggested" if is_suggested else ""),
                              value))
    elif rule == "merge.proposed_change":
        new_value = _typed(f, detail["new"]) if "new" in detail else from_display(f, item.get("after"))
        old_value = _typed(f, detail["old"]) if "old" in detail else from_display(f, item.get("before"))
        if new_value is not None and old_value is not None:
            out.append(Choice("approve", f"Accept {show(f, new_value)}", new_value))
            out.append(Choice("reject", f"Keep {show(f, old_value)}", old_value))
    elif rule in ("zip.truncated", "date.ambiguous"):
        for c in detail.get("candidates", []):
            value = _typed(f, c)
            out.append(Choice("edit", f"Use {show(f, value)}", value))
    elif rule == "merge.missing":
        pass                                            # only typing a value makes sense
    elif item["action"] == "cleared":
        original = item.get("before")
        if rule == "ratio.culprit" and original is not None:
            out.append(Choice("reject", f"Restore {show(f, original)}", original))
        if not critical:
            out.append(Choice("approve", "Leave it empty", None))
    else:                                               # flagged, value kept
        if current is not None:
            out.append(Choice("approve", f"Keep {show(f, current)}", current))
        if not critical:
            out.append(Choice("reject", "Clear it", None))
    return out


def from_display(field_name: str, text: Any) -> Any:
    """Read back a value shown as '$322,000', '2,630' or '2026-03-09'."""
    if not isinstance(text, str):
        return text
    if field_name == "listed_date":
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    if field_name in NUMERIC_FIELDS:
        return parse_number(text, field_name).value
    return text


def _typed(field_name: str, value: Any) -> Any:
    if field_name == "listed_date" and isinstance(value, str):
        return date.fromisoformat(value)
    return value


class EditRefused(ValueError):
    """The typed value can't be used. The message says why."""


def parse_edit(field_name: str, text: str, values: dict, rules: Rules, *, today: date) -> Any:
    """Turn what a reviewer typed into a field value, or raise EditRefused."""
    text = (text or "").strip()
    if not text:
        raise EditRefused("Type a value, or choose one of the buttons.")
    name = label(field_name)

    if field_name == "zip":
        result = normalize_zip(text, values.get("state"))
        problems = [i for i in result.issues if i.action != "fixed"]
        if result.value is None or problems:
            raise EditRefused(problems[0].reason if problems else f"'{text}' isn't a ZIP code.")
        return result.value

    if field_name in NUMERIC_FIELDS:
        result = parse_number(text, field_name)
        if result.value is None:
            raise EditRefused(f"'{text}' isn't a number.")
        _, issues = check_bounds({field_name: result.value}, rules, today)
        if issues:
            raise EditRefused(issues[0].reason.replace(" Cleared.", "")
                              + " If it's really right, the limit can be changed in the rules.")
        return result.value

    if field_name == "listed_date":
        result = normalize_date(text, {})
        if result.value is None:
            raise EditRefused(f"Write the date as YYYY-MM-DD, for example {today.isoformat()}.")
        return result.value

    if field_name == "property_type":
        return normalize_property_type(text, rules).value
    if field_name == "status":
        return normalize_status(text, rules).value
    if field_name in ("address", "city", "state"):
        raise EditRefused(f"{name} decides which house this is, so it isn't edited here. "
                          "Use a possible-duplicate review to merge houses.")
    return text


def problem_label(item: dict) -> str:
    """The problem type an item belongs to, matching the import report's rows."""
    if item["kind"] == "possible_duplicate":
        return "Possible near-duplicates"
    if item["rule"] == "merge.missing":
        cause = (item.get("detail") or {}).get("cause_rule")
        return (_problem_type(cause) if cause else None) or "Missing values"
    return _problem_type(item["rule"]) or "Other"
