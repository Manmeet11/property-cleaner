"""Property data cleaner: the app.

Run locally:   streamlit run app.py
Database:      DATABASE_URL in the environment or in .streamlit/secrets.toml
"""
from __future__ import annotations

import html
import os
from datetime import date, datetime, timezone
from typing import Any

import altair as alt
import streamlit as st

from propclean.report import (FIXES_TABLE_NOTE, date_notes, export_columns, fixes_table, format_time, headline,
                              history_rows, import_label, local_time, min_rows, quality, quality_history, source_trends,
                              to_csv, upgrade)
from propclean.validate import lowered
from propclean.review import EditRefused, choices_for, label, parse_edit, priority, problem_label, show, suggest
from propclean.pipeline import _problem_type
from propclean.rules import Rules, RulesError, load_rules
from propclean.rules_edit import (LIMIT_GROUPS, SETTINGS, VOCAB_SECTIONS, apply_edits, describe_changes,
                                  editable_limits, editable_ratios, editable_settings, editable_vocab, editable_year,
                                  preview)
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
def default_rules():
    return load_rules()


def get_rules():
    """The rules in force: the latest saved on the Rules page, else rules.yaml."""
    return get_store(URL).active_rules(default_rules())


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
    if uploaded:
        ask_for_name("import")
    blocked = None if uploaded and current_user() else (
        "Choose a file to import." if not uploaded else "Enter your name first.")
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
    minimum = min_rows(get_rules())
    score = quality(imp, imports, minimum)
    left, right = st.columns([1, 3], vertical_alignment="center")
    with left:
        st.metric("Data quality: rows usable as sent", f"{score['value']:g}%",
                  delta=None if score["delta"] is None else f"{score['delta']:+g} points since last import",
                  help="Share of rows where no value had to be cleared or flagged. Formatting fixes, such as "
                       "capitalization, don't count against it. This is the number to track week to week.")
        if score["note"]:
            st.caption(score["note"])
    with right:
        # Bold body text rather than a heading: a heading runs to 7 lines on a phone (and gets a link icon).
        st.markdown(f"<p style='font-size:1.2rem;font-weight:600;line-height:1.45;margin:0'>"
                    f"{html.escape(headline(summary), quote=False)}</p>", unsafe_allow_html=True)
    who = imp["imported_by"].removeprefix("user:")
    st.caption(f"Imported by {who} on {format_time(imp['imported_at'], tz)}. Rules version {imp['rules_fingerprint']}.")

    points = quality_history([i for i in imports if i["id"] <= imp["id"]], tz, minimum)
    if len(points) >= 2:
        chart = alt.Chart(alt.Data(values=points)).mark_line(point=alt.OverlayMarkDef(size=60)).encode(
            x=alt.X("import:N", sort=None, title=None, axis=alt.Axis(labelAngle=0)),
            y=alt.Y("quality:Q", title="Usable as sent (%)", scale=alt.Scale(domain=[0, 100])),
            tooltip=[alt.Tooltip("import:N", title="Import"), alt.Tooltip("file:N", title="File"),
                     alt.Tooltip("rows:Q", title="Rows"), alt.Tooltip("quality:Q", title="Usable as sent (%)")])
        st.altair_chart(chart.properties(height=200), width="stretch")
        st.caption(f"One point per import with at least {minimum} rows.")

    open_items = len(store.review_items())
    if open_items:
        if st.button(f"Open the review queue ({open_items} open now)"):
            st.switch_page(REVIEW_PAGE)

    st.markdown("#### What was found, and what happened to it")
    table(fixes_table(summary), pin="Problem")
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
    table(source_trends(imp, imports, minimum), pin="Source")


SHOWN_FIELDS = ["address", "city", "state", "zip", "list_price", "beds", "baths", "sqft", "year_built", "lot_sqft",
                "property_type", "status", "arv_estimate", "rent_estimate_monthly", "listed_date"]


ROW_PX, HEADER_PX = 35, 38


def table(rows, *, pin: str | None = None, max_rows: int | None = None, **kw) -> None:
    """A read-only table that works on a phone: the first column stays in view
    while the rest scrolls sideways, and short tables show every row instead of
    scrolling inside themselves. Long tables (max_rows) still scroll inside."""
    count = len(rows)
    shown = count if max_rows is None else min(count, max_rows)
    config = dict(kw.pop("column_config", {}) or {})
    if pin:
        config[pin] = st.column_config.Column(pinned=True)
    st.dataframe(rows, hide_index=True, width="stretch", height=HEADER_PX + ROW_PX * max(shown, 1) + 2,
                 column_config=config, **kw)


def ask_for_name(where: str) -> None:
    """On a phone the sidebar is hidden, so ask on the page itself when needed."""
    if current_user():
        return
    st.text_input("Your name", key=f"name-{where}", on_change=_remember_name_from, args=(f"name-{where}",),
                  placeholder="Recorded with each import and decision",
                  help="Also in the sidebar (open it with » at the top left).")


def _remember_name_from(key: str) -> None:
    st.session_state["actor_name"] = st.session_state[key]
    st.session_state["user_name"] = st.session_state[key]      # keep the sidebar box in step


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
        st.warning("Enter your name to make decisions; each one is recorded with your name.")
        ask_for_name("review")

    props = {p["key"]: p for p in store.properties()}
    if item["kind"] == "possible_duplicate":
        review_duplicate(item, props, store, rules)
    else:
        review_field(item, props[item["property_key"]], store, rules)

    if st.button("Skip for now"):
        skipped.add(item["id"])
        st.rerun()
    with st.expander(f"All {len(items)} open items"):
        table([{"Property": address_of(props.get(i["property_key"])), "Problem": problem_label(i),
                "Field": label(i["field"]) if i["field"] else "", "What needs deciding": i["reason"]}
               for i in items], pin="Property", max_rows=15)


def address_of(prop: dict | None) -> str:
    return f"{prop['data'].get('address')}, {prop['data'].get('city')}" if prop else "(merged)"


def review_field(item: dict, prop: dict, store: Store, rules) -> None:
    f, values, user = item["field"], prop["data"], current_user()
    with st.container(border=True):
        st.markdown(f"#### {address_of(prop)}: {lowered(label(f))}")
        st.markdown(item["reason"])
        cause = (item.get("detail") or {}).get("cause_rule") or item["rule"]
        if cause.startswith(("bounds.", "ratio.", "history.")):
            st.caption("If values like this are normal for this market, the limit can be changed on the Rules page.")
            if st.button("Open the Rules page", key=f"rules-{item['id']}"):
                st.switch_page(RULES_PAGE)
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
                        f"Saved: {lowered(label(f))} for {address_of(prop)} is now {show(f, c.value)}.")
            if track is not None:
                st.caption(suggest(item, track, rules).explanation)
            typed = st.text_input(f"Or type the {lowered(label(f))}", key=f"edit-{item['id']}")
            if st.button("Save this value", key=f"save-{item['id']}", disabled=not user or not typed):
                def save():
                    value = parse_edit(f, typed, values, rules, today=today())
                    store.resolve_field_item(item["id"], "edit", value, actor=user, rules=rules, note=note or None)
                act(save, f"Saved: {lowered(label(f))} for {address_of(prop)} is now {typed.strip()}.")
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
    table([{"Field": label(f) + ("  ◀" if f == highlight else ""), "Value": show(f, prop["data"].get(f)),
            "From": ", ".join(sources.get(f) or [])}
           for f in SHOWN_FIELDS if f in prop["data"]], pin="Field")
    st.caption(f"Sources: {', '.join(prop['sources'])}. Records: {len(prop['record_ids'])}.")


def review_duplicate(item: dict, props: dict, store: Store, rules) -> None:
    a, b, user = props.get(item["property_key"]), props.get(item["other_key"]), current_user()
    with st.container(border=True):
        st.markdown("#### Are these the same house?")
        st.markdown(item["reason"])
        table([{"Field": label(f), "First": show(f, a["data"].get(f)), "Second": show(f, b["data"].get(f)),
                "Same?": "yes" if a["data"].get(f) == b["data"].get(f) and a["data"].get(f) is not None
                else ("–" if a["data"].get(f) is None or b["data"].get(f) is None else "no")}
               for f in SHOWN_FIELDS], pin="Field")
        st.caption(f"“–” means one of them has no value. First: {', '.join(a['sources'])}. "
                   f"Second: {', '.join(b['sources'])}. "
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
    table(history_rows(store.history(prop["key"]), viewer_timezone()), pin="When", max_rows=12)

    st.markdown("#### Records, as received")
    table([{"Record": r["id"], "Import": f"#{r['import_id']}", "Source": r["source"], **r["raw"]}
           for r in store.records_for(prop["key"])], pin="Record", max_rows=10)


def as_records(data) -> list[dict]:
    """st.data_editor may hand back a DataFrame; the rules code wants a list of rows."""
    return data.to_dict("records") if hasattr(data, "to_dict") else list(data)


def rules_page() -> None:
    store, user, current = get_store(URL), current_user(), get_rules()
    st.title("Rules")
    show_flash()
    history, tz, fp = store.rule_history(), viewer_timezone(), current.fingerprint
    if history:
        h = history[0]
        st.caption(f"In force since {format_time(h['activated_at'], tz)}, set by "
                   f"{h['activated_by'].removeprefix('user:')}: “{h['note']}”. Version {fp}.")
    else:
        st.caption(f"In force: the defaults from rules.yaml (version {fp}). Nobody has changed them here yet.")
    st.caption("Changes apply to imports from now on. Data already imported isn't re-processed, and each import "
               "report keeps the version it ran under.")

    raw = current.raw
    limits_tab, ratios_tab, words_tab, settings_tab, history_tab = st.tabs(
        ["Limits per field", "Checks between numbers", "Spellings", "Other settings", "History"])
    with limits_tab:
        st.caption("A value outside these limits is impossible: it's cleared, and if the field is required "
                   "(price, ZIP) the property goes to the review queue. Leave a box empty for no limit.")
        limits = []
        for group, rows in editable_limits(raw).items():
            title, unit, _ = LIMIT_GROUPS[group]
            number = st.column_config.NumberColumn(format="plain" if group == "count" else "localized")
            suffix = f" ({unit})" if unit else ""
            st.markdown(f"**{title}**")
            edited = as_records(st.data_editor(
                [{"key": r["key"], "Field": r["Field"], f"Lowest allowed{suffix}": r["Lowest allowed"],
                  f"Highest allowed{suffix}": r["Highest allowed"]} for r in rows],
                key=f"limits-{group}-{fp}", hide_index=True, disabled=["Field"], width="stretch",
                column_config={"key": None, "Field": st.column_config.Column(pinned=True),
                               f"Lowest allowed{suffix}": number, f"Highest allowed{suffix}": number}))
            limits += [{"key": r["key"], "Field": r["Field"], "Lowest allowed": r[f"Lowest allowed{suffix}"],
                        "Highest allowed": r[f"Highest allowed{suffix}"]} for r in edited]
        st.markdown("**Year built**")
        years = editable_year(raw, today())
        y1, y2 = st.columns(2)
        year = {"earliest": y1.number_input("Earliest year", value=years["earliest"], step=1, format="%d",
                                            key=f"year-min-{fp}"),
                "latest": y2.number_input("Latest year", value=years["latest"], step=1, format="%d",
                                          key=f"year-max-{fp}",
                                          help="Saved as a number of years after the current year, so it moves "
                                               "with the calendar.")}
    with ratios_tab:
        st.caption("Each check compares two numbers on the same house. When one fails, the number that doesn't fit "
                   "is cleared for review, or, if it's unclear which is wrong, both are flagged.")
        groups = editable_ratios(raw)
        ratios = []
        for group, title, unit, fmt_ in (("per_sqft", "Dollars per square foot", "$ per sqft", "localized"),
                                         ("share", "Shares of the after-repair value (ARV)", "%", "plain")):
            st.markdown(f"**{title}**")
            low, high = f"Lowest allowed ({unit})", f"Highest allowed ({unit})"
            number = st.column_config.NumberColumn(format=fmt_)
            edited = as_records(st.data_editor(
                [{"key": r["key"], "Check": r["Check"], low: r["Lowest allowed"], high: r["Highest allowed"]}
                 for r in groups[group]],
                key=f"ratios-{group}-{fp}", hide_index=True, disabled=["Check"], width="stretch",
                column_config={"key": None, "Check": st.column_config.Column(pinned=True), low: number, high: number}))
            ratios += [{"key": r["key"], "Check": r["Check"], "Lowest allowed": r[low], "Highest allowed": r[high]}
                       for r in edited]
    with words_tab:
        st.caption("One line per standard name, then a colon and the other spellings that mean the same, "
                   "separated by commas. Capitals, spaces, dots and underscores don't matter.")
        vocab = {path: st.text_area(what, value, key=f"vocab-{path}-{fp}", height=180)
                 for path, value in editable_vocab(raw).items() for what in [VOCAB_SECTIONS[path]]}
    with settings_tab:
        settings = {}
        for path, value in editable_settings(raw, default_rules().raw).items():
            text, help_, kind = SETTINGS[path]
            key = f"setting-{path}-{fp}"
            if kind == "bool":
                settings[path] = st.toggle(text, value=bool(value), help=help_, key=key)
            elif kind == "int":
                settings[path] = st.number_input(text, value=int(value), min_value=0, step=1, help=help_, key=key)
            else:
                settings[path] = st.number_input(text, value=float(value), min_value=0.0, step=0.5, help=help_, key=key)
        critical = (raw.get("merge") or {}).get("critical_fields") or []
        st.caption(f"A property needs these before it's ready: {', '.join(lowered(label(f)) for f in critical)}.")
    with history_tab:
        if not history:
            st.caption("No changes yet.")
        else:
            table([{"When": format_time(h["activated_at"], tz), "Who": h["activated_by"].removeprefix("user:"),
                    "Why": h["note"], "Version": h["fingerprint"]} for h in history], pin="When", max_rows=10)
            older = [h for h in history if h["fingerprint"] != fp]
            options = older + ([None] if fp != default_rules().fingerprint else [])
            if options:
                pick = st.selectbox("Restore an earlier version", options, key="restore-pick",
                                    format_func=lambda h: "The defaults from rules.yaml" if h is None else
                                    f"{h['fingerprint']}, set {format_time(h['activated_at'], tz)}: {h['note']}")
                if st.button("Restore this version", disabled=not user):
                    target = default_rules() if pick is None else Rules.from_dict(pick["rules"])
                    act(lambda: store.save_rules(target, actor=user, previous=current,
                                                 note=f"Restored version {target.fingerprint}."),
                        f"Restored version {target.fingerprint}. Imports from now on use it.")

    st.divider()
    st.markdown("#### Your changes")
    try:
        proposed = apply_edits(raw, limits=limits, ratios=ratios, vocab=vocab, settings=settings,
                               year=year, today=today())
    except RulesError as exc:
        st.error(f"These changes can't be saved yet: {exc}")
        return
    changes = describe_changes(raw, proposed.raw, today())
    if not changes:
        st.caption("No changes yet. Edit any tab above; nothing is saved until you put the new rules in force.")
        return
    st.markdown("\n".join(f"- {c}" for c in changes))

    last = next((i for i in store.imports() if i["kind"] == "regular" and i["status"] == "applied"), None)
    if last is not None:
        if st.button(f"Preview on the last import ({last['filename']})"):
            st.session_state["rules_preview"] = (proposed.fingerprint, preview(
                store.import_rows(last["id"]), current, proposed, today=today()))
        shown = st.session_state.get("rules_preview")
        if shown and shown[0] == proposed.fingerprint:
            result = shown[1]
            st.caption("The last import's rows, run as a fresh import under each set of rules.")
            table(result["table"], pin="Measure")
            for title, rows in (("Would no longer need a person", result["closed"]),
                                ("Would newly need a person", result["opened"])):
                if rows:
                    st.markdown(f"**{title}:** " + "; ".join(
                        f"{a}, {lowered(label(f))} ({(_problem_type(r) or r).lower()})" for a, f, r in rows))

    note = st.text_input("Why are you changing the rules?", key=f"rules-note-{fp}",
                         placeholder="For example: Boston condos regularly sell above $600 per sqft")
    if st.button("Put these rules in force", type="primary", disabled=not user or not note.strip()):
        act(lambda: store.save_rules(proposed, actor=user, note=note, previous=current),
            "The new rules are in force. Imports from now on use them.")
    if not user:
        st.caption("Enter your name to change the rules.")
        ask_for_name("rules")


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
    table(rows[:200], pin="property_key", max_rows=12, column_order=export_columns(rows))


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

URL = database_url()
if not URL:
    st.error("No database is configured. Set DATABASE_URL in the environment or in "
             ".streamlit/secrets.toml (see secrets.toml.example).")
    st.stop()

# Room at the bottom so content can scroll clear of Streamlit Cloud's floating buttons on phones.
st.html("<style>[data-testid='stMainBlockContainer'], .block-container {padding-bottom: 7rem;}</style>")
sidebar()
IMPORTS_PAGE = st.Page(imports_page, title="Imports", icon="📥", default=True)
REVIEW_PAGE = st.Page(review_page, title="Review queue", icon="✅")
PROPERTIES_PAGE = st.Page(properties_page, title="Properties", icon="🏘️")
EXPORT_PAGE = st.Page(export_page, title="Export", icon="📤")
RULES_PAGE = st.Page(rules_page, title="Rules", icon="⚙️")
st.navigation([IMPORTS_PAGE, REVIEW_PAGE, PROPERTIES_PAGE, EXPORT_PAGE, RULES_PAGE]).run()
