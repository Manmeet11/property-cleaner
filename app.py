"""Property data cleaner: the app.

Run locally:   streamlit run app.py
Database:      DATABASE_URL in the environment or in .streamlit/secrets.toml
"""
from __future__ import annotations

import os
from datetime import date, datetime, timezone
from typing import Any

import streamlit as st

from propclean.report import (FIXES_TABLE_NOTE, date_notes, export_columns, fixes_table, format_time, headline,
                              history_rows, import_label, local_time, quality, quality_history, source_trends, to_csv,
                              upgrade)
from propclean.review import EditRefused, choices_for, label, parse_edit, priority, problem_label, show, suggest
from propclean.rules import load_rules
from propclean.store import ImportRefused, ReviewConflict, Store

st.set_page_config(page_title="Property data cleaner", page_icon="🏠", layout="wide")


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------


def database_url() -> str | None:
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    try:
        return st.secrets["DATABASE_URL"]
    except Exception:
        return None


@st.cache_resource(show_spinner="Connecting to the database…")
def get_store(url: str) -> Store:
    return Store.from_url(url, create=True)


@st.cache_resource
def get_rules():
    return load_rules()


def viewer_timezone() -> str:
    """The browser's timezone, so times and 'today' match the person, not the server."""
    return st.context.timezone or "UTC"


def today() -> date:
    return local_time(datetime.now(timezone.utc), viewer_timezone()).date()


def current_user() -> str | None:
    name = st.session_state.get("actor_name", "").strip()
    return f"user:{name}" if name else None


def _remember_name() -> None:
    # Widget values are dropped when the page changes; a plain session key isn't.
    st.session_state["actor_name"] = st.session_state["user_name"]


def sidebar() -> None:
    with st.sidebar:
        st.text_input("Your name", key="user_name", value=st.session_state.get("actor_name", ""),
                      on_change=_remember_name,
                      help="Recorded with every import and review decision, so changes can be traced to a person.")
        if not current_user():
            st.caption("Enter your name to import files or make decisions.")


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def imports_page() -> None:
    store, rules = get_store(URL), get_rules()
    st.title("Imports")

    uploaded = st.file_uploader("Upload a CSV of property listings", type=["csv"])
    with st.expander("Import options"):
        default_source = st.text_input(
            "Source for rows that don't name one",
            help="Used only when the file has no source column, or a row leaves it blank.")
        reference = st.checkbox(
            "This is reference data",
            help="Trusted, already-checked data. Later imports are compared against it, "
                 "and it isn't counted in source quality trends.")
    blocked = None if uploaded and current_user() else (
        "Choose a file to import." if not uploaded else "Enter your name in the sidebar first.")
    if st.button("Import file", type="primary", disabled=bool(blocked)):
        try:
            with st.spinner("Cleaning and saving…"):
                outcome = store.apply_import(
                    uploaded.getvalue(), uploaded.name, rules, today=today(), actor=current_user(),
                    kind="reference" if reference else "regular", default_source=default_source or None)
            st.session_state["selected_import"] = outcome.import_id
            st.success(f"Imported as #{outcome.import_id}: {outcome.properties_created} new properties, "
                       f"{outcome.properties_updated} updated, {outcome.review_opened} new review items.")
        except ImportRefused as exc:
            st.error(f"Not imported. {exc} Nothing was saved.")
    elif blocked and uploaded:
        st.caption(blocked)

    imports = store.imports()
    if not imports:
        st.info("No imports yet. Upload a CSV above to start.")
        return

    st.divider()
    ids = [imp["id"] for imp in imports]
    selected = st.session_state.get("selected_import", ids[0])
    imp = st.selectbox("Report for", imports, index=ids.index(selected) if selected in ids else 0,
                       format_func=lambda imp: import_label(imp, viewer_timezone()))
    render_report(imp, imports, store)


def render_report(imp: dict, imports: list[dict], store: Store) -> None:
    summary, tz = imp["summary"], viewer_timezone()
    score = quality(imp, imports)
    left, right = st.columns([1, 3], vertical_alignment="center")
    with left:
        st.metric("Data quality: rows usable as sent", f"{score['value']:g}%",
                  delta=None if score["delta"] is None else f"{score['delta']:+g} points since last import",
                  help="Share of rows where no value had to be cleared or flagged. Formatting fixes, such as "
                       "capitalization, don't count against it. This is the number to track week to week.")
    with right:
        st.markdown(f"### {headline(summary)}")
    who = imp["imported_by"].removeprefix("user:")
    st.caption(f"Imported by {who} on {format_time(imp['imported_at'], tz)}. Rules version {imp['rules_fingerprint']}."
               + (" Reference data isn't compared with other imports." if imp["kind"] == "reference" else ""))

    history = quality_history([i for i in imports if i["id"] <= imp["id"]], tz)
    if len(history) >= 2:
        st.line_chart(history, x="Imported", y="Usable as sent (%)", height=180)

    open_items = len(store.review_items())
    if open_items:
        if st.button(f"Open the review queue ({open_items} open now)"):
            st.switch_page(REVIEW_PAGE)

    st.markdown("#### What was found, and what happened to it")
    st.dataframe(fixes_table(summary), hide_index=True, width="stretch")
    notes = [FIXES_TABLE_NOTE, *date_notes(summary)]
    if upgrade(summary).get("upgraded_from_old_format"):
        notes.append("This report was saved by an earlier version, so its fixed/left split is approximate. "
                     "Re-import the file into a fresh database for exact counts.")
    ignored = (imp["columns"] or {}).get("ignored") or []
    if ignored:
        notes.append(f"Columns not used (kept in the raw data): {', '.join(ignored)}.")
    for note in notes:
        st.caption(note)

    st.markdown("#### Sources, worst first")
    st.dataframe(source_trends(imp, imports), hide_index=True, width="stretch")


SHOWN_FIELDS = ["address", "city", "state", "zip", "list_price", "beds", "baths", "sqft", "year_built", "lot_sqft",
                "property_type", "status", "arv_estimate", "rent_estimate_monthly", "listed_date"]


def flash(message: str) -> None:
    """Show a message after the rerun that an action triggers."""
    st.session_state["flash"] = message


def show_flash() -> None:
    if msg := st.session_state.pop("flash", None):
        st.success(msg)


def act(action, success: str) -> None:
    """Run a review action; show why if it was refused, otherwise rerun with a message."""
    try:
        action()
    except (ReviewConflict, EditRefused, ValueError) as exc:
        st.error(str(exc))
        return
    flash(success)
    st.rerun()


def review_page() -> None:
    store, rules = get_store(URL), get_rules()
    st.title("Review queue")
    show_flash()
    items = sorted(store.review_items(), key=priority)
    if not items:
        st.success("Nothing to review. Every property is ready to use or excluded.")
        return

    counts: dict[str, int] = {}
    for i in items:
        counts[problem_label(i)] = counts.get(problem_label(i), 0) + 1
    choice = st.selectbox("Show", ["Everything"] + sorted(counts),
                          format_func=lambda c: f"Everything ({len(items)})" if c == "Everything" else f"{c} ({counts[c]})")
    if choice != "Everything":
        items = [i for i in items if problem_label(i) == choice]

    skipped = st.session_state.setdefault("skipped", set())
    waiting = [i for i in items if i["id"] not in skipped]
    if not waiting:
        st.info(f"You skipped the remaining {len(items)} item(s).")
        if st.button("Show skipped items again"):
            skipped.clear()
            st.rerun()
        return
    item = waiting[0]
    st.caption(f"{len(items)} open. Most important first: duplicates, then prices, then missing values.")
    if not current_user():
        st.warning("Enter your name in the sidebar to make decisions; each one is recorded with your name.")

    props = {p["key"]: p for p in store.properties()}
    if item["kind"] == "possible_duplicate":
        review_duplicate(item, props, store, rules)
    else:
        review_field(item, props[item["property_key"]], store, rules)

    if st.button("Skip for now"):
        skipped.add(item["id"])
        st.rerun()
    with st.expander(f"All {len(items)} open items"):
        st.dataframe([{"Property": address_of(props.get(i["property_key"])), "Problem": problem_label(i),
                       "Field": label(i["field"]) if i["field"] else "", "What needs deciding": i["reason"]}
                      for i in items], hide_index=True, width="stretch")


def address_of(prop: dict | None) -> str:
    return f"{prop['data'].get('address')}, {prop['data'].get('city')}" if prop else "(merged)"


def review_field(item: dict, prop: dict, store: Store, rules) -> None:
    f, values, user = item["field"], prop["data"], current_user()
    with st.container(border=True):
        st.markdown(f"#### {address_of(prop)}: {label(f).lower()}")
        st.markdown(item["reason"])
        left, right = st.columns([3, 2], gap="large")
        with left:
            note = st.text_input("Note (optional)", key=f"note-{item['id']}",
                                 help="Saved with the decision in the property's history.")
            track = store.track_record(f) if item["rule"] == "merge.conflict" else None
            for n, c in enumerate(choices_for(item, values.get(f), rules, track)):
                if st.button(c.label, key=f"choice-{item['id']}-{n}", disabled=not user,
                             type="primary" if c.decision == "approve" else "secondary"):
                    act(lambda c=c: store.resolve_field_item(item["id"], c.decision, c.value, actor=user,
                                                             rules=rules, note=note or None),
                        f"Saved: {label(f).lower()} for {address_of(prop)} is now {show(f, c.value)}.")
            if track is not None:
                st.caption(suggest(item, track, rules).explanation)
            typed = st.text_input(f"Or type the {label(f).lower()}", key=f"edit-{item['id']}")
            if st.button("Save this value", key=f"save-{item['id']}", disabled=not user or not typed):
                def save():
                    value = parse_edit(f, typed, values, rules, today=today())
                    store.resolve_field_item(item["id"], "edit", value, actor=user, rules=rules, note=note or None)
                act(save, f"Saved: {label(f).lower()} for {address_of(prop)} is now {typed.strip()}.")
            exclude_controls(prop, store, user, item["id"])
        with right:
            property_values(prop, highlight=f)
            if st.button("Open this property's page and history", key=f"open-{item['id']}"):
                st.session_state["open_property"] = prop["key"]
                st.switch_page(PROPERTIES_PAGE)


def exclude_controls(prop: dict, store: Store, user: str | None, key_suffix: Any) -> None:
    with st.expander("Exclude this property from the clean data"):
        reason = st.text_input("Why?", key=f"why-{key_suffix}",
                               placeholder="For example: sold, demolished, not one of ours")
        if st.button("Exclude property", key=f"exclude-{key_suffix}", disabled=not user or not reason.strip()):
            act(lambda: store.exclude_property(prop["key"], actor=user, reason=reason.strip()),
                f"Excluded {address_of(prop)}. It can be included again from the Properties page.")


def property_values(prop: dict, highlight: str | None = None) -> None:
    sources = prop["field_sources"]
    st.dataframe([{"Field": label(f) + ("  ◀" if f == highlight else ""), "Value": show(f, prop["data"].get(f)),
                   "From": ", ".join(sources.get(f) or [])}
                  for f in SHOWN_FIELDS if f in prop["data"]], hide_index=True, width="stretch")
    st.caption(f"Sources: {', '.join(prop['sources'])}. Records: {len(prop['record_ids'])}.")


def review_duplicate(item: dict, props: dict, store: Store, rules) -> None:
    a, b, user = props.get(item["property_key"]), props.get(item["other_key"]), current_user()
    with st.container(border=True):
        st.markdown("#### Are these the same house?")
        st.markdown(item["reason"])
        st.dataframe([{"Field": label(f), "First": show(f, a["data"].get(f)), "Second": show(f, b["data"].get(f)),
                       "Same?": "yes" if a["data"].get(f) == b["data"].get(f) and a["data"].get(f) is not None
                       else ("unknown" if a["data"].get(f) is None or b["data"].get(f) is None else "no")}
                      for f in SHOWN_FIELDS], hide_index=True, width="stretch")
        st.caption(f"First: {', '.join(a['sources'])}. Second: {', '.join(b['sources'])}. "
                   "Merging keeps the chosen address; any other value that differs becomes a proposed change.")
        cols = st.columns(3)
        for col, keep, other in ((cols[0], a, b), (cols[1], b, a)):
            if col.button(f"Same house: keep {keep['data']['address']}", key=f"same-{item['id']}-{keep['key']}",
                          disabled=not user):
                act(lambda keep=keep: store.resolve_duplicate(item["id"], same=True, keep=keep["key"], actor=user,
                                                              rules=rules),
                    f"Merged {other['data']['address']} into {keep['data']['address']}.")
        if cols[2].button("Different houses", key=f"different-{item['id']}", disabled=not user):
            act(lambda: store.resolve_duplicate(item["id"], same=False, actor=user, rules=rules),
                "Saved as different houses. This pair won't be suggested again.")


def properties_page() -> None:
    store, rules, user = get_store(URL), get_rules(), current_user()
    st.title("Properties")
    show_flash()
    everything = store.properties()
    statuses = {"Any status": None, "Ready": "ready", "Needs review": "needs_review", "Excluded": "excluded"}
    left, right = st.columns([3, 1])
    query = left.text_input("Find by address", placeholder="For example: magnolia")
    status = statuses[right.selectbox("Status", list(statuses))]
    matches = [p for p in everything if (not status or p["status"] == status)
               and query.lower() in f"{p['data'].get('address')} {p['data'].get('city')}".lower()]
    if not matches:
        st.info("No properties match." if everything else "No properties yet. Import a file to start.")
        return
    keys = [p["key"] for p in matches]
    wanted = st.session_state.pop("open_property", None)
    prop = st.selectbox(f"{len(matches)} matching", matches, format_func=address_of,
                        index=keys.index(wanted) if wanted in keys else 0)

    st.markdown(f"### {address_of(prop)}")
    st.caption(f"Status: {prop['status'].replace('_', ' ')}.")
    property_values(prop)
    if prop["status"] == "excluded":
        if st.button("Include this property again", disabled=not user):
            act(lambda: store.include_property(prop["key"], actor=user, rules=rules),
                f"Included {address_of(prop)} again; its review items are open.")
    else:
        exclude_controls(prop, store, user, prop["key"])

    st.markdown("#### History")
    st.caption("Everything that happened to this property and its records, newest first.")
    st.dataframe(history_rows(store.history(prop["key"]), viewer_timezone()), hide_index=True, width="stretch")

    st.markdown("#### Records, as received")
    st.dataframe([{"Record": r["id"], "Import": f"#{r['import_id']}", "Source": r["source"], **r["raw"]}
                  for r in store.records_for(prop["key"])], hide_index=True, width="stretch")


def export_page() -> None:
    store = get_store(URL)
    st.title("Export")
    only_ready = st.toggle("Only properties that are ready to use", value=True)
    rows = store.export_rows(status="ready" if only_ready else None)
    if not rows:
        st.info("Nothing to export yet." if not only_ready else
                "No properties are ready yet. Turn off the toggle to export everything, with its status.")
        return
    st.download_button(f"Download {len(rows)} properties as CSV", to_csv(rows),
                       file_name=f"properties-{'ready' if only_ready else 'all'}-{today()}.csv",
                       mime="text/csv", type="primary")
    st.dataframe(rows[:200], hide_index=True, width="stretch", column_order=export_columns(rows))


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

URL = database_url()
if not URL:
    st.error("No database is configured. Set DATABASE_URL in the environment or in "
             ".streamlit/secrets.toml (see secrets.toml.example).")
    st.stop()

sidebar()
IMPORTS_PAGE = st.Page(imports_page, title="Imports", icon="📥", default=True)
REVIEW_PAGE = st.Page(review_page, title="Review queue", icon="✅")
PROPERTIES_PAGE = st.Page(properties_page, title="Properties", icon="🏘️")
EXPORT_PAGE = st.Page(export_page, title="Export", icon="📤")
st.navigation([IMPORTS_PAGE, REVIEW_PAGE, PROPERTIES_PAGE, EXPORT_PAGE]).run()
