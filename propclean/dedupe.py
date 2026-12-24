"""Duplicates: group records into properties, merge each group, and find
possible near-duplicates for a person to confirm.

The merge is a pure function of (records, existing approved values, human
decisions). Rebuilding a property from the same inputs always gives the same
result, which is what makes rolling back an import possible: replay the
remaining imports and decisions.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher
from typing import Any, Iterable

from .normalize import Issue, NormalizedRecord, STREET_SUFFIXES
from .validate import LABELS, field_noun, fmt
from .rules import Rules

NOT_MERGED = {"record_id", "id", "source"}

# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------


def group_records(records: Iterable[NormalizedRecord],
                  key_links: dict[str, str] | None = None) -> dict[str, list[NormalizedRecord]]:
    """Group accepted records by match key. `key_links` maps a key to the key it
    was confirmed to be the same house as (from near-duplicate reviews)."""
    links = key_links or {}
    groups: dict[str, list[NormalizedRecord]] = {}
    for record in records:
        if record.rejected or record.match_key is None:
            continue
        key = record.match_key
        seen = set()
        while key in links and key not in seen:     # follow chains, guard against loops
            seen.add(key)
            key = links[key]
        groups.setdefault(key, []).append(record)
    return groups


# ---------------------------------------------------------------------------
# Merging
# ---------------------------------------------------------------------------


@dataclass
class Property:
    key: str
    values: dict[str, Any]
    record_ids: list[str]
    sources: list[str]
    field_sources: dict[str, list[str]]        # field -> sources that supplied the chosen value
    issues: list[Issue] = field(default_factory=list)

    @property
    def needs_review(self) -> bool:
        return any(i.review for i in self.issues)


def _label(f: str) -> str:
    return LABELS.get(f, f.replace("_", " ").capitalize())


def _show(f: str, v: Any) -> str:
    return v.isoformat() if isinstance(v, date) else fmt(f, v)


def _rid(record: NormalizedRecord) -> str:
    return record.values.get("record_id") or "?"


def merge_property(key: str, records: list[NormalizedRecord], rules: Rules, *,
                   existing: dict[str, Any] | None = None,
                   decisions: dict[str, Any] | None = None) -> Property:
    """Merge one group of records into one property.

    existing:  approved values from earlier imports. Never overwritten here;
               a different incoming value becomes a proposed change.
    decisions: a reviewer's choice per field. Applied last, always wins.
    """
    cfg = rules.raw.get("merge") or {}
    policies = cfg.get("field_policies") or {}
    default_policy = cfg.get("default_policy", "consensus")
    existing = existing or {}
    decisions = decisions or {}

    fields = [f for r in records for f in r.values if f not in NOT_MERGED]
    fields = list(dict.fromkeys([*fields, *(f for f in existing if f not in NOT_MERGED)]))
    values: dict[str, Any] = {}
    field_sources: dict[str, list[str]] = {}
    issues: list[Issue] = []

    for f in fields:
        supplied = [(r.values.get(f), r.values.get("source"), _rid(r))
                    for r in records if r.values.get(f) is not None]
        missing_from = [_rid(r) for r in records if r.values.get(f) is None]
        chosen, chosen_sources = None, []

        if supplied:
            policy = policies.get(f, default_policy)
            if policy in ("earliest", "latest"):
                pick = (min if policy == "earliest" else max)(supplied, key=lambda s: s[0])
                chosen, chosen_sources = pick[0], [pick[1]]
                if len({s[0] for s in supplied}) > 1:
                    issues.append(Issue(f, f"merge.{policy}", "fixed", None, _show(f, chosen),
                                        f"Sources gave different {field_noun(f)}s; used the {policy} "
                                        f"({_show(f, chosen)}, from {pick[1]}).",
                                        detail={"values": [[_show(f, v), s, rid] for v, s, rid in supplied]}))
            else:
                counts = Counter(v for v, _, _ in supplied)
                ranked = counts.most_common()
                top_value, top_n = ranked[0]
                if len(ranked) == 1 or top_n > ranked[1][1]:
                    chosen = top_value
                    chosen_sources = [s for v, s, _ in supplied if v == chosen]
                    if len(ranked) > 1:
                        overruled = [(v, s, rid) for v, s, rid in supplied if v != chosen]
                        issues.append(Issue(
                            f, "merge.majority", "fixed", None, _show(f, chosen),
                            f"{top_n} of {len(supplied)} sources agree on {_show(f, chosen)}; "
                            + "; ".join(f"{s} said {_show(f, v)}" for v, s, _ in overruled) + " (overruled).",
                            detail={"overruled": [[_show(f, v), s, rid] for v, s, rid in overruled]}))
                else:
                    tied = [v for v, n in ranked if n == top_n]
                    options = [{"value": _show(f, v), "raw": v, "sources": [s for x, s, _ in supplied if x == v]}
                               for v in tied]
                    issues.append(Issue(
                        f, "merge.conflict", "flagged", None, None,
                        f"Sources are split on {field_noun(f)}: "
                        + " vs ".join(f"{o['value']} ({', '.join(o['sources'])})" for o in options)
                        + ". Left empty until someone decides.",
                        review=True, detail={"options": options}))

            if chosen is not None and missing_from and len(records) > 1:
                issues.append(Issue(f, "merge.filled", "fixed", None, _show(f, chosen),
                                    f"Filled from {', '.join(chosen_sources)}; record(s) "
                                    f"{', '.join(missing_from)} had no usable value.",
                                    detail={"missing_from": missing_from}))

        # Earlier approved values win over this import, except for fields with an
        # earliest/latest policy: there the policy decides across imports too.
        old = existing.get(f)
        policy = policies.get(f, default_policy)
        if old is not None and chosen is not None and policy in ("earliest", "latest"):
            pick = (min if policy == "earliest" else max)(old, chosen)
            if pick != old:
                issues.append(Issue(f, f"merge.{policy}", "fixed", _show(f, old), _show(f, pick),
                                    f"This import has an {policy} {field_noun(f)} ({_show(f, pick)}, "
                                    f"from {', '.join(chosen_sources)}); replaced {_show(f, old)}."))
            else:
                chosen_sources = ["approved"]
            chosen, old = pick, None
        if old is not None:
            if chosen is not None and chosen != old:
                issues.append(Issue(f, "merge.proposed_change", "flagged", _show(f, old), _show(f, chosen),
                                    f"This import says {_show(f, chosen)} ({', '.join(chosen_sources)}); "
                                    f"the approved value is {_show(f, old)}. Kept the approved value "
                                    "until someone accepts the change.", review=True,
                                    detail={"old": old, "new": chosen, "sources": chosen_sources}))
            elif chosen is None:
                # A tie in this import doesn't erase an approved value either.
                tie = next((i for i in issues if i.field == f and i.rule == "merge.conflict"), None)
                if tie:
                    issues.remove(tie)
                    issues.append(Issue(f, "merge.kept_approved", "fixed", None, _show(f, old),
                                        f"Sources in this import are split ({', '.join(o['value'] for o in tie.detail['options'])}); "
                                        f"kept the approved value {_show(f, old)}.", detail=tie.detail))
            chosen, chosen_sources = old, ["approved"]

        if f in decisions:
            decided = decisions[f]
            issues = [i for i in issues if not (i.field == f and i.review)]
            issues.append(Issue(f, "review.decided", "fixed", _show(f, chosen) if chosen is not None else None,
                                _show(f, decided) if decided is not None else None,
                                "Set by a reviewer's decision."))
            chosen, chosen_sources = decided, ["reviewer"]

        values[f] = chosen
        field_sources[f] = chosen_sources

    # Record-level problems stay open only if merging didn't solve them:
    # a cleared value is solved when a duplicate supplied one; a flagged value
    # is solved when the merge chose a different value; a decision solves both.
    for r in records:
        for i in r.issues:
            if not i.review or i.field not in values or i.field in decisions:
                continue
            v = values[i.field]
            still_open = v is None if i.action == "cleared" else (i.action == "flagged" and i.after == v)
            already = next((x for x in issues if x.field == i.field and x.rule == i.rule and x.review), None)
            if still_open and already is not None:
                already.detail.setdefault("record_ids", [already.detail.get("record_id")]).append(_rid(r))
                continue                       # one question per field, even if several records raise it
            if still_open:
                issues.append(Issue(i.field, i.rule, i.action, i.before, i.after, i.reason, True,
                                    {**i.detail, "record_id": _rid(r)}))

    critical = set(cfg.get("critical_fields") or [])
    for f in dict.fromkeys([*(cfg.get("completeness_fields") or []), *critical]):
        if values.get(f) is None and not any(i.field == f and i.review for i in issues):
            needed = f in critical
            # If a value arrived but was cleared (a $12 price), say so: that's the cause.
            cause = next((i for r in records for i in r.issues if i.field == f and i.action == "cleared"), None)
            issues.append(Issue(f, "merge.missing", "flagged", None, None,
                                f"No source has a usable {field_noun(f)}"
                                + (f" ({cause.reason.rstrip('.')})" if cause else "") + ". "
                                + ("It's needed before this property is ready; please fill it in."
                                   if needed else "A person can fill it in."),
                                review=needed, detail={"cause_rule": cause.rule} if cause else {}))

    return Property(
        key=key, values=values,
        record_ids=[_rid(r) for r in records],
        sources=sorted({r.values.get("source") for r in records if r.values.get("source")}),
        field_sources=field_sources, issues=issues)


def is_ready(prop: Property, rules: Rules) -> bool:
    critical = (rules.raw.get("merge") or {}).get("critical_fields") or []
    return not prop.needs_review and all(prop.values.get(f) is not None for f in critical)


# ---------------------------------------------------------------------------
# Possible near-duplicates
# ---------------------------------------------------------------------------

_SUFFIX_FORMS = set(STREET_SUFFIXES.values())


@dataclass(frozen=True)
class AddressParts:
    number: str | None
    name: str           # street name without the street type
    suffix: str | None
    unit: str | None


def split_address(display: str) -> AddressParts:
    """Split a *normalized* address: '3954 Magnolia St Unit 4B'."""
    unit = None
    m = re.search(r"\sUnit\s(\S+)$", display)
    if m:
        unit, display = m.group(1), display[:m.start()]
    tokens = display.split(" ")
    number = tokens.pop(0) if tokens and tokens[0][:1].isdigit() else None
    suffix = tokens.pop() if len(tokens) > 1 and tokens[-1] in _SUFFIX_FORMS else None
    return AddressParts(number, " ".join(tokens).lower(), suffix, unit)


def one_edit_apart(a: str, b: str) -> bool:
    """True if a and b differ by one changed, added, removed or swapped character."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                                  and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


@dataclass(frozen=True)
class DuplicateCandidate:
    key_a: str
    key_b: str
    reason: str
    evidence: dict


EVIDENCE_FIELDS = ("zip", "beds", "baths", "sqft", "year_built", "property_type")
# If both houses know one of these and they differ, they're different houses (neighbours,
# not a typo): a mistyped address on the same house still has the same building.
PHYSICAL_FIELDS = ("sqft", "year_built", "beds", "baths", "lot_sqft")


def physically_different(a: dict, b: dict) -> bool:
    return any(a.get(f) is not None and b.get(f) is not None and a.get(f) != b.get(f) for f in PHYSICAL_FIELDS)


def find_possible_duplicates(properties: Iterable[Property], *, name_similarity: float = 0.85,
                             known_distinct: set[frozenset] | None = None) -> list[DuplicateCandidate]:
    """Pairs of properties that might be the same house. Never merged here.

    Same city/state and unit, and either:
      - same street, house numbers one edit apart (3954 vs 3945), or
      - same house number, street names nearly equal (Magnolia vs Magnolai),
        or the same name with a different street type (Main St vs Main Ave).
    Pairs a reviewer already marked as different houses are skipped, and so
    are pairs whose known sqft, year built, beds, baths or lot size differ.
    """
    known_distinct = known_distinct or set()
    props = list(properties)
    parts = {p.key: split_address(p.values.get("address") or "") for p in props}
    by_place: dict[tuple, list[Property]] = {}
    for p in props:
        by_place.setdefault((p.values.get("city"), p.values.get("state")), []).append(p)

    out = []
    for group in by_place.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if frozenset((a.key, b.key)) in known_distinct:
                    continue
                pa, pb = parts[a.key], parts[b.key]
                if pa.unit != pb.unit or not pa.number or not pb.number or physically_different(a.values, b.values):
                    continue
                reason = None
                if pa.name == pb.name and pa.suffix == pb.suffix and one_edit_apart(pa.number, pb.number):
                    reason = f"House numbers {pa.number} and {pb.number} differ by one digit on the same street."
                elif pa.number == pb.number and pa.name != pb.name and \
                        SequenceMatcher(None, pa.name, pb.name).ratio() >= name_similarity:
                    reason = f"Same house number; street names '{pa.name}' and '{pb.name}' are nearly identical."
                elif pa.number == pb.number and pa.name == pb.name and pa.suffix != pb.suffix:
                    reason = f"Same number and street name, different street type ({pa.suffix} vs {pb.suffix})."
                if reason:
                    evidence = {f: {"a": a.values.get(f), "b": b.values.get(f),
                                    "match": a.values.get(f) == b.values.get(f) and a.values.get(f) is not None}
                                for f in EVIDENCE_FIELDS}
                    out.append(DuplicateCandidate(a.key, b.key, reason, evidence))
    return out
