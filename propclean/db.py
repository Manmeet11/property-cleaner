"""Database schema and connection.

One schema for both Postgres (Neon, production) and SQLite (tests). JSON
columns become JSONB on Postgres. Run `python -m propclean.db init` once to
create the tables; it's safe to run again.

What is never changed after it's written:
  imports, records, audit_events, rule_versions, rule_activations
What changes, always with an audit event:
  properties, review_items, decisions, key_links, distinct_pairs
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table,
                        Text, create_engine)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine, make_url

Json = JSON().with_variant(JSONB(), "postgresql")
metadata = MetaData()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ts(name: str, **kw) -> Column:
    return Column(name, DateTime(timezone=True), default=utcnow, **kw)


rule_versions = Table(
    "rule_versions", metadata,
    Column("fingerprint", String(32), primary_key=True),
    Column("rules", Json, nullable=False),
    _ts("created_at", nullable=False),
    Column("created_by", String(200), nullable=False),
)

rule_activations = Table(                              # which rules are in force, and since when
    "rule_activations", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("fingerprint", String(32), ForeignKey("rule_versions.fingerprint"), nullable=False),
    _ts("activated_at", nullable=False),
    Column("activated_by", String(200), nullable=False),
    Column("note", Text, nullable=False),
)

imports = Table(
    "imports", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("filename", String(500), nullable=False),
    Column("file_sha256", String(64), nullable=False, index=True),
    Column("kind", String(20), nullable=False, default="regular"),   # regular | reference
    Column("default_source", String(200)),
    Column("rules_fingerprint", String(32), ForeignKey("rule_versions.fingerprint"), nullable=False),
    Column("status", String(20), nullable=False, default="applied"),  # applied | rolled_back
    Column("columns", Json, nullable=False),          # how headers were mapped
    Column("summary", Json, nullable=False),          # the import report
    _ts("imported_at", nullable=False),
    Column("imported_by", String(200), nullable=False),
)

records = Table(
    "records", metadata,
    Column("id", String(40), primary_key=True),       # "<import id>:<row number>"
    Column("import_id", Integer, ForeignKey("imports.id"), nullable=False, index=True),
    Column("row_number", Integer, nullable=False),
    Column("source_record_id", String(200)),          # the source's own id, for reference only
    Column("source", String(200)),
    Column("raw", Json, nullable=False),              # exactly as received, original headers
    Column("data", Json, nullable=False),             # values after normalization and validation
    Column("match_key", Text),
    Column("property_key", Text, index=True),         # after confirmed links
    Column("rejected", Text),
)

properties = Table(
    "properties", metadata,
    Column("key", Text, primary_key=True),
    Column("data", Json, nullable=False),             # the golden values
    Column("field_sources", Json, nullable=False),
    Column("sources", Json, nullable=False),
    Column("record_ids", Json, nullable=False),       # records.id values
    Column("status", String(20), nullable=False),     # ready | needs_review | excluded
    Column("city", String(200), index=True),
    Column("state", String(10), index=True),
    Column("first_import_id", Integer, ForeignKey("imports.id"), nullable=False),
    Column("last_import_id", Integer, ForeignKey("imports.id"), nullable=False),
    _ts("updated_at", nullable=False),
)

review_items = Table(
    "review_items", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String(30), nullable=False),       # field | possible_duplicate
    Column("property_key", Text, nullable=False, index=True),
    Column("other_key", Text),                        # possible_duplicate only
    Column("field", String(100)),
    Column("rule", String(100), nullable=False),
    Column("action", String(20)),
    Column("before", Json),
    Column("after", Json),
    Column("reason", Text, nullable=False),
    Column("detail", Json, nullable=False),
    Column("status", String(30), nullable=False, default="open", index=True),
    # open | approved | rejected | edited | resolved_by_import | superseded | excluded
    Column("import_id", Integer, ForeignKey("imports.id")),   # empty when opened by a review action
    _ts("created_at", nullable=False),
    Column("resolved_at", DateTime(timezone=True)),
    Column("resolved_by", String(200)),
    Column("resolution", Json),
)

decisions = Table(
    "decisions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("property_key", Text, nullable=False, index=True),
    Column("field", String(100), nullable=False),
    Column("value", Json),                            # null means "deliberately empty"
    Column("review_item_id", Integer, ForeignKey("review_items.id")),
    _ts("decided_at", nullable=False),
    Column("decided_by", String(200), nullable=False),
    Column("note", Text),
)

key_links = Table(                                     # "same house" decisions
    "key_links", metadata,
    Column("key", Text, primary_key=True),
    Column("target_key", Text, nullable=False),
    _ts("decided_at", nullable=False),
    Column("decided_by", String(200), nullable=False),
)

distinct_pairs = Table(                                # "different houses" decisions
    "distinct_pairs", metadata,
    Column("key_a", Text, primary_key=True),
    Column("key_b", Text, primary_key=True),
    _ts("decided_at", nullable=False),
    Column("decided_by", String(200), nullable=False),
)

audit_events = Table(
    "audit_events", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    _ts("at", nullable=False),
    Column("actor", String(200), nullable=False),     # "rules:<fingerprint>" or "user:<name>"
    Column("import_id", Integer, ForeignKey("imports.id")),
    Column("entity", String(30), nullable=False),     # record | property | review_item | rules
    Column("entity_id", Text, nullable=False),
    Column("field", String(100)),
    Column("rule", String(100)),
    Column("action", String(30)),
    Column("before", Json),
    Column("after", Json),
    Column("reason", Text),
    Index("ix_audit_entity", "entity", "entity_id"),
)

# ---------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------


def normalize_url(url: str) -> str:
    """Neon gives 'postgresql://...' (or 'postgres://'); SQLAlchemy needs the driver named."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def make_engine(url: str | None = None, **kw) -> Engine:
    url = normalize_url(url or os.environ["DATABASE_URL"])
    if make_url(url).get_backend_name() == "postgresql":
        kw.setdefault("pool_pre_ping", True)    # Neon suspends idle computes and drops connections
        kw.setdefault("pool_recycle", 240)      # recycle before Neon's 5-minute suspend
        kw.setdefault("pool_size", 3)
        kw.setdefault("max_overflow", 2)
        # Through Neon's pooler (PgBouncer), don't rely on server-side prepared statements.
        kw.setdefault("connect_args", {"prepare_threshold": None})
    return create_engine(url, **kw)


def init_db(engine: Engine) -> None:
    """Create missing tables, then apply the small changes made since the first
    version. Each change is safe to run again."""
    metadata.create_all(engine)
    if engine.dialect.name == "postgresql":
        from sqlalchemy import text
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE review_items ALTER COLUMN import_id DROP NOT NULL"))


def check(engine: Engine) -> str:
    """One line describing the connection, for setup."""
    from sqlalchemy import inspect, text
    with engine.connect() as conn:
        query = "select version()" if engine.dialect.name == "postgresql" else "select 'SQLite ' || sqlite_version()"
        version = conn.execute(text(query)).scalar()
    missing = sorted(set(metadata.tables) - set(inspect(engine).get_table_names()))
    tables = "all tables present" if not missing else f"missing tables: {', '.join(missing)} (run init)"
    return f"Connected: {str(version).split(' on ')[0]}. {tables}."


def reset(engine: Engine) -> None:
    """Delete everything and recreate empty tables, in one go, so a running app
    keeps working (it only creates tables when it starts)."""
    metadata.drop_all(engine)
    init_db(engine)


if __name__ == "__main__":
    # python -m propclean.db init          create tables (uses DATABASE_URL_DIRECT if set)
    # python -m propclean.db check         test the connection (uses DATABASE_URL)
    # python -m propclean.db reset --yes   DELETE ALL DATA and start empty (uses DATABASE_URL_DIRECT if set)
    command, flags = (sys.argv[1] if len(sys.argv) > 1 else None), sys.argv[2:]
    target = os.environ.get("DATABASE_URL_DIRECT") or os.environ.get("DATABASE_URL")
    if command == "init":
        init_db(make_engine(target))
        print("Tables are ready.")
    elif command == "check":
        print(check(make_engine()))
    elif command == "reset":
        host = make_url(normalize_url(target)).host or target
        if flags != ["--yes"]:
            sys.exit(f"This deletes ALL imports, properties, decisions and rules in {host}.\n"
                     "Run again with --yes to do it: python -m propclean.db reset --yes")
        reset(make_engine(target))
        print(f"Reset {host}: all tables are empty.")
    else:
        sys.exit("usage: python -m propclean.db init | check | reset --yes")
