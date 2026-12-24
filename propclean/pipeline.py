"""Run one import end to end, and summarize what happened.

  rows -> normalize -> validate -> group -> merge -> near-duplicates

Everything here is pure: the same rows, rules and stored state give the same
result. Storage (next step) supplies `existing`, `decisions`, `key_links`,
`known_distinct` and `history` from the database.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .dedupe import (DuplicateCandidate, Property, find_possible_duplicates, group_records, is_ready,
                     merge_property)
from .normalize import DateOrderDecision, NormalizedRecord, is_missing, normalize_batch
from .rules import Rules
from .validate import HistoryBaseline, validate_record


@dataclass
class ImportResult:
    rules_fingerprint: str
    records: list[NormalizedRecord]                 # every row, normalized and validated
    properties: list[Property]
    candidates: list[DuplicateCandidate]
    date_decisions: dict[tuple, DateOrderDecision] = field(default_factory=dict)
    groups: dict[str, list[NormalizedRecord]] = field(default_factory=dict)   # property key -> its records

    @property
    def rejected(self) -> list[NormalizedRecord]:
        return [r for r in self.records if r.rejected]


def run_import(rows: list[dict[str, Any]], rules: Rules, *, today: date,
               default_source: str | None = None,
               history: HistoryBaseline | None = None,
               existing: dict[str, dict] | None = None,
               decisions: dict[str, dict] | None = None,
               key_links: dict[str, str] | None = None,
               known_distinct: set[frozenset] | None = None,
               other_properties: list[Property] | None = None) -> ImportResult:
    """rows: dicts keyed by standard field names (see schema.to_canonical_rows).

    existing / decisions are keyed by property key, then field.
    other_properties: properties already stored that this import doesn't
    touch; new houses are checked against them for possible duplicates.
    """
    existing, decisions = existing or {}, decisions or {}
    batch = normalize_batch(rows, rules, default_source)
    records = [validate_record(r, rules, today=today) for r in batch.records]
    groups = group_records(records, key_links)
    properties = [merge_property(k, recs, rules, existing=existing.get(k), decisions=decisions.get(k))
                  for k, recs in groups.items()]
    if history is not None:
        for prop in properties:
            check_history(prop, history, existing.get(prop.key) or {})
    touched = {p.key for p in properties}
    others = [p for p in (other_properties or []) if p.key not in touched]
    candidates = [c for c in find_possible_duplicates([*properties, *others], known_distinct=known_distinct)
                  if c.key_a in touched or c.key_b in touched]
    return ImportResult(rules.fingerprint, records, properties, candidates, batch.date_decisions, groups)


def check_history(prop: Property, history: HistoryBaseline, approved: dict) -> None:
    """Layer 3, once per property. Prices already approved or set by a
    reviewer aren't questioned again."""
    price = prop.values.get("list_price")
    if price is None or price == approved.get("list_price") or \
            prop.field_sources.get("list_price") in (["approved"], ["reviewer"]):
        return
    issue = history.check(prop.values)
    if issue:
        prop.issues.append(issue)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

# Problem types for the before/after table: (label, rule prefixes)
PROBLEM_TYPES = [
    ("City names", ("city.",)),
    ("Addresses", ("address.",)),
    ("Source names", ("source.",)),
    ("ZIP codes", ("zip.",)),
    ("Number formatting", ("number.",)),
    ("Dates", ("date.",)),
    ("Impossible values", ("bounds.",)),
    ("Numbers that don't add up", ("ratio.", "history.")),
    ("Sources disagree", ("merge.majority", "merge.kept_approved", "merge.conflict", "merge.proposed_change")),
]


def _problem_type(rule: str) -> str | None:
    for label, prefixes in PROBLEM_TYPES:
        if rule.startswith(prefixes):
            return label
    return None


def is_clean_on_arrival(record: NormalizedRecord) -> bool:
    """Usable as sent: no field had to be cleared or flagged.

    Safe formatting fixes (casing, '$', date layout) don't count against a
    source; counting them would put every feed near 0% and hide real problems.
    """
    return not record.rejected and all(i.action == "fixed" for i in record.issues)


PROBLEM_ORDER = [label for label, _ in PROBLEM_TYPES] + [
    "Missing values", "Duplicate records", "Possible near-duplicates", "Rejected (unidentifiable)"]


def _review_label(issue) -> str:
    """Which problem row an open review item belongs to. A missing value
    caused by clearing a bad one (a $12 price) belongs to that cause."""
    if issue.rule == "merge.missing":
        cause = issue.detail.get("cause_rule")
        return _problem_type(cause) if cause and _problem_type(cause) else "Missing values"
    return _problem_type(issue.rule) or "Other"


def problem_outcomes(result: ImportResult, completeness: list[str]) -> list[dict]:
    """Per problem type, what happened to each one found:

      fixed         corrected, or replaced by a good value from a duplicate
      left          cleared or flagged with nothing to decide (a missing bed
                    count, a cleared sqft no other source had)
      needs_person  open review items: the same count as the review queue

    Found, fixed and left count rows as they arrived; needs_person counts
    review items (one per property and field).
    """
    rows: dict[str, Counter] = defaultdict(Counter)
    props = {p.key: p for p in result.properties}
    for key, recs in result.groups.items():
        prop = props[key]
        under_review = {i.field for i in prop.issues if i.review}
        for rec in recs:
            for i in rec.issues:
                label = _problem_type(i.rule)
                if not label:
                    continue
                rows[label]["found"] += 1
                now = prop.values.get(i.field)
                if i.action == "fixed" or (i.action == "cleared" and now is not None) \
                        or (i.action == "flagged" and now != i.after):
                    rows[label]["fixed"] += 1
                elif i.field not in under_review:
                    rows[label]["left"] += 1
            for f in completeness:
                if is_missing(rec.raw.get(f)):
                    rows["Missing values"]["found"] += 1
                    if prop.values.get(f) is not None:
                        rows["Missing values"]["fixed"] += 1
                    elif f not in under_review:
                        rows["Missing values"]["left"] += 1
        for i in prop.issues:
            if i.rule in ("merge.majority", "merge.kept_approved"):
                rows["Sources disagree"].update(found=1, fixed=1)
            if not i.review:
                continue
            label = _review_label(i)
            rows[label]["needs_person"] += 1
            if i.rule.startswith(("merge.conflict", "merge.proposed_change", "history.")):
                rows[label]["found"] += 1          # these are only found when merging

    accepted = sum(len(recs) for recs in result.groups.values())
    rows["Duplicate records"].update(found=accepted - len(props), fixed=accepted - len(props))
    rows["Possible near-duplicates"].update(found=len(result.candidates), needs_person=len(result.candidates))
    rows["Rejected (unidentifiable)"].update(found=len(result.rejected), left=len(result.rejected))

    return [{"problem": label, "found": rows[label]["found"], "fixed": rows[label]["fixed"],
             "left": rows[label]["left"], "needs_person": rows[label]["needs_person"]}
            for label in PROBLEM_ORDER if rows[label]["found"] or rows[label]["needs_person"]]


def summarize(result: ImportResult, rules: Rules) -> dict[str, Any]:
    records, props = result.records, result.properties
    accepted = [r for r in records if not r.rejected]
    completeness = (rules.raw.get("merge") or {}).get("completeness_fields") or []

    problems = problem_outcomes(result, completeness)
    actions = Counter(i.action for r in records for i in r.issues)
    by_rule = Counter(i.rule for r in records for i in r.issues)

    per_source: dict[str, dict] = defaultdict(lambda: {"records": 0, "clean": 0, "issues": Counter()})
    for r in records:
        s = per_source[r.values.get("source") or "Unknown"]
        s["records"] += 1
        s["clean"] += is_clean_on_arrival(r)
        s["issues"].update(i.rule for i in r.issues if i.action != "fixed")
    sources = {
        name: {"records": s["records"],
               "arrival_quality": round(100 * s["clean"] / s["records"], 1),
               "problems": dict(s["issues"].most_common())}
        for name, s in sorted(per_source.items())}

    review_items = sum(row["needs_person"] for row in problems)
    paired = {k for c in result.candidates for k in (c.key_a, c.key_b)}
    ready = sum(is_ready(p, rules) and p.key not in paired for p in props)
    return {
        "rules_fingerprint": result.rules_fingerprint,
        "records_in": len(records),
        "records_rejected": len(result.rejected),
        "properties": len(props),
        "properties_ready": ready,
        "ready_rate": round(100 * ready / len(props), 1) if props else 0.0,
        "arrival_quality": round(100 * sum(map(is_clean_on_arrival, records)) / len(records), 1)
        if records else 0.0,
        "review_items": review_items,
        "actions": dict(actions),
        "by_rule": dict(by_rule.most_common()),
        "problems": problems,
        "sources": sources,
        "date_orders": [
            {"separator": d.group[-1], "source": d.group[0] if len(d.group) > 1 else None,
             "order": d.order, "status": d.status,
             "day_first_evidence": d.day_first_evidence, "month_first_evidence": d.month_first_evidence}
            for d in sorted(result.date_decisions.values(), key=lambda d: [str(x) for x in d.group])],
    }
