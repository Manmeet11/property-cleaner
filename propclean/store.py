"""Storage: apply an import to the database, and read things back.

An import is written in ONE transaction: the import row, every raw record,
every property change, the review items and every audit event. If anything
fails, nothing is written. That, plus refusing unreadable files and repeated
files before the transaction starts, is how a bad import is kept from
corrupting good data.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable

from sqlalchemy import Engine, and_, bindparam, delete, insert, or_, select, update
from sqlalchemy.engine import Connection

from . import db
from .db import (audit_events, decisions, distinct_pairs, imports, key_links, properties, records, review_items,
                 rule_activations, rule_versions, utcnow)
from .dedupe import Property, group_records, merge_property
from .normalize import NormalizedRecord
from .normalize import Issue
from .pipeline import ImportResult, run_import, summarize
from .rules import Rules
from .schema import SchemaError, map_columns, read_csv, to_canonical_rows
from .validate import HistoryBaseline

DATE_FIELDS = {"listed_date"}
# Review items that are about a missing value: an import that supplies the value settles them.
SETTLED_BY_A_VALUE = {"merge.missing", "merge.conflict"}


class ImportRefused(Exception):
    """The file was not imported. The message is shown to the user; nothing was saved."""


class ReviewConflict(Exception):
    """The review item was already resolved (or no longer exists). Nothing was changed."""


DECISION_STATUS = {"approve": "approved", "reject": "rejected", "edit": "edited"}


# ---------------------------------------------------------------------------
# JSON in and out
# ---------------------------------------------------------------------------


def to_json(x: Any) -> Any:
    if isinstance(x, date):
        return x.isoformat()
    if isinstance(x, float) and math.isnan(x):
        return None
    if isinstance(x, dict):
        return {str(k): to_json(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set, frozenset)):
        return [to_json(v) for v in x]
    return x


def from_json_values(values: dict) -> dict:
    """Stored values back to Python types (dates are stored as YYYY-MM-DD)."""
    out = dict(values)
    for f in DATE_FIELDS:
        if isinstance(out.get(f), str):
            out[f] = date.fromisoformat(out[f])
    return out


def _freeze(value: Any) -> str:
    """A hashable stand-in for a JSON value, for 'have we asked this before?'."""
    import json
    return json.dumps(value, sort_keys=True, default=str)


def _event(actor: str, import_id: int | None, entity: str, entity_id: str, issue: Issue | None = None,
           **kw) -> dict:
    row = {"at": utcnow(), "actor": actor, "import_id": import_id, "entity": entity, "entity_id": entity_id,
           "field": None, "rule": None, "action": None, "before": None, "after": None, "reason": None}
    if issue is not None:
        row.update(field=issue.field, rule=issue.rule, action=issue.action, before=to_json(issue.before),
                   after=to_json(issue.after), reason=issue.reason)
    row.update({k: to_json(v) if k in ("before", "after") else v for k, v in kw.items()})
    return row


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


@dataclass
class ImportOutcome:
    import_id: int
    summary: dict
    properties_created: int
    properties_updated: int
    review_opened: int
    review_settled: int


@dataclass
class _State:
    rows: dict[str, dict]                          # property key -> stored row
    existing: dict[str, dict]
    decisions: dict[str, dict]
    key_links: dict[str, str]
    known_distinct: set[frozenset]
    history: HistoryBaseline
    others: list[Property] = field(default_factory=list)


class Store:
    def __init__(self, engine: Engine):
        self.engine = engine

    @classmethod
    def from_url(cls, url: str | None = None, *, create: bool = False) -> "Store":
        store = cls(db.make_engine(url))
        if create:
            db.init_db(store.engine)
        return store

    # -- writing an import -----------------------------------------------------

    def apply_import(self, content: bytes, filename: str, rules: Rules, *, today: date, actor: str,
                     kind: str = "regular", default_source: str | None = None,
                     allow_repeat: bool = False) -> ImportOutcome:
        """Import one file. Raises ImportRefused (nothing saved) if the file
        can't be imported."""
        try:
            headers, rows = read_csv(content)
        except SchemaError as exc:
            raise ImportRefused(str(exc)) from None
        mapping = map_columns(headers, rules)
        if not mapping.ok:
            raise ImportRefused(" ".join(mapping.problems()))
        if not rows:
            raise ImportRefused("The file has a header row but no data.")
        sha = hashlib.sha256(content).hexdigest()

        with self.engine.begin() as conn:
            if not allow_repeat:
                earlier = conn.execute(select(imports.c.id, imports.c.imported_at).where(
                    imports.c.file_sha256 == sha, imports.c.status == "applied")).first()
                if earlier:
                    raise ImportRefused(f"This exact file was already imported (import #{earlier.id}, "
                                        f"{earlier.imported_at:%Y-%m-%d %H:%M}).")
            self._ensure_rules(conn, rules, actor)
            state = self._load_state(conn, rules)
            result = run_import(to_canonical_rows(rows, mapping), rules, today=today,
                                default_source=default_source, history=state.history,
                                existing=state.existing,
                                key_links=state.key_links, known_distinct=state.known_distinct,
                                other_properties=state.others)
            summary = summarize(result, rules)
            import_id = conn.execute(insert(imports).values(
                filename=filename, file_sha256=sha, kind=kind, default_source=default_source,
                rules_fingerprint=rules.fingerprint, status="applied",
                columns={"mapped": mapping.mapping, "ignored": mapping.unknown},
                summary=summary, imported_at=utcnow(), imported_by=actor)).inserted_primary_key[0]
            return self._write(conn, import_id, rows, result, state, rules, summary)

    def _write(self, conn: Connection, import_id: int, raw_rows: list[dict], result: ImportResult,
               state: _State, rules: Rules, summary: dict) -> ImportOutcome:
        system = f"rules:{rules.fingerprint}"
        events: list[dict] = []

        # 1. Records: raw as received, plus normalized values, plus their history.
        groups = group_records(result.records, state.key_links)
        key_of = {id(r): k for k, recs in groups.items() for r in recs}
        record_rows, rows_by_key = [], {}
        for n, (raw, rec) in enumerate(zip(raw_rows, result.records), start=1):
            rid = f"{import_id}:{n}"
            key = key_of.get(id(rec))
            rows_by_key.setdefault(key, []).append(rid)
            record_rows.append({
                "id": rid, "import_id": import_id, "row_number": n,
                "source_record_id": rec.values.get("record_id") or rec.values.get("id"),
                "source": rec.values.get("source"), "raw": raw, "data": to_json(rec.values),
                "match_key": rec.match_key, "property_key": key, "rejected": rec.rejected})
            events += [_event(system, import_id, "record", rid, i) for i in rec.issues]
        conn.execute(insert(records), record_rows)

        # 2. Properties: create or update, logging every value that changes.
        created = updated = 0
        new_values: dict[str, dict] = {}
        to_insert, to_update = [], []
        for prop in result.properties:
            values = to_json(prop.values)
            new_values[prop.key] = values
            old = state.rows.get(prop.key)
            reason_for = {i.field: i for i in prop.issues if i.rule.startswith(("merge.", "review."))}
            if old is None:
                created += 1
                to_insert.append(dict(
                    key=prop.key, data=values, field_sources=prop.field_sources, sources=prop.sources,
                    record_ids=rows_by_key.get(prop.key, []), status="ready",
                    city=values.get("city"), state=values.get("state"),
                    first_import_id=import_id, last_import_id=import_id, updated_at=utcnow()))
                events.append(_event(system, import_id, "property", prop.key, rule="property.created",
                                     action="created", after=values,
                                     reason=f"New property from {', '.join(prop.sources)}."))
            else:
                updated += 1
                field_sources = {**old["field_sources"],
                                 **{f: s for f, s in prop.field_sources.items() if s != ["approved"]}}
                to_update.append(dict(
                    b_key=prop.key, b_data=values, b_field_sources=field_sources,
                    b_sources=sorted(set(old["sources"]) | set(prop.sources)),
                    b_record_ids=[*old["record_ids"], *rows_by_key.get(prop.key, [])],
                    b_last_import_id=import_id, b_updated_at=utcnow()))
                for f, v in values.items():
                    if old["data"].get(f) != v:
                        why = reason_for.get(f)
                        events.append(_event(system, import_id, "property", prop.key, field=f,
                                             rule=why.rule if why else "merge.value", action="changed",
                                             before=old["data"].get(f), after=v,
                                             reason=why.reason if why else
                                             f"Supplied by {', '.join(prop.field_sources.get(f, []))}."))
            events += [_event(system, import_id, "property", prop.key, i) for i in prop.issues
                       if i.rule.startswith(("merge.", "history.", "review."))]

        if to_insert:
            conn.execute(insert(properties), to_insert)
        if to_update:
            conn.execute(update(properties).where(properties.c.key == bindparam("b_key")).values(
                data=bindparam("b_data"), field_sources=bindparam("b_field_sources"),
                sources=bindparam("b_sources"), record_ids=bindparam("b_record_ids"),
                last_import_id=bindparam("b_last_import_id"), updated_at=bindparam("b_updated_at")),
                to_update)

        # 3. Review items: settle, keep or replace open ones; open new ones.
        opened, settled = self._update_review_items(conn, import_id, result, new_values, system, events)

        # 4. Status of every property this import touched.
        touched = set(new_values) | {k for c in result.candidates for k in (c.key_a, c.key_b)}
        self._refresh_status(conn, touched, rules)

        if events:
            conn.execute(insert(audit_events), events)
        return ImportOutcome(import_id, summary, created, updated, opened, settled)

    def _update_review_items(self, conn: Connection, import_id: int, result: ImportResult,
                             new_values: dict[str, dict], actor: str, events: list[dict]) -> tuple[int, int]:
        excluded = {p.key for p in result.properties} & set(self._excluded_keys(conn))
        new_by_key = {p.key: [i for i in p.issues if i.review] for p in result.properties if p.key not in excluded}
        answered = {(r.property_key, r.field, r.rule, _freeze(r.after)) for r in conn.execute(
            select(review_items.c.property_key, review_items.c.field, review_items.c.rule, review_items.c.after)
            .where(review_items.c.status.in_(list(DECISION_STATUS.values())),
                   review_items.c.property_key.in_(list(new_by_key) or [""])))}
        open_rows = conn.execute(select(review_items).where(
            review_items.c.status == "open", review_items.c.kind == "field",
            review_items.c.property_key.in_(list(new_by_key)))).mappings().all() if new_by_key else []

        skip: set[tuple] = set()           # (key, field, rule) of new issues already covered
        settled_rows = []
        for o in open_rows:
            key, f = o["property_key"], o["field"]
            same_field = [n for n in new_by_key[key] if n.field == f]
            value_now = new_values[key].get(f)
            if (o["action"] == "cleared" or o["rule"] in SETTLED_BY_A_VALUE) and value_now is not None:
                status, why = "resolved_by_import", f"Import #{import_id} supplied a value ({value_now})."
            elif any(n.rule == o["rule"] for n in same_field) or not [n for n in same_field
                                                                     if n.rule != "merge.missing"]:
                skip |= {(key, f, o["rule"]), (key, f, "merge.missing")}   # still open; don't duplicate
                continue
            else:
                status, why = "superseded", f"Replaced by a newer finding in import #{import_id}."
            settled_rows.append({"b_id": o["id"], "b_status": status, "b_at": utcnow(), "b_by": actor})
            events.append(_event(actor, import_id, "review_item", str(o["id"]), field=f, rule=o["rule"],
                                 action=status, reason=why))

        if settled_rows:
            conn.execute(update(review_items).where(review_items.c.id == bindparam("b_id")).values(
                status=bindparam("b_status"), resolved_at=bindparam("b_at"), resolved_by=bindparam("b_by")),
                settled_rows)

        new_rows = []
        for key, issues in new_by_key.items():
            for i in issues:
                if (key, i.field, i.rule) in skip or (key, i.field, i.rule, _freeze(to_json(i.after))) in answered:
                    continue            # still open, or a person already answered this exact question
                new_rows.append({"kind": "field", "property_key": key, "other_key": None, "field": i.field,
                                 "rule": i.rule, "action": i.action, "before": to_json(i.before),
                                 "after": to_json(i.after), "reason": i.reason, "detail": to_json(i.detail),
                                 "status": "open", "import_id": import_id, "created_at": utcnow()})

        known_pairs = {frozenset((r.property_key, r.other_key)) for r in conn.execute(
            select(review_items.c.property_key, review_items.c.other_key).where(
                review_items.c.kind == "possible_duplicate"))}
        for c in result.candidates:
            if frozenset((c.key_a, c.key_b)) in known_pairs or {c.key_a, c.key_b} & excluded:
                continue
            new_rows.append({"kind": "possible_duplicate", "property_key": c.key_a, "other_key": c.key_b,
                             "field": None, "rule": "duplicate.possible", "action": "flagged", "before": None,
                             "after": None, "reason": c.reason, "detail": to_json(c.evidence),
                             "status": "open", "import_id": import_id, "created_at": utcnow()})
        if new_rows:
            conn.execute(insert(review_items), new_rows)
        return len(new_rows), len(settled_rows)

    def _refresh_status(self, conn: Connection, keys: Iterable[str], rules: Rules) -> None:
        keys = list(keys)
        if not keys:
            return
        critical = (rules.raw.get("merge") or {}).get("critical_fields") or []
        open_keys = set()
        for r in conn.execute(select(review_items.c.property_key, review_items.c.other_key).where(
                review_items.c.status == "open",
                or_(review_items.c.property_key.in_(keys), review_items.c.other_key.in_(keys)))):
            open_keys |= {r.property_key, r.other_key}
        by_status: dict[str, list[str]] = {"ready": [], "needs_review": []}
        for row in conn.execute(select(properties.c.key, properties.c.data).where(
                properties.c.key.in_(keys), properties.c.status != "excluded")).mappings():
            missing = any(row["data"].get(f) is None for f in critical)
            by_status["needs_review" if row["key"] in open_keys or missing else "ready"].append(row["key"])
        for status, status_keys in by_status.items():
            if status_keys:
                conn.execute(update(properties).where(properties.c.key.in_(status_keys)).values(status=status))

    def _ensure_rules(self, conn: Connection, rules: Rules, actor: str) -> None:
        if conn.execute(select(rule_versions.c.fingerprint).where(
                rule_versions.c.fingerprint == rules.fingerprint)).first() is None:
            conn.execute(insert(rule_versions).values(fingerprint=rules.fingerprint, rules=to_json(rules.raw),
                                                      created_at=utcnow(), created_by=actor))

    def _load_state(self, conn: Connection, rules: Rules) -> _State:
        rows = {r["key"]: dict(r) for r in conn.execute(select(properties)).mappings()}
        existing = {k: from_json_values(r["data"]) for k, r in rows.items()}
        decided: dict[str, dict] = {}
        for d in conn.execute(select(decisions).order_by(decisions.c.decided_at, decisions.c.id)).mappings():
            value = from_json_values({d["field"]: d["value"]})[d["field"]]
            decided.setdefault(d["property_key"], {})[d["field"]] = value
        links = {r.key: r.target_key for r in conn.execute(select(key_links))}
        pairs = {frozenset((r.key_a, r.key_b)) for r in conn.execute(select(distinct_pairs))}
        history = HistoryBaseline.from_properties(
            [existing[k] for k, r in rows.items() if r["status"] == "ready"], rules)
        others = [Property(key=k, values=existing[k], record_ids=[], sources=r["sources"], field_sources={})
                  for k, r in rows.items()]
        return _State(rows, existing, decided, links, pairs, history, others)

    # -- reading -------------------------------------------------------------

    def imports(self) -> list[dict]:
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(select(imports).order_by(imports.c.id.desc())).mappings()]

    def properties(self, status: str | None = None) -> list[dict]:
        q = select(properties).order_by(properties.c.key)
        if status:
            q = q.where(properties.c.status == status)
        with self.engine.connect() as conn:
            return [{**dict(r), "data": from_json_values(r["data"])} for r in conn.execute(q).mappings()]

    def property(self, key: str) -> dict | None:
        with self.engine.connect() as conn:
            r = conn.execute(select(properties).where(properties.c.key == key)).mappings().first()
        return {**dict(r), "data": from_json_values(r["data"])} if r else None

    def review_items(self, status: str = "open", kind: str | None = None) -> list[dict]:
        q = select(review_items).where(review_items.c.status == status).order_by(review_items.c.id)
        if kind:
            q = q.where(review_items.c.kind == kind)
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(q).mappings()]

    def records_for(self, key: str) -> list[dict]:
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(select(records).where(
                records.c.property_key == key).order_by(records.c.import_id, records.c.row_number)).mappings()]

    def history(self, key: str) -> list[dict]:
        """Everything that ever happened to a property and its records, oldest first."""
        with self.engine.connect() as conn:
            keys = [key, *(r.key for r in conn.execute(select(key_links.c.key).where(key_links.c.target_key == key)))]
            record_ids = [r.id for r in conn.execute(select(records.c.id).where(records.c.property_key == key))]
            item_ids = [str(r.id) for r in conn.execute(select(review_items.c.id).where(
                or_(review_items.c.property_key == key, review_items.c.other_key == key)))]
            q = select(audit_events).where(or_(
                and_(audit_events.c.entity == "property", audit_events.c.entity_id.in_(keys)),
                and_(audit_events.c.entity == "record", audit_events.c.entity_id.in_(record_ids or [""])),
                and_(audit_events.c.entity == "review_item", audit_events.c.entity_id.in_(item_ids or [""])),
            )).order_by(audit_events.c.at, audit_events.c.id)
            return [dict(r) for r in conn.execute(q).mappings()]

    def track_record(self, field: str) -> dict[str, tuple[int, int]]:
        """Each source's record on one field: how often its value matched the
        final value when sources disagreed. Learns from majority outcomes and
        from reviewers' decisions alike. Excluded properties don't count."""
        from .review import track_record
        with self.engine.connect() as conn:
            finals = {r.key: r.data.get(field) for r in conn.execute(
                select(properties.c.key, properties.c.data).where(properties.c.status != "excluded"))}
            supplied: dict[str, list] = {}
            for r in conn.execute(select(records.c.property_key, records.c.source, records.c.data).where(
                    records.c.property_key.is_not(None))):
                supplied.setdefault(r.property_key, []).append((r.source, r.data.get(field)))
        return track_record(supplied, finals)

    def export_rows(self, status: str | None = None) -> list[dict]:
        """Flat rows for CSV export: the golden values plus status and sources."""
        out = []
        for p in self.properties(status):
            row = {k: to_json(v) for k, v in p["data"].items()}
            row.update(status=p["status"], sources="; ".join(p["sources"]), property_key=p["key"])
            out.append(row)
        return out

    # -- review actions ------------------------------------------------------

    def review_item(self, item_id: int) -> dict | None:
        with self.engine.connect() as conn:
            r = conn.execute(select(review_items).where(review_items.c.id == item_id)).mappings().first()
        return dict(r) if r else None

    def _open_item(self, conn: Connection, item_id: int) -> dict:
        item = conn.execute(select(review_items).where(review_items.c.id == item_id)
                            .with_for_update()).mappings().first()
        if item is None:
            raise ReviewConflict("This review item no longer exists.")
        if item["status"] != "open":
            who = (item["resolved_by"] or "the system").removeprefix("user:")
            raise ReviewConflict(f"Already resolved ({item['status'].replace('_', ' ')}) by {who}. "
                                 "Nothing was changed.")
        return dict(item)

    def _close_item(self, conn: Connection, item: dict, status: str, actor: str, resolution: dict,
                    reason: str) -> dict:
        conn.execute(update(review_items).where(review_items.c.id == item["id"]).values(
            status=status, resolved_at=utcnow(), resolved_by=actor, resolution=to_json(resolution)))
        return _event(actor, None, "review_item", str(item["id"]), field=item["field"], rule=item["rule"],
                      action=status, after=resolution, reason=reason)

    def resolve_field_item(self, item_id: int, decision: str, value: Any, *, actor: str, rules: Rules,
                           note: str | None = None) -> None:
        """Apply a reviewer's choice to one field item. The value becomes the
        property's approved value; later imports can't silently overwrite it."""
        if decision not in DECISION_STATUS:
            raise ValueError(f"Unknown decision '{decision}'.")
        critical = set((rules.raw.get("merge") or {}).get("critical_fields") or [])
        with self.engine.begin() as conn:
            item = self._open_item(conn, item_id)
            if item["kind"] != "field":
                raise ValueError("Use resolve_duplicate for possible duplicates.")
            f, key = item["field"], item["property_key"]
            if value is None and f in critical:
                raise ValueError(f"{f} is needed for the property to be ready; exclude the property instead.")
            prop = conn.execute(select(properties).where(properties.c.key == key).with_for_update()).mappings().one()
            old = prop["data"].get(f)
            new = to_json(value)
            events = []
            if old != new:
                conn.execute(update(properties).where(properties.c.key == key).values(
                    data={**prop["data"], f: new}, field_sources={**prop["field_sources"], f: ["reviewer"]},
                    updated_at=utcnow()))
                events.append(_event(actor, None, "property", key, field=f, rule="review.decided", action="changed",
                                     before=old, after=new, reason=note or f"Review decision ({decision})."))
            conn.execute(insert(decisions).values(property_key=key, field=f, value=new, review_item_id=item_id,
                                                  decided_at=utcnow(), decided_by=actor, note=note))
            events.append(self._close_item(conn, item, DECISION_STATUS[decision], actor,
                                           {"decision": decision, "value": new, "note": note},
                                           note or f"Reviewer chose to {decision}."))
            for other in conn.execute(select(review_items).where(
                    review_items.c.status == "open", review_items.c.property_key == key,
                    review_items.c.field == f, review_items.c.id != item_id)).mappings():
                events.append(self._close_item(conn, dict(other), "superseded", actor, {"by_item": item_id},
                                               f"Answered by the decision on review item #{item_id}."))
            self._refresh_status(conn, [key], rules)
            conn.execute(insert(audit_events), events)

    def exclude_property(self, key: str, *, actor: str, reason: str) -> None:
        """Keep a property out of the clean data. Its open items are closed;
        including it again reopens them."""
        with self.engine.begin() as conn:
            prop = conn.execute(select(properties.c.status).where(properties.c.key == key)).first()
            if prop is None or prop.status == "excluded":
                raise ReviewConflict("That property is already excluded or no longer exists.")
            conn.execute(update(properties).where(properties.c.key == key).values(status="excluded",
                                                                                updated_at=utcnow()))
            events = [_event(actor, None, "property", key, rule="property.excluded", action="excluded",
                             before=prop.status, after="excluded", reason=reason)]
            for item in conn.execute(select(review_items).where(
                    review_items.c.status == "open",
                    or_(review_items.c.property_key == key, review_items.c.other_key == key))).mappings():
                events.append(self._close_item(conn, dict(item), "excluded", actor, {"reason": reason},
                                               "Closed because the property was excluded."))
            conn.execute(insert(audit_events), events)

    def include_property(self, key: str, *, actor: str, rules: Rules) -> None:
        with self.engine.begin() as conn:
            prop = conn.execute(select(properties.c.status).where(properties.c.key == key)).first()
            if prop is None or prop.status != "excluded":
                raise ReviewConflict("That property isn't excluded.")
            reopened = conn.execute(update(review_items).where(
                review_items.c.status == "excluded",
                or_(review_items.c.property_key == key, review_items.c.other_key == key)).values(
                status="open", resolved_at=None, resolved_by=None, resolution=None)).rowcount
            conn.execute(update(properties).where(properties.c.key == key).values(status="needs_review"))
            self._refresh_status(conn, [key], rules)
            conn.execute(insert(audit_events), [_event(
                actor, None, "property", key, rule="property.included", action="included",
                before="excluded", reason=f"Included again; {reopened} review item(s) reopened.")])

    def resolve_duplicate(self, item_id: int, *, same: bool, actor: str, rules: Rules,
                          keep: str | None = None) -> None:
        """'Different houses' is remembered. 'Same house' links the two keys,
        moves the records to the kept property and re-merges them; the kept
        property's values win, and any differing value becomes a proposed change."""
        with self.engine.begin() as conn:
            item = self._open_item(conn, item_id)
            a, b = item["property_key"], item["other_key"]
            if not same:
                conn.execute(insert(distinct_pairs).values(key_a=min(a, b), key_b=max(a, b),
                                                           decided_at=utcnow(), decided_by=actor))
                conn.execute(insert(audit_events), [self._close_item(
                    conn, item, "rejected", actor, {"decision": "different"}, "Reviewer: different houses.")])
                self._refresh_status(conn, [a, b], rules)
                return

            keep = keep or a
            if keep not in (a, b):
                raise ValueError("keep must be one of the two properties.")
            drop = b if keep == a else a
            rows = {r["key"]: dict(r) for r in conn.execute(select(properties).where(
                properties.c.key.in_([keep, drop])).with_for_update()).mappings()}
            if len(rows) != 2:
                raise ReviewConflict("One of these properties no longer exists.")
            kept_row, dropped_row = rows[keep], rows[drop]

            conn.execute(insert(key_links).values(key=drop, target_key=keep, decided_at=utcnow(), decided_by=actor))
            conn.execute(update(key_links).where(key_links.c.target_key == drop).values(target_key=keep))
            conn.execute(update(records).where(records.c.property_key == drop).values(property_key=keep))

            recs = [NormalizedRecord(r["raw"], from_json_values(r["data"]), [], r["match_key"], r["rejected"])
                    for r in conn.execute(select(records).where(records.c.property_key == keep)
                                          .order_by(records.c.import_id, records.c.row_number)).mappings()]
            merged = merge_property(keep, recs, rules, existing=from_json_values(kept_row["data"]))
            values = to_json(merged.values)
            conn.execute(update(properties).where(properties.c.key == keep).values(
                data=values,
                field_sources={**dropped_row["field_sources"], **kept_row["field_sources"],
                               **{f: s for f, s in merged.field_sources.items() if s != ["approved"]}},
                sources=sorted(set(kept_row["sources"]) | set(dropped_row["sources"])),
                record_ids=[*kept_row["record_ids"], *dropped_row["record_ids"]], updated_at=utcnow()))
            conn.execute(delete(properties).where(properties.c.key == drop))

            events = [_event(actor, None, "property", drop, rule="property.merged", action="merged_into",
                             before=dropped_row["data"], after=keep,
                             reason=f"Reviewer: same house as {kept_row['data'].get('address')}."),
                      _event(actor, None, "property", keep, rule="property.merged", action="merged",
                             before=drop, after=values,
                             reason=f"Merged in {dropped_row['data'].get('address')} (same house).")]
            for f, v in values.items():
                if kept_row["data"].get(f) != v:
                    events.append(_event(actor, None, "property", keep, field=f, rule="property.merged",
                                         action="changed", before=kept_row["data"].get(f), after=v,
                                         reason="Filled from the merged property."))
            events.append(self._close_item(conn, item, "approved", actor, {"decision": "same", "keep": keep},
                                           "Reviewer: same house."))
            for other in conn.execute(select(review_items).where(
                    review_items.c.status == "open", review_items.c.id != item_id,
                    or_(review_items.c.property_key == drop, review_items.c.other_key == drop))).mappings():
                events.append(self._close_item(conn, dict(other), "superseded", actor, {"merged_into": keep},
                                               "The property was merged into another."))
            # Every value the merged house had that differs from the kept one is asked about.
            from .dedupe import _show
            merged_issues = [i for i in merged.issues if i.review]
            for f, theirs in from_json_values(dropped_row["data"]).items():
                ours = merged.values.get(f)
                if f in ("address", "city", "state") or theirs is None or ours is None or theirs == ours \
                        or any(i.field == f and i.rule == "merge.proposed_change" for i in merged_issues):
                    continue
                merged_issues.append(Issue(
                    f, "merge.proposed_change", "flagged", _show(f, ours), _show(f, theirs),
                    f"The merged house ({dropped_row['data'].get('address')}) had {_show(f, theirs)}; "
                    f"kept {_show(f, ours)} from the house you chose to keep.", review=True,
                    detail={"old": ours, "new": theirs, "sources": dropped_row["sources"]}))
            open_now = {(r.field, r.rule) for r in conn.execute(select(review_items.c.field, review_items.c.rule)
                        .where(review_items.c.status == "open", review_items.c.property_key == keep))}
            new_items = [{"kind": "field", "property_key": keep, "other_key": None, "field": i.field, "rule": i.rule,
                          "action": i.action, "before": to_json(i.before), "after": to_json(i.after),
                          "reason": i.reason, "detail": to_json(i.detail), "status": "open", "import_id": None,
                          "created_at": utcnow()}
                         for i in merged_issues if (i.field, i.rule) not in open_now]
            if new_items:
                conn.execute(insert(review_items), new_items)
            self._refresh_status(conn, [keep], rules)
            conn.execute(insert(audit_events), events)

    def _excluded_keys(self, conn: Connection) -> list[str]:
        return [r.key for r in conn.execute(select(properties.c.key).where(properties.c.status == "excluded"))]

    # -- rules ---------------------------------------------------------------

    def active_rules(self, default: Rules) -> Rules:
        """The rules in force: the latest saved from the Rules page, else the defaults (rules.yaml)."""
        with self.engine.connect() as conn:
            row = conn.execute(select(rule_versions.c.rules).join(
                rule_activations, rule_activations.c.fingerprint == rule_versions.c.fingerprint)
                .order_by(rule_activations.c.id.desc()).limit(1)).first()
        return Rules.from_dict(row.rules) if row else default

    def save_rules(self, rules: Rules, *, actor: str, note: str, previous: Rules) -> None:
        """Make these rules the ones in force. Every version is kept, so any can be restored."""
        if not note.strip():
            raise ValueError("Say why the rules are changing; it's kept with this version.")
        with self.engine.begin() as conn:
            self._ensure_rules(conn, previous, actor)
            self._ensure_rules(conn, rules, actor)
            conn.execute(insert(rule_activations).values(fingerprint=rules.fingerprint, activated_at=utcnow(),
                                                         activated_by=actor, note=note.strip()))
            conn.execute(insert(audit_events), [_event(actor, None, "rules", rules.fingerprint, rule="rules.changed",
                                                       action="activated", before=previous.fingerprint,
                                                       after=rules.fingerprint, reason=note.strip())])

    def rule_history(self) -> list[dict]:
        """Every time rules were put in force, newest first, with the rules themselves."""
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(
                select(rule_activations, rule_versions.c.rules).join(
                    rule_versions, rule_versions.c.fingerprint == rule_activations.c.fingerprint)
                .order_by(rule_activations.c.id.desc())).mappings()]

    def import_rows(self, import_id: int) -> list[dict]:
        """An import's rows as standard fields, for previewing rule changes."""
        with self.engine.connect() as conn:
            mapped = conn.execute(select(imports.c.columns).where(imports.c.id == import_id)).scalar_one()["mapped"]
            raw = [r.raw for r in conn.execute(select(records.c.raw).where(records.c.import_id == import_id)
                                               .order_by(records.c.row_number))]
        return [{mapped[h]: v for h, v in row.items() if h in mapped} for row in raw]
