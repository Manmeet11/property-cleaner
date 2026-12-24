"""What the import screen says, as plain data. Kept out of the UI code so
every number and sentence a manager sees is tested."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _n(count: int, one: str, many: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else (many or one + 's')}"


def upgrade(summary: dict) -> dict:
    """Reports saved by the first version used before/after counts. Show them
    in the current shape rather than failing; their 'fixed' split is approximate."""
    if not summary.get("problems") or "found" in summary["problems"][0]:
        return summary
    problems = [{"problem": p["problem"], "found": p["before"], "fixed": max(p["before"] - p["after"], 0),
                 "left": 0, "needs_person": p["after"]} for p in summary["problems"]]
    return {**summary, "problems": problems, "upgraded_from_old_format": True}


def headline(summary: dict) -> str:
    """'187 rows arrived from 5 sources and became 120 properties. ...'"""
    rows, props = summary["records_in"], summary["properties"]
    sources = len(summary["sources"])
    duplicates = next((p["found"] for p in upgrade(summary)["problems"] if p["problem"] == "Duplicate records"), 0)
    parts = [f"{_n(rows, 'row')} arrived from {_n(sources, 'source')} and became {_n(props, 'property', 'properties')}"
             + (f"; {duplicates:,} rows were duplicates of others." if duplicates else ".")]
    if summary["records_rejected"]:
        parts.append(f"{_n(summary['records_rejected'], 'row')} couldn't be matched to a house and "
                     f"{'was' if summary['records_rejected'] == 1 else 'were'} rejected.")
    needs = props - summary["properties_ready"]
    if needs:
        parts.append(f"{summary['properties_ready']:,} are ready to use; "
                     f"{_n(needs, 'property', 'properties')} need a decision.")
    elif props:
        parts.append("All of them are ready to use.")
    return " ".join(parts)


def fixes_table(summary: dict) -> list[dict]:
    """Per problem type, what happened to each one found."""
    return [{"Problem": p["problem"], "Found": p["found"], "Fixed automatically": p["fixed"],
             "Left empty or flagged": p["left"], "Needs a person": p["needs_person"]}
            for p in upgrade(summary)["problems"]]


FIXES_TABLE_NOTE = (
    "Fixed automatically: corrected, or replaced with a good value from another source. "
    "Left empty or flagged: unusable or missing, with nothing to decide (such as a missing bed count). "
    "Needs a person: review items this import opened, one per property and field.")


def quality(current: dict, imports: list[dict]) -> dict:
    """The one number to track: % of rows usable as sent, compared with the
    previous regular import. Reference imports are shown but not compared."""
    value = current["summary"]["arrival_quality"]
    previous = next((imp for imp in imports
                     if imp["kind"] == "regular" and imp["status"] == "applied" and imp["id"] < current["id"]),
                    None)
    out = {"value": value, "previous": None, "delta": None}
    if current["kind"] == "regular" and previous is not None:
        out["previous"] = previous["summary"]["arrival_quality"]
        out["delta"] = round(value - out["previous"], 1)
    return out


def quality_history(imports: list[dict], tz: str = "UTC") -> list[dict]:
    """Points for the trend chart, oldest first, regular imports only."""
    return [{"Imported": local_time(imp["imported_at"], tz).replace(tzinfo=None),
             "Usable as sent (%)": imp["summary"]["arrival_quality"]}
            for imp in sorted(imports, key=lambda i: i["id"])
            if imp["kind"] == "regular" and imp["status"] == "applied"]


def date_notes(summary: dict) -> list[str]:
    """How ambiguous dates like 05-04-2026 were read, in words."""
    notes = []
    for d in summary.get("date_orders", []):
        where = f"Dates written with '{d['separator']}'" + (f" from {d['source']}" if d.get("source") else "")
        if d["order"]:
            which = "day first" if d["order"] == "DMY" else "month first"
            n = d["day_first_evidence"] if d["order"] == "DMY" else d["month_first_evidence"]
            notes.append(f"{where} were read {which}: {n:,} of them can only be read that way, and none contradict it.")
        elif d["status"] == "conflict":
            notes.append(f"{where} disagree on day/month order, so unclear ones were sent for review.")
        else:
            notes.append(f"{where} give no clue to day/month order, so unclear ones were sent for review.")
    return notes


def source_trends(current: dict, earlier: list[dict]) -> list[dict]:
    """Each source's arrival quality in this import, compared with its most
    recent earlier regular import. `earlier` is newest first."""
    rows = []
    for name, s in current["summary"]["sources"].items():
        previous = next((imp["summary"]["sources"][name] for imp in earlier
                         if imp["kind"] == "regular" and imp["status"] == "applied"
                         and imp["id"] < current["id"] and name in imp["summary"]["sources"]), None)
        now = s["arrival_quality"]
        if previous is None:
            trend = "First import from this source"
        else:
            delta = round(now - previous["arrival_quality"], 1)
            trend = ("No change" if abs(delta) < 0.5 else
                     f"{'Better' if delta > 0 else 'Worse'} by {abs(delta):g} points (was {previous['arrival_quality']:g}%)")
        top = ", ".join(f"{_rule_label(rule)} ({n})" for rule, n in list(s["problems"].items())[:3])
        rows.append({"Source": name, "Rows": s["records"], "Usable as sent": f"{now:g}%",
                     "Compared with last time": trend, "Main problems": top or "None"})
    return sorted(rows, key=lambda r: float(r["Usable as sent"].rstrip("%")))


RULE_LABELS = {
    "zip.truncated": "ZIP missing a digit", "zip.state_mismatch": "ZIP doesn't match state",
    "zip.short_unresolved": "ZIP too short", "zip.unparseable": "ZIP unreadable",
    "zip.short_no_state": "ZIP too short, no state",
    "bounds.too_low": "value too low", "bounds.too_high": "value too high",
    "bounds.placeholder": "placeholder value", "ratio.culprit": "number out of line",
    "ratio.unresolved": "numbers don't agree", "date.future": "date in the future",
    "date.ambiguous": "unclear date", "date.invalid": "impossible date", "date.unrecognized": "unreadable date",
    "number.unparseable": "unreadable number", "source.unknown": "unknown source name",
    "property_type.unknown": "unknown property type", "status.unknown": "unknown status",
    "state.unknown": "unknown state", "record.unidentifiable": "no usable address",
}


def _rule_label(rule: str) -> str:
    return RULE_LABELS.get(rule, rule)


def local_time(when: datetime, tz: str = "UTC") -> datetime:
    """Stored times are UTC (SQLite returns them without a zone; Postgres with one)."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    try:
        zone = ZoneInfo(tz or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
    return when.astimezone(zone)


def format_time(when: datetime, tz: str = "UTC") -> str:
    local = local_time(when, tz)
    return f"{local:%b} {local.day}, {local:%H:%M}"


def import_label(imp: dict[str, Any], tz: str = "UTC") -> str:
    kind = " (reference)" if imp["kind"] == "reference" else ""
    return f"#{imp['id']}  {imp['filename']}{kind}, {format_time(imp['imported_at'], tz)}"


EXPORT_FIRST_COLUMNS = ["property_key", "status", "sources"]


def export_columns(rows: list[dict]) -> list[str]:
    seen = list(dict.fromkeys(c for r in rows for c in r))
    return EXPORT_FIRST_COLUMNS + [c for c in seen if c not in EXPORT_FIRST_COLUMNS]


def to_csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=export_columns(rows), extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def _who(actor: str) -> str:
    if actor.startswith("rules:"):
        return f"Rules ({actor.removeprefix('rules:')})"
    return actor.removeprefix("user:")


def _value(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, dict):
        return f"{len(v)} values" if len(v) > 3 else ", ".join(f"{k}: {x}" for k, x in v.items())
    return str(v)


def history_rows(events: list[dict], tz: str = "UTC") -> list[dict]:
    """A property's audit trail as a table, newest first: who or what changed
    what, from what, to what, and why."""
    return [{"When": format_time(e["at"], tz), "Who": _who(e["actor"]),
             "What": (e["action"] or "").replace("_", " ").capitalize(),
             "Field": e["field"] or "", "From": _value(e["before"]), "To": _value(e["after"]),
             "Why": e["reason"] or "", "Rule": e["rule"] or "",
             "Record": e["entity_id"] if e["entity"] == "record" else ""}
            for e in reversed(events)]
