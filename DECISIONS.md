# Decisions

This file records what the system does with messy property data and why. Each decision was made from evidence in the sample files; where the evidence is thin, that is said. Numbers in square brackets refer to `data/messy-properties.csv` (187 rows) unless stated otherwise.

The thresholds and vocabularies live in `rules.yaml`, not in code, so changing them never means editing Python (a Rules page in the app is planned; see section 9). This document explains the *shape* of the rules; `rules.yaml` holds the current *values*.

## Vocabulary

- **Record**: one row, from one source, in one import. Records are stored exactly as received and never edited.
- **Property**: one real house. Its "golden" values are assembled from the records that belong to it.
- **Issue**: one entry in a record's history: which field, which rule, what action, value before, value after, and a plain-English reason.
- **Actions**:
  - **fixed**: changed automatically because the change is safe and loses nothing.
  - **cleared**: the value can't be used, so the field is left empty. The original stays in the issue.
  - **flagged**: the value is kept, but someone should know.
- **Review item**: an issue a person can and should decide (`review=True`). Approve, reject or edit; the decision is stored with who made it and when.

## 1. What makes two records the same house

**Rule:** two records are the same house when their standardized address, city and state match. Standardizing means:

- capitalization and spacing
- the last street word abbreviated (`Street` becomes `St`)
- directions abbreviated (`North` becomes `N`)
- unit designators unified (`Apt 4B` and `#4B` both become `Unit 4B`)
- punctuation removed

**The source's `id` column is stored but never used for matching.** The same ID is reused for unrelated houses: P031 is three different houses in Atlanta, Houston and Kansas City. A new file may not have an ID column at all.

**Physical attributes are not used for matching either.** In the sample, the same combination of year built, lot size and estimates appears at many different addresses. Matching on attributes would merge different houses.

**Result:** 187 rows become 120 houses. The 30 houses that appear more than once are exactly the 30 houses in the clean reference set, and no source appears twice for the same house. This is tested.

**Near misses** (3954 vs 3945 Magnolia St, Magnolia vs Magnolai) are never merged automatically. Neighbouring numbers on one street are normal: 33 of the 69 streets in the sample have more than one house.

Two houses in the same city, state and unit become a **possible duplicate** review item when:

- they're on the same street and their house numbers are one edit apart (changed, added, dropped or swapped digit), or
- they have the same house number and street names that are nearly identical (similarity ≥ 0.85), or
- they have the same number and street name with a different street type (`Main St` vs `Main Ave`).

…unless the buildings contradict it. If both houses have a known sqft, year built, beds, baths or lot size and any of them differ, they're neighbours, not a typo, and the pair isn't suggested. A mistyped address on the same house still has the same building. This rule was added when testing showed that 1 Elm St and 2 Elm St (one digit apart) would otherwise be suggested. Houses with no building details at all are still asked about, because nothing rules them out.

**Trade-off:** if a real duplicate also has a typo in its building details (sqft 2630 vs 2360), the pair isn't suggested and the two records stay separate houses. I accepted this to keep the queue from filling with neighbours; a person can still spot it on the Properties page.

The review shows the two side by side, with ZIP, beds, baths, sqft, year built and type marked as matching or not, as evidence for the reviewer. "Same house" links the two keys, and the records merge from then on. "Different houses" is remembered, so the next import doesn't ask again.

The sample has no near misses, so this is covered by tests with made-up pairs. Detection is built (`dedupe.find_possible_duplicates`); the links and the "different houses" memory are stored in step 2, and the side-by-side view is built in step 4.

## 2. Fix, flag or reject

| Problem | Action | Why |
|---|---|---|
| Casing, spacing, punctuation | fixed | Nothing is lost. |
| City alias (`Ft Worth`, `Kansas Cty`) | fixed | Listed in `rules.yaml`; adding one is a rules edit, not a code change. |
| Unknown city | kept, tidied | Cities are an open list; a new city is not an error. |
| Source spelling (`LEGACY`, `county_records`) | fixed | Mapped to five standard names. `Agent Listing` in the clean file is treated as `Agent Spreadsheet`. |
| Unknown source | flagged | A new feed should be noticed and added on purpose. |
| `$144,000.0`, `2,630 sqft`, `250k` | fixed | Formatting only. `1,5` is refused rather than read as 15. |
| ZIP+4 | fixed | Keep the 5-digit ZIP. |
| ZIP missing its leading zero | fixed | See section 3. |
| ZIP missing its last digit | cleared, review | The digit can't be known; the 10 candidates are offered. |
| ZIP that doesn't match the state | flagged, review | Either field could be the wrong one. |
| Date in any supported format | fixed | Standardized to YYYY-MM-DD. |
| Ambiguous date with unanimous evidence | fixed | See section 4. The reason names the evidence. |
| Ambiguous date without evidence | cleared, review | Both readings are shown. |
| Missing critical field (address, city, state, ZIP, price) | filled from a duplicate, else review | The property isn't usable until someone supplies it. |
| Missing beds, baths or sqft | filled from a duplicate, else flagged | Counts against completeness; a person can fill it by editing. |
| Impossible number (`$12`, `9999999`, 120 sqft) | cleared, flagged | See section 5. |
| Implausible number | flagged, review | See section 5. |
| No usable address, city or state | **record rejected** | We can't tell which house it is. |
| Missing required column, unreadable file | **import refused** | Nothing is saved. |

**Rejected outright:** only records that can't be identified. A bad price does not reject a house; it empties one field. No record in the sample file is rejected.

**Missing vs invalid vs suspicious**, the distinction the brief asks for:

- A missing value is a gap (completeness).
- An invalid value is impossible and is cleared.
- A suspicious value is possible but unlikely; it is kept and a person decides.

## 3. ZIP codes

A ZIP's first digit is regional. Only New England, New Jersey, Puerto Rico and the Virgin Islands have ZIPs that start with 0. (New York's 005 and Texas's 885 prefixes are listed as exceptions.) Spreadsheets strip *every* leading zero. So for a 3- or 4-digit ZIP:

- **State uses 0 and the value doesn't start with 0:** the leading zeros were lost. Pad and fix. `2108` in MA becomes `02108`.
- **State doesn't use 0:** the last digit was lost. Clear it and offer `64140`–`64149` for review.
- **Neither fits, or there's no state:** clear it and send it to review.

All 15 short ZIPs in the sample are the "last digit lost" kind.

**Limitation:** this is a first-digit check. The planned upgrade is a ZIP reference list (Census ZIP areas or a bundled package). It confirms a restored ZIP exists, checks it belongs to the city, and can narrow the 10 candidates to the few that exist in that city.

## 4. Dates

`2026-03-09` and `2026/05/03` are unambiguous. `05-04-2026` is not. Rows where one part is over 12 prove the order. We gather that evidence **across the whole import, separately for each separator**, and use it only when it is unanimous:

- **Evidence points one way:** apply it to that group's ambiguous dates, and say so in the reason. In the sample, 25 dash dates can only be day-first and none month-first; 19 slash dates can only be month-first and none day-first. All 39 ambiguous dates resolve this way.
- **Evidence conflicts, or there is none:** clear the date and send it to review with both readings.

Grouping by source is a switch in `rules.yaml`. It is off because every source in the sample uses every format. Turn it on once you know each feed is consistent with itself.

Two-digit years and spreadsheet serial numbers are flagged, not guessed.

A cleared date never blocks a house from export; the house exports with the date empty and flagged.

Considered and rejected:
- Cross-checking with `days_listed`: it doesn't line up with `listed_date` in this data.
- A "pick the reading that isn't in the future" rule: no ambiguous date in the sample has a future reading. Future dates are still flagged in validation.

## 5. Is a number plausible? (validation)

Three layers, cheapest first. All thresholds are in `rules.yaml`.

**Layer 1: impossible values.** Each field has absolute bounds, and some fields recognize typed-in placeholders: values in the placeholder list, plus any 5+ digit value made of one repeated digit (`9999999`). Failing values are cleared and flagged. This catches every bad price and sqft in the sample (`12`, `1200`, `9999999`, `120`, `45000`).

**Layer 2: numbers that check each other.** Four ratios, with bands set from the reference set plus a margin:

| Ratio | Reference range | Band |
|---|---|---|
| price ÷ ARV | 0.52–0.93 | 0.4–1.2 |
| price ÷ sqft | 49–324 | 30–600 |
| ARV ÷ sqft | 60–409 | 40–800 |
| rent ÷ ARV | 0.006–0.011 | 0.003–0.02 |

A ratio is only computed when both fields passed layer 1, so a sqft typo can't make a good price look bad. One wrong field breaks every ratio it's part of while the others stay normal, so:

- **Exactly one field appears in every failing ratio and in no passing ratio:** that field is the culprit. It alone explains all the failures and agrees with nothing. Clear it and send it to review, so a person can restore it.
- **Otherwise:** flag every field in a failing ratio, keep the values, and send them to review.

Example: a typo in ARV fails price ÷ ARV, ARV ÷ sqft and rent ÷ ARV, while price ÷ sqft passes. ARV is in all three failures and in no passing check, so ARV is blamed. Rent is in only one failure, so it isn't. (An earlier version blamed any field that passed nothing, which wrongly made rent a suspect because rent is checked only against ARV.)

This answers "what if ARV is the typo": ARV is checked against sqft and rent, not just price. The price ÷ sqft band is wide, so it only catches large errors. When the evidence is weak, the system asks rather than guesses.

**Layer 3: comparison with approved history.** Price per sqft is compared with the median of *approved* properties: robust z-score (median and MAD), city first, then state. A group needs at least 10 properties before the check switches on; with fewer it is skipped. The file being checked never sets its own baseline, because a feed that's wrong throughout looks normal compared to itself.

Layer 3 runs **once per merged property, after merging**, not per record. Two reasons:

- Run per record, it flagged a house once for every duplicate.
- It would also question prices that are already approved.

So it skips prices that match the approved value or were set by a reviewer. With the reference seed loaded, it flags three houses that share the reference set's priciest numbers ($324/sqft against a Texas-wide median of $92). Once the reference itself is loaded as approved data, the reference house among them is skipped and two remain.

**Seeding history:** `properties.csv` can be loaded as a **reference import** (`kind = reference`; its own source names are kept). This is a separate action, not automatic, so a fresh system can be tested on unseen data. No synthetic records are generated. What the seed enables, at the 10-house minimum:

| Level | Reference houses | Layer 3 with seed only |
|---|---|---|
| Cities | 2–7 each | Off everywhere |
| Texas | 14 (Fort Worth 6, Houston 5, Dallas 3) | **On, at state level** |
| Georgia, Missouri | 7, 5 | Off |
| Tennessee, Indiana | 2, 2 | Off |

So with the seed loaded, Texas prices are checked against history from the first import. Everywhere else, layer 3 switches on as approved properties accumulate. A state baseline mixes cities with different price levels, so its spread is wider and it catches only gross errors; the city level takes over once a city reaches 10 approved properties.

## 6. When sources disagree

**Within one import, per field:**

1. Drop values cleared by validation.
2. If one value remains, or all remaining values agree, use it.
3. If most sources agree, use the majority value. Log the overruled values and their sources.
4. On a tie, leave the field empty and open a review item, with a suggestion when the sources' track records support one (below).

Dates are the exception: `listed_date` uses the **earliest** value, with the others logged. Each source records when *it* saw the listing, and in the sample the dates disagree in all 30 duplicate groups while every other field agrees. Treating that as a conflict would fill the review queue with 30 pointless items. The policy per field is set in `rules.yaml` (`merge.field_policies`).

**Why not a fixed "county records wins" rule:** after removing invalid values, the sample has 3 real price conflicts. County Records is the odd one out in all three, and the reference set agrees with the other sources each time. A fixed county-wins rule would be wrong 3 times out of 3.

**Which source wins a tie is earned, per field, from evidence.** For each field, a source's **track record** is how often its value matched the final value when sources disagreed:

- A disagreement is a property whose records hold two or more different *usable* values (values cleared as invalid don't count; those already count against the source's arrival quality) and whose final value is settled, by majority or by a reviewer.
- Each source counts once per property. Excluded properties don't count.
- The record learns from reviewers: when someone settles a tie, the source they sided with gains a match.

On the sample, for price: Legacy System matched 2 of 2, Partner Feed 2 of 2, Agent Spreadsheet 1 of 1, County Records 0 of 2. So for P030 (Legacy $322,000 vs County $341,000) the queue suggests $322,000, matching the reference file, and shows the record behind the suggestion. Sqft and ZIP have no record yet: their bad values were invalid, not disagreements.

A suggestion is shown only when every tied source has at least 2 disagreements on that field (`merge.suggestion_min_disagreements` in `rules.yaml`) and one has the better record; otherwise the queue says why there's no suggestion. The suggestion is never applied automatically: a person confirms it.

The first version used a fixed order with County Records first. It suggested $341,000 for P030, and testing the queue showed it wrong; it was removed.

**Blanks** are filled from any duplicate that has the value, logged as fixed.

**Across imports:** an approved property value is never overwritten automatically.

- An incoming value that differs becomes a **proposed change** in the review queue, showing old value, new value, source and import.
- Filling an empty field is automatic and logged.
- A tie in the new import doesn't erase an approved value either; the approved value stays and the split is logged. In the sample, loading the reference first settles P030's tie this way.

This is deliberately conservative. Real prices do change, so a later rule could auto-accept small changes from a newer listing date.

## 7. Keeping a bad import from corrupting good data

- **Refuse bad files before writing anything:** unreadable files, duplicate headers, missing required columns, or two columns that mean the same field.
- **Raw records are immutable.** Each import is stored as a unit, stamped with the rules version (`fingerprint`) it ran under.
- **Golden values change only through the merge rules above**, and every change has an audit entry: what changed it (rule id or reviewer), from, to, why, and when.
- **Rollback (planned; the design is in place):** the merge is a pure function of the records, the approved values and the review decisions; the same inputs always give the same property (tested). Undoing an import therefore means replaying the remaining imports and decisions without it. Storage (step 2) keeps everything needed for that. The undo button is a stretch item, alongside the Rules page.

## 8. Data quality as numbers

**The one number to track week to week is arrival quality** ("rows usable as sent"). It's shown at the top of every import report, with the change since the previous regular import and a trend chart once there are two or more imports. It was chosen over the ready rate because it measures what the feeds send: it doesn't move when someone works through the review queue, so a rise or fall means the incoming data really changed. Reference imports are shown but not compared.

Two numbers per import, broken down by source:

- **Arrival quality** (holds the feed accountable): % of records that arrived usable as sent, with no field cleared or flagged. Safe formatting fixes (casing, `$`, date layout) do **not** count against a source. Counting them was the first plan, but nearly every record in the sample has one; most sources write their own name in lower case, for example. Every feed would score near 0%, hiding the real problems. On the sample, sources score 74–86%, and the per-source breakdown shows which problems each one sends.
- **Ready rate** (what we deliver): % of properties with nothing left to decide. A missing critical field (address, city, state, ZIP, price) is itself a review item, so "ready" and "nothing in the review queue" mean the same thing. On the sample: 94 of 120 properties (78%). The 26 open items are 12 truncated ZIPs, 8 houses with no ZIP from any source, 5 with no usable price, and P030's price tie.

Supporting counts on the import screen, for each problem type: **found**, **fixed automatically** (corrected, or replaced with a good value from another source), **left empty or flagged** (unusable or missing, with nothing to decide, like a missing bed count), and **needs a person** (open review items).

- Each problem found is counted by what actually happened to it, so every row adds up: found = fixed + left + needs a person.
- "Needs a person" totals exactly the review queue (26 on the sample), because each review item is counted once, under the problem that caused it. A $12 price that was cleared, leaving the house with no price, counts under "Impossible values", not "Missing values".
- The first version calculated "fixed" as found minus open items, which wrongly called cleared values fixed, and mixed critical gaps (needs a decision) with minor ones (just gaps). It was replaced after review of the first screen.

A source whose arrival quality drops is the one to push back on.

**Too few rows to compare.** A score from a handful of rows says little: one bad row from a source that usually sends 31 reads as "0%, worse by 74 points." So a source, or a whole file, with fewer than 5 rows (`report.min_rows_to_compare`, editable on the Rules page) shows its score but says "Too few rows to compare" instead of a change. It is listed after the sources that can be compared, and is compared only against earlier imports where it also had at least 5 rows. Small imports are left out of the trend chart.

**The trend chart has one point per import,** labelled with the import number and date ("#2 Dec 24"), on a fixed 0–100% scale. The first version plotted by time of day, so two imports a few hours apart read as quality falling steadily overnight.

## 9. Rules people can change

- `rules.yaml` holds the defaults: column header spellings, vocabularies, date settings, validation limits, merge policies per field, and how much track record a source needs before its value is suggested.
- **The Rules page** edits all of these except the merge policies and required fields, in plain language: limits per field, checks between numbers, spellings (one line per standard name: `Fort Worth: ft worth, ft. worth`), and other settings, each explained.
- **Nothing changes until someone puts the new rules in force, with a reason.** Before that, the page lists every change in words ("Price per sqft, highest allowed: 600 → 1000") and can preview it: the last import's rows are re-run as a fresh import under the current and the proposed rules, showing review items, ready count and quality score side by side, and which questions would appear or go away.
- **Numbers are shown in their units.** Each table column has one number format, so limits are grouped by unit: prices and estimates in dollars and sizes in sqft (both with thousands separators), counts plain. Year built is shown and entered as real years (earliest 1700, latest 2027). The latest year is still saved as "years after the current year," so it moves with the calendar. Checks against ARV are shown as percentages (price 40%–120% of ARV) rather than 0.4–1.2, here and in review reasons.
- Edits are checked before they can be saved: lowest above highest, non-numbers, negative values, one spelling listed for two names, removing the definition of a required column. Each comes with a message.
- **Rules saved by an earlier version** may lack settings added since (such as "too few rows to compare"). Those settings show, and work with, their defaults from `rules.yaml`; saving adds them.
- **Every version is kept** (`rule_versions`), with each time a version was put in force (`rule_activations`: who, when, why). Any earlier version, or the defaults, can be restored; restoring is itself recorded. Each import records the version it ran under.
- **Changes apply to imports from then on.** Already-imported data isn't re-processed, so a past report stays exactly as it was.
- Review items caused by a limit (impossible values, numbers that don't add up, unusual for history) link to the Rules page, because "this is normal for this market" is a rules question, not a one-off decision.

## 10. Who did it

People enter their name in the sidebar; it is recorded with every import and decision ("user:Manmeet"). Automatic changes are recorded as "rules:<fingerprint>". There is no login: this is a one-day build, and the brief asks that every change be traceable, not access-controlled. Real authentication is the first thing to add before wider use.

## 11. The review queue

**One item at a time**, most consequential first: possible duplicates (they change which house is which), then price conflicts and proposed changes, then values out of line, then missing critical values, then truncated ZIPs and the rest. Items can be skipped for later and filtered by problem type, using the same names as the import report.

**What approve, reject and edit mean, per kind of item:**

| Item | Approve | Reject | Edit |
|---|---|---|---|
| Sources tied | Use the suggested value (when the track record supports one; section 6) | — | Pick one of the values, or type one |
| Proposed change | Accept the new value | Keep the current value | Type a value |
| Value cleared as out of line | Keep it cleared (non-critical fields only) | Restore the original | Type a value |
| Value flagged but kept | Keep it | Clear it (non-critical fields only) | Type a value |
| Truncated ZIP, ambiguous date | — | — | Pick a candidate, or type one |
| Missing price or ZIP | — | — | Type a value |
| Possible duplicate | Same house (choose the address to keep) | Different houses | — |

- **No choice leaves a critical field empty.** A house without a price or ZIP can never be ready, so "clear it" and "leave it empty" aren't offered for those fields, and the store refuses them too. **Exclude this property** (with a reason) is available on every item. It keeps the house out of the clean export, closes its items, survives later imports, and can be undone from the Properties page, which reopens the items.
- **Typed values go through the same checks as imports.** `7523` for a Missouri ZIP is refused, and so is `$12` for a price; the message says why. Address, city and state aren't edited in review, because they decide which house it is; merging is how you fix a wrong address.
- **A decision sets the property's value, and that value then counts as approved:** a later import can't overwrite it silently; a different value becomes a proposed change. Decisions are also stored separately (who, when, which item, note) for the audit trail and a future replay. They are deliberately **not** applied to later imports as permanent overrides, because that would freeze the field: a real price change would never be noticed.
- **A question already answered isn't asked again.** If a reviewer rejected "$199,000" for a house and the next file sends $199,000 again, no new item is opened; a different value is a new question. "Different houses" is remembered for the pair.
- **"Same house"** links the two keys, so future records for either address go to the kept house. The records are moved and the house is re-merged. The kept house's values stand, and every value the other house had that differs becomes a proposed change, so nothing disagrees silently. The other house's last values are kept in the audit trail.
- **Two people on the same item:** the item is locked while a decision is saved; the second person is told who resolved it, and nothing changes.
- **Items saved by an earlier version** stored values only as display text ("$322,000"). The queue reads values back from that text when the raw value is missing, so older items keep their buttons. The first step-4 version silently showed no buttons for them; changes to what items store must keep reading what's already in the database.
- **Display:** years and ZIPs are shown without thousands separators ("2009", not "2,009"), in the queue and in messages alike.
- **Who:** the name entered in the sidebar is recorded with every decision. It is kept in the session across pages; the first version lost it when the page changed, which left every button disabled.

**On a phone** (checked on an iPhone with the deployed app):

- Every table keeps its first column (Problem, Source, Field…) pinned while the rest scrolls sideways; before, scrolling hid which row was which.
- Short tables show all their rows instead of scrolling inside the page. Long ones (history, records, the open-items list) still scroll inside on purpose.
- The sidebar is hidden on phones, so the review queue, import and Rules pages ask for your name on the page when it's missing; either box fills both.
- There's room at the bottom of each page, because Streamlit Community Cloud adds floating buttons there that the app can't remove.

## 12. Storage and deployment

- **Production:** Postgres on Neon, connected with the pooled connection string (hostname contains `-pooler`). Neon's Free plan suspends the database after 5 minutes idle, so SQLAlchemy uses `pool_pre_ping=True` to replace connections closed during sleep. Schema setup uses the direct (non-pooled) string.
- **Tests and local development:** SQLite by default. The same SQLAlchemy code runs on both; only the URL changes. Set `TEST_DATABASE_URL` to run the storage tests against Postgres, ideally a Neon branch made for testing (the tests drop and recreate tables). The suite also passes on a local Postgres 16.
- **Connection settings for Neon:** `pool_pre_ping` and a 4-minute recycle (Neon suspends after 5 idle minutes); auto-prepared statements are turned off, which is the safe setting behind Neon's PgBouncer pooler.
- **Tables** are created with `python -m propclean.db init` (via `DATABASE_URL_DIRECT` when set). `python -m propclean.db check` tests the connection. There are no formal migrations. The one schema change so far (review items opened by a review action have no import) is applied by `init_db` with an `ALTER TABLE` that's safe to repeat, tested against tables created by the earlier version.
- **Column names:** the value columns are called `data`, not `values`, because `values` is an SQL keyword and clashes with SQLAlchemy names.
- **One import, one transaction:** the import, its raw records, property changes, review items and audit events are written together or not at all (tested by forcing a failure halfway). A file identical to one already imported is refused (matched by SHA-256 hash).
- **Round trips:** an import writes properties, status changes and settled review items in batches, so it uses about 18 database round trips however big the file is (it was 255 for the sample file, one or two per property). Over the network to Neon that's the difference between about 2 seconds and about 25.
- **Review items across imports:** an open item about a missing or cleared value is closed as `resolved_by_import` when a later import supplies the value. An item whose finding is repeated stays open, with no duplicate. An item replaced by a different finding on the same field is marked `superseded`.
- **App:** Streamlit, on Streamlit Community Cloud. Its local disk is not relied on for anything that must persist.
- **Python 3.12** on Community Cloud (its default, and what the test suite runs on). The code needs 3.10 or newer.
- **`requirements.txt` is only what the app needs;** `requirements-dev.txt` adds pytest. Community Cloud reads `requirements.txt` before `pyproject.toml`, which only configures pytest.
- **`tzdata` is a requirement.** Without a system timezone database, Python's timezone lookup fails and times silently fall back to UTC. That was tested by hiding the database, and it reproduced the "Dec 24" bug. The package supplies the data either way.
- **Access:** there's no login, so anyone who can open the app can import and decide. Restricting viewers (a private app with invited emails) is the deployment-time control; real sign-in is the first thing to add for wider use.

## Testing on unseen data

`data/test-unseen.csv` (expected outcomes in README.md, checked by `tests/test_unseen_file.py`) found five problems the sample never triggered, all fixed:

1. **Duplicate questions.** Two records of one house each carried the same open flag, giving the queue two items for one question. Now one item per property, field and problem, listing every record that raised it.
2. **Earliest-date policy across imports.** Within an import the earliest listing date was used, but across imports any different date became a proposed change. The field's policy now applies across imports too, so a later date is ignored and an earlier one replaces the old date; both are logged, with no question.
3. **Ready count.** The report counted a house in a possible-duplicate pair as ready, although the queue held it. Now it isn't.
4. **Wording.** "1 rows were duplicates" and "1 are ready" are now grammatical.
5. **Reasons with numbers.** "A check that failed (price_per_sqft)" became "Price per sqft is $676, outside the expected $30–$600, and it isn't clear whether the price or square footage is wrong."

It also showed a limit of rules learned from one dataset: the price-per-sqft maximum ($600, set with margin from the sample's $49–$324) flags ordinary Boston condo prices. That is left as the default on purpose. It is the Rules page's job: a person who knows the market raises it, with a reason, and the preview shows the effect first.

## Build plan

1. **Validation, merge and near-miss detection** (done; 204 tests). The merged values of all 30 reference houses match the clean file exactly, except P030's price, which is left for review.
2. **Storage** on Neon/SQLite (done; 220 tests in total, storage tests also pass on Postgres 16): imports, raw records, properties, audit events, review decisions, key links, "different houses" pairs.
3. **Import screen** (done): upload, options (default source, reference data), refusal messages, and a report per import: a one-sentence headline; found / fixed automatically / needs a person per problem type; how dates were read; ignored columns; sources worst-first with "compared with last time". A read-only review queue and the **export** page (CSV, ready-only by default) came with it, since both were small.
4. **Review queue** (done; 290 tests, the storage and review ones also on Postgres 16): one item at a time with approve, reject and edit; a side-by-side view for possible duplicates; a Properties page with each house's values, raw records and full history. See section 11.
5. ~~Export~~ (done in step 3).
6. **Deploy** (ready): README with run, test and deploy steps; runtime and dev requirements split; a clean install passes all 299 tests.
7. **Rules page** (done). See section 9.
8. **Phone layout** (checked on a phone; fixes in section 11). 351 tests in total, 69 of them also on Postgres.
9. **Stretch:** import rollback button, a trend chart per source (the overall trend and each source's change since its last import are done).

## Not doing (yet)

- AI-assisted near-duplicate matching. Rule-based matching gives a clear reason for every suggestion ("house numbers differ by one digit"), always gives the same answer for the same input, and is fully tested, which matters because every change must be explainable. Trade-off: it misses duplicates whose addresses are written very differently, like "MLK Blvd" vs "Martin Luther King Jr Blvd". AI could suggest those harder cases later, with a person still confirming.
- Auto-accepting price updates across imports.
- A full ZIP reference list (section 3).
- Two-digit years and spreadsheet serial-number dates (they are flagged).
