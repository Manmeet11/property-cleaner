"""Validation: decide whether well-formed values are believable.

Runs after normalization, on one record at a time:

  identity  no address, city or state -> record rejected
  layer 1   impossible values (bounds, placeholders) -> field cleared
  layer 2   ratios between fields; find the one wrong field if possible
  dates     listing dates in the future -> flagged

Layer 3 (price per sqft vs approved history) is defined here but runs once
per merged property, in the pipeline: per record it would flag every
duplicate of the same house, and it should skip prices already approved.

Thresholds come from the `validation` section of rules.yaml.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Iterable

from .normalize import Issue, NormalizedRecord
from .rules import Rules, alias_key

LABELS = {
    "list_price": "Price", "arv_estimate": "ARV", "repair_estimate": "Repair estimate",
    "rent_estimate_monthly": "Monthly rent", "sqft": "Square footage", "lot_sqft": "Lot size",
    "beds": "Beds", "baths": "Baths", "year_built": "Year built", "days_listed": "Days listed",
}
MONEY = {"list_price", "arv_estimate", "repair_estimate", "rent_estimate_monthly"}


def lowered(text: str) -> str:
    """A label for the middle of a sentence: 'Square footage' -> 'square footage',
    but acronyms stay as they are: 'ARV' -> 'ARV'."""
    return text if text.split(" ")[0].isupper() else text[:1].lower() + text[1:]


def field_noun(field_name: str) -> str:
    return lowered(LABELS.get(field_name, field_name.replace("_", " ")))


NO_GROUPING = {"year_built", "zip", "id", "record_id"}


def fmt(field_name: str, x: Any) -> str:
    if isinstance(x, (int, float)) and field_name in NO_GROUPING:
        return str(int(x)) if float(x).is_integer() else str(x)
    if isinstance(x, (int, float)):
        if float(x).is_integer():
            text = f"{x:,.0f}"
        elif field_name in MONEY:
            text = f"{x:,.2f}"
        else:
            text = f"{x:,.2f}".rstrip("0").rstrip(".")      # 2.5 baths, not 2.50
        return f"${text}" if field_name in MONEY else text
    return str(x)


def _config(rules: Rules) -> dict:
    return rules.raw.get("validation") or {}


# ---------------------------------------------------------------------------
# Layer 1: impossible values
# ---------------------------------------------------------------------------


def is_placeholder(x: Any, placeholders: dict) -> bool:
    """9999999, 1234567 and the like: someone's way of typing 'unknown'."""
    if not isinstance(x, (int, float)) or not float(x).is_integer():
        return False
    digits = str(abs(int(x)))
    min_len = placeholders.get("repeated_digit_min_length", 5)
    return int(x) in (placeholders.get("values") or []) or (len(digits) >= min_len and len(set(digits)) == 1)


def check_bounds(values: dict, rules: Rules, today: date) -> tuple[dict, list[Issue]]:
    cfg = _config(rules)
    placeholders = cfg.get("placeholders") or {}
    placeholder_fields = set(placeholders.get("fields") or [])
    values, issues = dict(values), []

    for name, bounds in (cfg.get("absolute") or {}).items():
        x = values.get(name)
        if not isinstance(x, (int, float)):
            continue
        label = LABELS.get(name, name)
        low = bounds.get("min")
        high = bounds.get("max")
        if "max_years_ahead" in bounds:
            high = today.year + bounds["max_years_ahead"]

        if name in placeholder_fields and is_placeholder(x, placeholders):
            reason = f"{label} {fmt(name, x)} looks like a placeholder for 'unknown', not a real value."
            rule = "bounds.placeholder"
        elif low is not None and x < low:
            reason = f"{label} {fmt(name, x)} is below the minimum of {fmt(name, low)}."
            rule = "bounds.too_low"
        elif high is not None and x > high:
            reason = f"{label} {fmt(name, x)} is above the maximum of {fmt(name, high)}."
            rule = "bounds.too_high"
        else:
            continue
        values[name] = None
        issues.append(Issue(name, rule, "cleared", x, None, reason + " Cleared.",
                            detail={"min": low, "max": high}))
    return values, issues


# ---------------------------------------------------------------------------
# Layer 2: fields that check each other
# ---------------------------------------------------------------------------


RATIO_LABELS = {"price_to_arv": "price ÷ ARV", "price_per_sqft": "price per sqft",
                "arv_per_sqft": "ARV per sqft", "rent_to_arv": "monthly rent ÷ ARV"}


def _ratio_text(name: str, c: dict) -> str:
    money = c["denominator"] == "sqft"
    show = (lambda x: f"${x:,.0f}") if money else (lambda x: f"{x * 100:.3g}%")
    return (f"{RATIO_LABELS.get(name, name)} is {show(c['value'])}, outside the expected "
            f"{show(c['min'])}–{show(c['max'])}")


def check_ratios(values: dict, rules: Rules) -> tuple[dict, list[Issue]]:
    """Compute every ratio whose two fields are present, then work out which
    field is wrong.

    The culprit is the one field that appears in *every* failing ratio and in
    *no* passing ratio: it alone explains all the failures, and it agrees with
    nothing. If there isn't exactly one such field, every field in a failing
    ratio is flagged for review and nothing is cleared.

    Example: ARV wrong -> price/ARV, ARV/sqft and rent/ARV fail; price/sqft
    passes. ARV is in all three failures and not in the passing check. Rent
    is in one failure only, so it isn't blamed.
    """
    ratios = _config(rules).get("ratios") or {}
    values = dict(values)
    computed: dict[str, dict] = {}
    for name, spec in ratios.items():
        num, den = values.get(spec["numerator"]), values.get(spec["denominator"])
        if not isinstance(num, (int, float)) or not isinstance(den, (int, float)) or den == 0:
            continue
        r = num / den
        computed[name] = {**spec, "value": r, "ok": spec["min"] <= r <= spec["max"]}

    failing = [n for n, c in computed.items() if not c["ok"]]
    if not failing:
        return values, []

    involved = {c[k] for n in failing for c in [computed[n]] for k in ("numerator", "denominator")}

    in_every_failure = set.intersection(
        *({computed[n]["numerator"], computed[n]["denominator"]} for n in failing))
    in_a_pass = {c[k] for c in computed.values() if c["ok"] for k in ("numerator", "denominator")}
    culprits = sorted(in_every_failure - in_a_pass)
    detail = {n: {"value": round(c["value"], 4), "min": c["min"], "max": c["max"], "ok": c["ok"]}
              for n, c in computed.items()}

    if len(culprits) == 1:
        f = culprits[0]
        x = values[f]
        values[f] = None
        failed = "; ".join(_ratio_text(n, computed[n]) for n in failing)
        others = ", ".join(RATIO_LABELS.get(n, n) for n in sorted(n for n, c in computed.items() if c["ok"]))
        return values, [Issue(
            f, "ratio.culprit", "cleared", x, None,
            f"{LABELS.get(f, f)} {fmt(f, x)} doesn't fit the other numbers: {failed}. It's the only number "
            f"in every failed check, and the checks without it pass ({others}). Cleared; a reviewer can restore it.",
            review=True, detail={"ratios": detail})]

    failed = "; ".join(_ratio_text(n, computed[n]) for n in failing)
    suspects = " or ".join(field_noun(x) for x in sorted(involved))
    return values, [Issue(
        f, "ratio.unresolved", "flagged", values[f], values[f],
        f"{failed[:1].upper() + failed[1:]}, and it isn't clear whether the {suspects} is wrong. "
        f"Kept {field_noun(f)} {fmt(f, values[f])} for a reviewer to decide.",
        review=True, detail={"ratios": detail}) for f in sorted(involved)]


# ---------------------------------------------------------------------------
# Layer 3: approved history
# ---------------------------------------------------------------------------


@dataclass
class HistoryBaseline:
    """Price per sqft of approved properties, grouped by city and by state."""
    groups: dict[tuple, list[float]]
    min_records: int = 10
    max_robust_z: float = 4.0

    @classmethod
    def from_properties(cls, properties: Iterable[dict], rules: Rules) -> "HistoryBaseline":
        cfg = (_config(rules).get("history") or {})
        groups: dict[tuple, list[float]] = {}
        for p in properties:
            price, sqft = p.get("list_price"), p.get("sqft")
            if not (isinstance(price, (int, float)) and isinstance(sqft, (int, float)) and sqft > 0):
                continue
            ppsf = price / sqft
            for g in cls._groups_for(p):
                groups.setdefault(g, []).append(ppsf)
        return cls(groups, cfg.get("min_records", 10), cfg.get("max_robust_z", 4))

    @staticmethod
    def _groups_for(values: dict) -> list[tuple]:
        out = []
        if values.get("city") and values.get("state"):
            out.append(("city", alias_key(values["city"]), values["state"]))
        if values.get("state"):
            out.append(("state", values["state"]))
        return out

    def level_for(self, values: dict) -> tuple | None:
        """The most specific group with enough history, or None (check skipped)."""
        for g in self._groups_for(values):
            if len(self.groups.get(g, [])) >= self.min_records:
                return g
        return None

    def check(self, values: dict) -> Issue | None:
        price, sqft = values.get("list_price"), values.get("sqft")
        if not (isinstance(price, (int, float)) and isinstance(sqft, (int, float)) and sqft > 0):
            return None
        group = self.level_for(values)
        if group is None:
            return None
        history = self.groups[group]
        median = statistics.median(history)
        mad = statistics.median(abs(x - median) for x in history)
        if mad == 0:
            return None
        ppsf = price / sqft
        z = 0.6745 * (ppsf - median) / mad
        if abs(z) <= self.max_robust_z:
            return None
        where = values["city"] if group[0] == "city" else f"{group[1]} (state-wide)"
        return Issue("list_price", "history.outlier", "flagged", price, price,
                     f"${ppsf:,.0f}/sqft is unusual for {where}, where approved properties have a "
                     f"median of ${median:,.0f}/sqft ({len(history)} properties). Kept for review.",
                     review=True, detail={"group": list(group), "ppsf": round(ppsf, 2),
                                          "median": round(median, 2), "robust_z": round(z, 2),
                                          "n": len(history)})


# ---------------------------------------------------------------------------
# Whole record
# ---------------------------------------------------------------------------


def check_dates(values: dict, rules: Rules, today: date) -> list[Issue]:
    limit = (rules.raw.get("dates") or {}).get("max_days_in_future", 0)
    d = values.get("listed_date")
    if isinstance(d, date) and (d - today).days > limit:
        return [Issue("listed_date", "date.future", "flagged", d.isoformat(), d.isoformat(),
                      f"Listing date {d.isoformat()} is after today ({today.isoformat()}).")]
    return []


def validate_record(record: NormalizedRecord, rules: Rules, *, today: date) -> NormalizedRecord:
    """Return a new record with validation issues added; the input is unchanged."""
    if record.match_key is None:
        missing = [f for f in ("address", "city", "state") if not record.values.get(f)]
        reason = f"Can't tell which house this is: no usable {', '.join(missing)}."
        issue = Issue("record", "record.unidentifiable", "flagged", None, None, reason + " Rejected.")
        return replace(record, issues=[*record.issues, issue], rejected=reason)

    values, issues = check_bounds(record.values, rules, today)
    values, ratio_issues = check_ratios(values, rules)
    issues += ratio_issues
    issues += check_dates(values, rules, today)
    return replace(record, values=values, issues=[*record.issues, *issues])
