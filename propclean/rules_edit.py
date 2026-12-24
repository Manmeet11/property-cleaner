"""Editing rules from the app, as plain functions so the page stays thin.

  editable_*      turn the rules into tables and text a person can edit
  apply_edits     turn the edited tables and text back into rules, checked
  describe_changes  list what changed, in words
  preview         re-run an import's rows under two sets of rules and compare
"""
from __future__ import annotations

import copy
from datetime import date
from typing import Any

from .pipeline import run_import, summarize
from .review import label
from .rules import Rules, RulesError
from .validate import RATIO_LABELS, fmt

VOCAB_SECTIONS = {
    "cities": "City spellings",
    "sources": "Source names",
    "property_types": "Property types",
    "statuses": "Listing statuses",
    "columns.aliases": "Column headers",
}
RATIO_UNITS = {"price_per_sqft": "$ per sqft", "arv_per_sqft": "$ per sqft",
               "price_to_arv": "price as a share of ARV", "rent_to_arv": "monthly rent as a share of ARV"}
SETTINGS = {
    # path: (label, help, kind)
    "merge.suggestion_min_disagreements": (
        "Disagreements a source needs before its value is suggested",
        "When sources tie, a value is suggested only if every tied source has disagreed on that field at least "
        "this many times before.", "int"),
    "validation.history.min_records": (
        "Approved properties needed before comparing prices with history",
        "Per city, falling back to state. Below this, the history check is skipped.", "int"),
    "validation.history.max_robust_z": (
        "How unusual a price per sqft must be to flag it",
        "Distance from the usual price per sqft of approved properties. Higher means fewer flags.", "float"),
    "validation.placeholders.repeated_digit_min_length": (
        "Treat repeated digits as 'unknown' from this many digits",
        "For example 5 means 99999 and 9999999 are treated as placeholders, not prices.", "int"),
    "dates.max_days_in_future": (
        "Days a listing date may be in the future",
        "Listing dates further ahead than this are flagged.", "int"),
    "report.min_rows_to_compare": (
        "Rows a source or file needs before it's compared with earlier imports",
        "Below this, the report says there are too few rows to compare, instead of a misleading change.", "int"),
    "dates.group_inference_by_source": (
        "Work out day/month order separately for each source",
        "Turn on once each feed is known to write dates consistently.", "bool"),
}


def first_upper(text: str) -> str:
    """'price ÷ ARV' -> 'Price ÷ ARV' (str.capitalize would give 'Price ÷ arv')."""
    return text[:1].upper() + text[1:]


def _get(raw: dict, path: str) -> Any:
    node: Any = raw
    for part in path.split("."):
        node = (node or {}).get(part)
    return node


def _set(raw: dict, path: str, value: Any) -> None:
    *parents, last = path.split(".")
    node = raw
    for part in parents:
        node = node.setdefault(part, {})
    node[last] = value


# ---------------------------------------------------------------------------
# Rules -> editable tables and text
# ---------------------------------------------------------------------------


LIMIT_GROUPS = {
    "money": ("Prices and estimates", "$", ["list_price", "arv_estimate", "repair_estimate", "rent_estimate_monthly"]),
    "size": ("Sizes", "sqft", ["sqft", "lot_sqft"]),
    "count": ("Counts", "", ["beds", "baths", "days_listed"]),
}
SHARE_RATIOS = {"price_to_arv", "rent_to_arv"}      # edited as percentages


def _group_of(f: str) -> str:
    return next((g for g, (_, _, fields) in LIMIT_GROUPS.items() if f in fields), "count")


def editable_limits(raw: dict) -> dict[str, list[dict]]:
    """Limits per field, grouped by unit (one number format per table column).
    Year built is separate: see editable_year."""
    groups: dict[str, list[dict]] = {g: [] for g in LIMIT_GROUPS}
    for f, b in (_get(raw, "validation.absolute") or {}).items():
        if "max_years_ahead" in b:
            continue
        groups[_group_of(f)].append({"key": f, "Field": label(f), "Lowest allowed": b.get("min"),
                                     "Highest allowed": b.get("max")})
    return groups


def editable_year(raw: dict, today: date) -> dict:
    """Year built as real years. The latest year is stored as years after the
    current year, so it moves with the calendar."""
    b = (_get(raw, "validation.absolute") or {}).get("year_built") or {}
    return {"earliest": b.get("min"), "latest": today.year + int(b.get("max_years_ahead", 0))}


def editable_ratios(raw: dict) -> dict[str, list[dict]]:
    """Checks between numbers: dollars per sqft, and shares as percentages."""
    out: dict[str, list[dict]] = {"per_sqft": [], "share": []}
    for name, r in (_get(raw, "validation.ratios") or {}).items():
        share = name in SHARE_RATIOS
        scale = (lambda x: round(x * 100, 6)) if share else (lambda x: x)
        out["share" if share else "per_sqft"].append(
            {"key": name, "Check": first_upper(RATIO_LABELS.get(name, name)),
             "Lowest allowed": scale(r["min"]), "Highest allowed": scale(r["max"])})
    return out


def vocab_to_text(vocab: dict) -> str:
    """{"Fort Worth": ["ft worth"]} -> 'Fort Worth: ft worth' (one line per name)."""
    return "\n".join(name + (f": {', '.join(variants)}" if variants else "") for name, variants in (vocab or {}).items())


def text_to_vocab(text: str, what: str) -> dict:
    out: dict[str, list[str]] = {}
    for n, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        name, _, rest = line.partition(":")
        name = name.strip()
        if not name:
            raise RulesError(f"{what}, line {n}: start the line with the standard name, then a colon.")
        if name in out:
            raise RulesError(f"{what}: '{name}' is listed twice.")
        out[name] = [v.strip() for v in rest.split(",") if v.strip()]
    return out


def editable_vocab(raw: dict) -> dict[str, str]:
    return {path: vocab_to_text(_get(raw, path) or {}) for path in VOCAB_SECTIONS}


def editable_settings(raw: dict, defaults: dict | None = None) -> dict[str, Any]:
    """Settings to edit. Rules saved before a setting existed don't have it;
    those show the default (from rules.yaml) instead of an empty value."""
    return {path: _get(raw, path) if _get(raw, path) is not None else _get(defaults or {}, path)
            for path in SETTINGS}


# ---------------------------------------------------------------------------
# Edited tables and text -> rules
# ---------------------------------------------------------------------------


def _number(value: Any, where: str, allow_empty: bool = False) -> float | int | None:
    if value is None or value == "":
        if allow_empty:
            return None
        raise RulesError(f"{where}: enter a number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise RulesError(f"{where}: '{value}' isn't a number.") from None
    return int(number) if number.is_integer() else number


def apply_edits(raw: dict, *, limits: list[dict] | None = None, ratios: list[dict] | None = None,
                vocab: dict[str, str] | None = None, settings: dict[str, Any] | None = None,
                year: dict | None = None, today: date | None = None) -> Rules:
    """Return new, checked rules. Raises RulesError with a message for the person.
    limits and ratios are rows from any of the groups; share ratios are in percent."""
    new = copy.deepcopy(raw)
    for row in limits or []:
        f, where = row["key"], f"Limits, {row['Field']}"
        low = _number(row["Lowest allowed"], where, allow_empty=True)
        high = _number(row["Highest allowed"], where, allow_empty=True)
        if low is not None and high is not None and low > high:
            raise RulesError(f"{where}: the lowest allowed is above the highest.")
        new["validation"]["absolute"][f].update(min=low, max=high)
    if year is not None:
        today = today or date.today()
        earliest = _number(year.get("earliest"), "Year built, earliest", allow_empty=True)
        latest = _number(year.get("latest"), "Year built, latest")
        if latest < today.year:
            raise RulesError(f"Year built, latest: must be {today.year} or later, or new houses would be refused.")
        if earliest is not None and earliest > latest:
            raise RulesError("Year built: the earliest year is after the latest.")
        new["validation"]["absolute"]["year_built"].update(min=earliest, max_years_ahead=int(latest - today.year))
    for row in ratios or []:
        name, where = row["key"], f"Checks between numbers, {row['Check']}"
        low, high = _number(row["Lowest allowed"], where), _number(row["Highest allowed"], where)
        if low >= high:
            raise RulesError(f"{where}: the lowest allowed must be below the highest.")
        if low < 0:
            raise RulesError(f"{where}: can't be negative.")
        if name in SHARE_RATIOS:
            low, high = round(low / 100, 6), round(high / 100, 6)
        new["validation"]["ratios"][name].update(min=low, max=high)
    for path, text in (vocab or {}).items():
        _set(new, path, text_to_vocab(text, VOCAB_SECTIONS[path]))
    for path, value in (settings or {}).items():
        label_, _, kind = SETTINGS[path]
        if kind == "bool":
            value = bool(value)
        else:
            value = _number(value, label_)
            if value < 0:
                raise RulesError(f"{label_}: can't be negative.")
        _set(new, path, value)
    return Rules.from_dict(new)       # structure checks: duplicate spellings, required columns, ...


# ---------------------------------------------------------------------------
# What changed, in words
# ---------------------------------------------------------------------------


def _show_limit(f: str, x: Any) -> str:
    return "no limit" if x is None else fmt(f, x)


def _show_ratio(name: str, x: Any) -> str:
    if x is None:
        return "none"
    if name in SHARE_RATIOS:
        return f"{round(x * 100, 6):g}%"
    return f"${x:,.0f}" if float(x).is_integer() else f"${x:,.2f}"



def describe_changes(old: dict, new: dict, today: date | None = None) -> list[str]:
    today = today or date.today()
    out = []
    old_limits, new_limits = _get(old, "validation.absolute") or {}, _get(new, "validation.absolute") or {}
    for f in new_limits:
        a_b, n_b = old_limits.get(f) or {}, new_limits[f]
        if a_b.get("min") != n_b.get("min"):
            words = "earliest year" if f == "year_built" else "lowest allowed"
            out.append(f"{label(f)}, {words}: {_show_limit(f, a_b.get('min'))} → {_show_limit(f, n_b.get('min'))}")
        if "max_years_ahead" in n_b:
            if a_b.get("max_years_ahead") != n_b["max_years_ahead"]:
                out.append(f"{label(f)}, latest year: {today.year + int(a_b.get('max_years_ahead') or 0)} → "
                           f"{today.year + int(n_b['max_years_ahead'])}")
        elif a_b.get("max") != n_b.get("max"):
            out.append(f"{label(f)}, highest allowed: {_show_limit(f, a_b.get('max'))} → {_show_limit(f, n_b.get('max'))}")
    old_r, new_r = _get(old, "validation.ratios") or {}, _get(new, "validation.ratios") or {}
    for name in new_r:
        for k, words in (("min", "lowest allowed"), ("max", "highest allowed")):
            a, b = (old_r.get(name) or {}).get(k), new_r[name].get(k)
            if a != b:
                out.append(f"{first_upper(RATIO_LABELS.get(name, name))}, {words}: "
                           f"{_show_ratio(name, a)} → {_show_ratio(name, b)}")
    for path, what in VOCAB_SECTIONS.items():
        a, b = _get(old, path) or {}, _get(new, path) or {}
        for name in b:
            if name not in a:
                out.append(f"{what}: added {name}" + (f" ({', '.join(b[name])})" if b[name] else ""))
            else:
                added = sorted(set(b[name] or []) - set(a[name] or []))
                removed = sorted(set(a[name] or []) - set(b[name] or []))
                if added:
                    out.append(f"{what}, {name}: added {', '.join(added)}")
                if removed:
                    out.append(f"{what}, {name}: removed {', '.join(removed)}")
        out += [f"{what}: removed {name}" for name in a if name not in b]
    for path, (label_, _, kind) in SETTINGS.items():
        a, b = _get(old, path), _get(new, path)
        if a != b:
            show = (lambda x: "on" if x else "off") if kind == "bool" else (lambda x: f"{x:g}" if x is not None else "none")
            out.append(f"{label_}: {show(a)} → {show(b)}")
    return out


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------


def preview(rows: list[dict], current: Rules, proposed: Rules, *, today: date) -> dict:
    """Run the same rows, as a fresh import, under both sets of rules."""
    results = {}
    for name, rules in (("current", current), ("proposed", proposed)):
        result = run_import(rows, rules, today=today)
        results[name] = {"summary": summarize(result, rules),
                         "items": {(p.values.get("address"), i.field, i.rule) for p in result.properties
                                   for i in p.issues if i.review}}
    cur, new = results["current"], results["proposed"]
    measures = [("Review items", "review_items"), ("Ready to use", "properties_ready"),
                ("Rows usable as sent (%)", "arrival_quality"), ("Rows rejected", "records_rejected")]
    table = [{"Measure": m, "Current rules": cur["summary"][k], "With your changes": new["summary"][k]}
             for m, k in measures]
    return {"table": table,
            "closed": sorted(cur["items"] - new["items"], key=str),
            "opened": sorted(new["items"] - cur["items"], key=str)}
