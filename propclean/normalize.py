"""Normalization: work out what each raw value *is*, in a standard form.

Every function returns a FieldResult: the new value plus a list of Issues
that explain any change. Normalization does not judge whether a value is
*plausible* (a price of $12 is a perfectly well-formed number); that is
validation's job. Nor does it flag missing values; completeness is also
judged in validation.

Issue actions:
  fixed    the value was changed automatically and the change is safe
  cleared  the value can't be used; it's set to None (the original is kept
           in the Issue, so nothing is lost)
  flagged  the value is kept (or left empty) but someone should know

`review=True` means a person can and should make a decision about it.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

from .rules import Rules, alias_key

# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Issue:
    field: str
    rule: str      # stable id, e.g. "zip.leading_zero_restored"; used for counts
    action: str    # "fixed" | "cleared" | "flagged"
    before: Any
    after: Any
    reason: str    # plain-English sentence for the record's history
    review: bool = False
    detail: dict = field(default_factory=dict)


@dataclass
class FieldResult:
    value: Any
    issues: list[Issue] = field(default_factory=list)


MISSING_TOKENS = {"", "na", "n/a", "null", "none", "nan", "-", "--", "?", "unknown", "tbd"}


def _ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def is_missing(raw: Any) -> bool:
    if raw is None:
        return True
    if isinstance(raw, float) and math.isnan(raw):
        return True
    return _ws(str(raw)).lower() in MISSING_TOKENS


def _missing(raw: Any, field_name: str) -> FieldResult:
    """A missing value. Only logged if it was spelled out (e.g. 'N/A')."""
    if raw is not None and isinstance(raw, str) and raw.strip():
        return FieldResult(None, [Issue(field_name, "text.missing_marker", "fixed", raw, None,
                                        f"'{raw.strip()}' means no value; stored as empty.")])
    return FieldResult(None)


# ---------------------------------------------------------------------------
# Text casing
# ---------------------------------------------------------------------------

_ORDINAL = re.compile(r"^\d+(st|nd|rd|th)$", re.I)
_UPPER_WORDS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW", "PO"}


def _title_word(word: str) -> str:
    lw = word.lower()
    if _ORDINAL.match(word):
        return lw                                   # 3rd, 21st
    if word.upper() in _UPPER_WORDS:
        return word.upper()                         # N, SW
    if any(c.isdigit() for c in word):
        return word.upper()                         # 4B, I-35
    if "-" in word:
        return "-".join(_title_word(p) for p in word.split("-"))
    if lw.startswith("mc") and len(lw) > 2:
        return "Mc" + lw[2].upper() + lw[3:]        # McAllen
    if re.match(r"^o'[a-z]", lw):
        return "O'" + lw[2].upper() + lw[3:]        # O'Neil
    return word[:1].upper() + word[1:].lower()


def smart_title(text: str) -> str:
    return " ".join(_title_word(w) for w in _ws(text).split(" ") if w)


# ---------------------------------------------------------------------------
# Vocabulary fields: city, source, property type, status
# ---------------------------------------------------------------------------


def _vocab(raw: Any, field_name: str, aliases: dict[str, str], *, label: str,
           flag_unknown: bool) -> FieldResult:
    if is_missing(raw):
        return _missing(raw, field_name)
    text = str(raw)
    cleaned = _ws(text)
    key = alias_key(cleaned)
    canonical = aliases.get(key)

    if canonical is not None:
        if canonical == text:
            return FieldResult(canonical)
        if alias_key(canonical) == key:
            rule, reason = f"{field_name}.format", f"Standardized capitalization/spacing of {label}."
        else:
            rule, reason = f"{field_name}.alias", f"'{cleaned}' is a known alternate spelling of '{canonical}'."
        return FieldResult(canonical, [Issue(field_name, rule, "fixed", text, canonical, reason)])

    value = smart_title(cleaned)
    if flag_unknown:
        return FieldResult(value, [Issue(
            field_name, f"{field_name}.unknown", "flagged", text, value,
            f"'{cleaned}' isn't a recognized {label}. Kept as-is; add it to the rules if it's valid.")])
    if value != text:
        return FieldResult(value, [Issue(field_name, f"{field_name}.format", "fixed", text, value,
                                         f"Standardized capitalization/spacing of {label}.")])
    return FieldResult(value)


def normalize_city(raw: Any, rules: Rules) -> FieldResult:
    # Cities are an open list, so an unrecognized city is not a problem.
    return _vocab(raw, "city", rules.city_aliases, label="city", flag_unknown=False)


def normalize_source(raw: Any, rules: Rules) -> FieldResult:
    # An unknown source is flagged so a new feed gets noticed and added deliberately.
    return _vocab(raw, "source", rules.source_aliases, label="source", flag_unknown=True)


def normalize_property_type(raw: Any, rules: Rules) -> FieldResult:
    return _vocab(raw, "property_type", rules.property_type_aliases, label="property type", flag_unknown=True)


def normalize_status(raw: Any, rules: Rules) -> FieldResult:
    return _vocab(raw, "status", rules.status_aliases, label="status", flag_unknown=True)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "puerto rico": "PR", "us virgin islands": "VI", "guam": "GU", "american samoa": "AS",
    "northern mariana islands": "MP",
}
STATE_CODES = set(STATE_NAMES.values())


def normalize_state(raw: Any) -> FieldResult:
    if is_missing(raw):
        return _missing(raw, "state")
    text = str(raw)
    cleaned = _ws(text).replace(".", "")
    code = cleaned.upper() if cleaned.upper() in STATE_CODES else STATE_NAMES.get(cleaned.lower())
    if code is None:
        return FieldResult(None, [Issue("state", "state.unknown", "cleared", text, None,
                                        f"'{cleaned}' isn't a US state or territory.")])
    if code != text:
        return FieldResult(code, [Issue("state", "state.format", "fixed", text, code,
                                        "Standardized to the two-letter state code.")])
    return FieldResult(code)


# ---------------------------------------------------------------------------
# ZIP codes
# ---------------------------------------------------------------------------
# A ZIP's first digit is regional. Only New England, New Jersey and the
# Caribbean territories start with 0. Exceptions are listed as longer
# prefixes. This is a coarse check; a full ZIP reference list is the planned
# upgrade (see DECISIONS.md).

_ZIP_FIRST_DIGIT = {
    "0": "CT MA ME NH NJ RI VT PR VI",
    "1": "DE NY PA",
    "2": "DC MD NC SC VA WV",
    "3": "AL FL GA MS TN",
    "4": "IN KY MI OH",
    "5": "IA MN MT ND SD WI",
    "6": "IL KS MO NE",
    "7": "AR LA OK TX",
    "8": "AZ CO ID NM NV UT WY",
    "9": "AK CA HI OR WA GU AS MP",
}
_ZIP_EXTRA_PREFIXES = {"NY": ("005", "06390"), "TX": ("885",)}

STATE_ZIP_PREFIXES: dict[str, tuple[str, ...]] = {}
for _digit, _states in _ZIP_FIRST_DIGIT.items():
    for _st in _states.split():
        STATE_ZIP_PREFIXES[_st] = (_digit, *_ZIP_EXTRA_PREFIXES.get(_st, ()))


def zip_fits_state(zip_text: str, state: str) -> bool:
    return any(zip_text.startswith(p) for p in STATE_ZIP_PREFIXES.get(state, ()))


def normalize_zip(raw: Any, state: str | None) -> FieldResult:
    if is_missing(raw):
        return _missing(raw, "zip")
    text = str(raw)
    s = re.sub(r"\.0$", "", _ws(text))          # 76114.0 from a spreadsheet
    known_state = state in STATE_ZIP_PREFIXES

    m = re.fullmatch(r"(\d{5})-?(\d{4})", s)
    if m:
        five = m.group(1)
        issues = [Issue("zip", "zip.plus4_trimmed", "fixed", text, five,
                        "Kept the 5-digit ZIP; the +4 extension isn't used.")]
        s = five
    else:
        issues = []

    if re.fullmatch(r"\d{5}", s):
        if known_state and not zip_fits_state(s, state):
            issues.append(Issue("zip", "zip.state_mismatch", "flagged", text, s,
                                f"ZIP {s} isn't in {state}'s ZIP range. The ZIP or the state is wrong.",
                                review=True))
        elif not issues and s != text:
            issues.append(Issue("zip", "zip.format", "fixed", text, s, "Removed stray formatting."))
        return FieldResult(s, issues)

    if re.fullmatch(r"\d{3,4}", s):
        if not known_state:
            return FieldResult(None, [Issue("zip", "zip.short_no_state", "cleared", text, None,
                                            f"ZIP '{s}' is too short, and without a state the "
                                            "missing digit can't be worked out.", review=True)])
        # Spreadsheets strip ALL leading zeros, so a restorable value never starts with 0.
        padded = s.zfill(5)
        lead_ok = not s.startswith("0") and zip_fits_state(padded, state)
        tail_ok = len(s) == 4 and zip_fits_state(s, state)

        if lead_ok and not tail_ok:
            return FieldResult(padded, [Issue(
                "zip", "zip.leading_zero_restored", "fixed", text, padded,
                f"{state} ZIPs start with 0, so the leading zero was lost (a common "
                "spreadsheet problem) and has been restored.")])
        if tail_ok and not lead_ok:
            candidates = [f"{s}{d}" for d in range(10)]
            return FieldResult(None, [Issue(
                "zip", "zip.truncated", "cleared", text, None,
                f"{state} ZIPs don't start with 0, so the last digit is missing. "
                f"It's one of {candidates[0]}–{candidates[-1]}; a person needs to pick.",
                review=True, detail={"candidates": candidates})])
        return FieldResult(None, [Issue(
            "zip", "zip.short_unresolved", "cleared", text, None,
            f"ZIP '{s}' is too short and doesn't fit {state} either way.", review=True)])

    return FieldResult(None, [Issue("zip", "zip.unparseable", "cleared", text, None,
                                    f"'{text.strip()}' isn't a ZIP code.", review=True)])


# ---------------------------------------------------------------------------
# Addresses and the identity key
# ---------------------------------------------------------------------------

STREET_SUFFIXES = {
    "street": "St", "st": "St", "avenue": "Ave", "ave": "Ave", "av": "Ave",
    "drive": "Dr", "dr": "Dr", "lane": "Ln", "ln": "Ln", "court": "Ct", "ct": "Ct",
    "boulevard": "Blvd", "blvd": "Blvd", "road": "Rd", "rd": "Rd", "place": "Pl", "pl": "Pl",
    "terrace": "Ter", "ter": "Ter", "circle": "Cir", "cir": "Cir", "parkway": "Pkwy",
    "pkwy": "Pkwy", "highway": "Hwy", "hwy": "Hwy", "way": "Way", "trail": "Trl", "trl": "Trl",
    "square": "Sq", "sq": "Sq", "cove": "Cv", "cv": "Cv", "crossing": "Xing", "xing": "Xing",
    "loop": "Loop", "alley": "Aly", "aly": "Aly",
}
DIRECTIONALS = {
    "north": "N", "south": "S", "east": "E", "west": "W", "northeast": "NE",
    "northwest": "NW", "southeast": "SE", "southwest": "SW",
    "n": "N", "s": "S", "e": "E", "w": "W", "ne": "NE", "nw": "NW", "se": "SE", "sw": "SW",
}
_UNIT_RE = re.compile(
    r"[\s,]*(?:#\s*|\b(?:apt|apartment|unit|ste|suite)\b\.?\s*#?\s*)([a-z0-9][a-z0-9-]*)\s*$", re.I)


def normalize_address(raw: Any) -> FieldResult:
    """Standard display form: '3954 MAGNOLIA STREET apt 4b' -> '3954 Magnolia St Unit 4B'.

    Street types are abbreviated only in the last position, so '12 Lane Ave'
    keeps 'Lane'. A direction after the house number is abbreviated only when
    a street name follows it, so '100 North St' keeps 'North'.
    """
    if is_missing(raw):
        return _missing(raw, "address")
    original = str(raw)
    text = _ws(original)

    unit = None
    m = _UNIT_RE.search(text)
    if m and m.start() > 0:
        unit = m.group(1).upper()
        text = text[:m.start()]

    tokens = _ws(re.sub(r"[.,]", " ", text)).split(" ")
    trailing_dir = None
    if len(tokens) >= 4 and tokens[-1].lower() in DIRECTIONALS and tokens[-2].lower() in STREET_SUFFIXES:
        trailing_dir = DIRECTIONALS[tokens.pop().lower()]
    number_first = tokens[0][:1].isdigit()
    if len(tokens) >= 2 and not (len(tokens) == 2 and number_first) and tokens[-1].lower() in STREET_SUFFIXES:
        tokens[-1] = STREET_SUFFIXES[tokens[-1].lower()]
    if len(tokens) >= 4 and number_first and tokens[1].lower() in DIRECTIONALS:
        tokens[1] = DIRECTIONALS[tokens[1].lower()]

    value = smart_title(" ".join(tokens))
    if trailing_dir:
        value += f" {trailing_dir}"
    if unit:
        value += f" Unit {unit}"

    if value == original:
        return FieldResult(value)
    return FieldResult(value, [Issue("address", "address.format", "fixed", original, value,
                                     "Standardized capitalization, street-type abbreviation and punctuation.")])


def match_key(address: str | None, city: str | None, state: str | None) -> str | None:
    """Identity of a house: standardized address + city + state.

    Never uses the source's own ID (the same ID is reused for different
    houses) or physical attributes (different houses share them).
    """
    if not (address and city and state):
        return None
    return f"{address.lower()}|{alias_key(city)}|{state.upper()}"


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------

_PLAIN_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_THOUSANDS = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_UNIT_WORDS = re.compile(r"\s*(?:sq\.?\s*ft\.?|sqft|sf|square\s+feet|usd|dollars?)\s*$", re.I)
_SUFFIX = re.compile(r"(-?\d+(?:\.\d+)?)\s*([km])", re.I)

NUMERIC_FIELDS = ("beds", "baths", "sqft", "year_built", "lot_sqft", "list_price", "arv_estimate",
                  "repair_estimate", "rent_estimate_monthly", "days_listed")


def parse_number(raw: Any, field_name: str) -> FieldResult:
    """'$144,000.0' -> 144000, '2,630 sqft' -> 2630, '250k' -> 250000.

    Commas must be thousands separators: '1,5' is refused rather than read as 15.
    """
    if is_missing(raw):
        return _missing(raw, field_name)
    if isinstance(raw, (int, float)):
        return FieldResult(int(raw) if float(raw).is_integer() else float(raw))
    text = str(raw)
    s = _ws(text)

    if _PLAIN_NUMBER.fullmatch(s):
        number = float(s)                      # "144000.0" is the same value; not a change
        return FieldResult(int(number) if number.is_integer() else number)

    t = _UNIT_WORDS.sub("", s.replace("$", "")).strip()
    rule = "number.format"
    m = _SUFFIX.fullmatch(t)
    if m:
        number = float(m.group(1)) * (1_000 if m.group(2).lower() == "k" else 1_000_000)
        rule = "number.suffix_expanded"
    elif _THOUSANDS.fullmatch(t):
        number = float(t.replace(",", ""))
    elif _PLAIN_NUMBER.fullmatch(t):
        number = float(t)
    else:
        return FieldResult(None, [Issue(field_name, "number.unparseable", "cleared", text, None,
                                        f"'{s}' isn't a number.", review=True)])

    value = int(number) if number.is_integer() else number
    return FieldResult(value, [Issue(field_name, rule, "fixed", text, value,
                                     "Removed currency symbols, separators or units.")])


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------
# YYYY-MM-DD style dates are unambiguous. NN-NN-YYYY and NN/NN/YYYY are not:
# 05-04-2026 is 5 April or 4 May. Rows where one part is over 12 prove the
# order. We collect that evidence across the import, per separator (and per
# source if the rules say so), and use it only when it is unanimous.

_ISO = re.compile(r"(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?:[ T].*)?")
_DM_OR_MD = re.compile(r"(\d{1,2})([-/.])(\d{1,2})\2(\d{4})(?:[ T].*)?")
_TEXT_FORMATS = ("%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y")


@dataclass(frozen=True)
class DateOrderDecision:
    group: tuple
    day_first_evidence: int
    month_first_evidence: int

    @property
    def order(self) -> str | None:
        if self.day_first_evidence and not self.month_first_evidence:
            return "DMY"
        if self.month_first_evidence and not self.day_first_evidence:
            return "MDY"
        return None

    @property
    def status(self) -> str:
        if self.order:
            return "decided"
        return "conflict" if self.day_first_evidence else "no_evidence"


def _date_group(sep: str, source: str | None, by_source: bool) -> tuple:
    return (source, sep) if by_source else (sep,)


def infer_date_orders(dates: Iterable[tuple[Any, str | None]], *,
                      group_by_source: bool = False) -> dict[tuple, DateOrderDecision]:
    """dates: (raw date, canonical source) pairs from one import."""
    day_first: Counter = Counter()
    month_first: Counter = Counter()
    groups: set = set()
    for raw, source in dates:
        if is_missing(raw):
            continue
        m = _DM_OR_MD.fullmatch(_ws(str(raw)))
        if not m:
            continue
        a, sep, b = int(m.group(1)), m.group(2), int(m.group(3))
        group = _date_group(sep, source, group_by_source)
        groups.add(group)
        if a > 12 >= b:
            day_first[group] += 1
        elif b > 12 >= a:
            month_first[group] += 1
    return {g: DateOrderDecision(g, day_first[g], month_first[g]) for g in groups}


def _make_date(y: int, m: int, d: int) -> date | None:
    if not 1900 <= y <= 2100:
        return None
    try:
        return date(y, m, d)
    except ValueError:
        return None


def normalize_date(raw: Any, decisions: dict[tuple, DateOrderDecision], *,
                   source: str | None = None, group_by_source: bool = False,
                   field_name: str = "listed_date") -> FieldResult:
    if is_missing(raw):
        return _missing(raw, field_name)
    text = str(raw)
    s = _ws(text)

    def invalid() -> FieldResult:
        return FieldResult(None, [Issue(field_name, "date.invalid", "cleared", text, None,
                                        f"'{s}' isn't a real calendar date.", review=True)])

    def done(value: date, rule: str = "date.format",
             reason: str = "Standardized to YYYY-MM-DD.") -> FieldResult:
        if value.isoformat() == text:
            return FieldResult(value)
        return FieldResult(value, [Issue(field_name, rule, "fixed", text, value.isoformat(), reason)])

    m = _ISO.fullmatch(s)
    if m:
        value = _make_date(int(m.group(1)), int(m.group(3)), int(m.group(4)))
        return done(value) if value else invalid()

    m = _DM_OR_MD.fullmatch(s)
    if m:
        a, sep, b, y = int(m.group(1)), m.group(2), int(m.group(3)), int(m.group(4))
        if a > 12 and b > 12:
            return invalid()
        if a > 12 or a == b:
            value = _make_date(y, b, a)     # day first (or it makes no difference)
            return done(value) if value else invalid()
        if b > 12:
            value = _make_date(y, a, b)     # month first
            return done(value) if value else invalid()

        # Truly ambiguous: both parts are 12 or under and differ.
        decision = decisions.get(_date_group(sep, source, group_by_source))
        day_first = _make_date(y, b, a)
        month_first = _make_date(y, a, b)
        if day_first is None or month_first is None:
            only = day_first or month_first      # at most one reading is a real date
            return done(only) if only else invalid()
        if decision and decision.order:
            value = day_first if decision.order == "DMY" else month_first
            n = decision.day_first_evidence or decision.month_first_evidence
            which = "day-first" if decision.order == "DMY" else "month-first"
            return done(value, "date.order_inferred",
                        f"Read as {which}: {n} other dates in this import written with "
                        f"'{sep}' can only be {which}, and none contradict it.")
        why = ("dates in this import disagree on the order"
               if decision and decision.status == "conflict"
               else "no date in this import shows which order is used")
        return FieldResult(None, [Issue(
            field_name, "date.ambiguous", "cleared", text, None,
            f"'{s}' could be {month_first} or {day_first}, and {why}.", review=True,
            detail={"candidates": [month_first.isoformat(), day_first.isoformat()],
                    "day_first_evidence": decision.day_first_evidence if decision else 0,
                    "month_first_evidence": decision.month_first_evidence if decision else 0})])

    cleaned = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", s.replace(",", " "), flags=re.I)
    for fmt in _TEXT_FORMATS:
        try:
            return done(datetime.strptime(_ws(cleaned), fmt).date())
        except ValueError:
            continue

    return FieldResult(None, [Issue(field_name, "date.unrecognized", "cleared", text, None,
                                    f"'{s}' isn't in a date format we can read safely.", review=True)])


# ---------------------------------------------------------------------------
# Whole records and whole imports
# ---------------------------------------------------------------------------


@dataclass
class NormalizedRecord:
    raw: dict[str, Any]
    values: dict[str, Any]
    issues: list[Issue]
    match_key: str | None
    rejected: str | None = None     # set by validation when the house can't be identified

    def issues_for(self, field_name: str) -> list[Issue]:
        return [i for i in self.issues if i.field == field_name]


@dataclass
class NormalizedBatch:
    records: list[NormalizedRecord]
    date_decisions: dict[tuple, DateOrderDecision]


def normalize_record(row: dict[str, Any], rules: Rules,
                     date_decisions: dict[tuple, DateOrderDecision] | None = None,
                     default_source: str | None = None) -> NormalizedRecord:
    """Normalize one row whose keys are already standard field names."""
    values: dict[str, Any] = {}
    issues: list[Issue] = []

    def take(name: str, result: FieldResult) -> None:
        values[name] = result.value
        issues.extend(result.issues)

    for passthrough in ("record_id", "id"):
        if passthrough in row:
            values[passthrough] = None if is_missing(row[passthrough]) else _ws(str(row[passthrough]))

    source_raw = row.get("source")
    take("source", normalize_source(default_source if is_missing(source_raw) else source_raw, rules))
    take("state", normalize_state(row.get("state")))
    take("address", normalize_address(row.get("address")))
    take("city", normalize_city(row.get("city"), rules))
    take("zip", normalize_zip(row.get("zip"), values["state"]))
    for name in NUMERIC_FIELDS:
        if name in row:
            take(name, parse_number(row[name], name))
    if "property_type" in row:
        take("property_type", normalize_property_type(row["property_type"], rules))
    if "status" in row:
        take("status", normalize_status(row["status"], rules))
    if "listed_date" in row:
        take("listed_date", normalize_date(row["listed_date"], date_decisions or {},
                                           source=values["source"],
                                           group_by_source=rules.date_group_by_source))

    return NormalizedRecord(dict(row), values, issues,
                            match_key(values["address"], values["city"], values["state"]))


def normalize_batch(rows: list[dict[str, Any]], rules: Rules,
                    default_source: str | None = None) -> NormalizedBatch:
    """Normalize one import. Dates need the whole import, so this runs in two passes."""
    def source_of(row: dict) -> str | None:
        raw = row.get("source")
        return normalize_source(default_source if is_missing(raw) else raw, rules).value

    decisions = infer_date_orders(((r.get("listed_date"), source_of(r)) for r in rows),
                                  group_by_source=rules.date_group_by_source)
    records = [normalize_record(r, rules, decisions, default_source) for r in rows]
    return NormalizedBatch(records, decisions)
