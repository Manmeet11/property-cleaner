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

- Records on the same street and city whose house numbers differ by one digit or a swap, or whose street names are a close fuzzy match, become a **possible duplicate** review item, with a side-by-side view.
- "Same house" links the records with an audit entry.
- "Different houses" is remembered, so the next import doesn't ask again.

The sample has no near misses, so this is covered by tests with made-up pairs.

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
| Missing beds, baths, sqft or ZIP | filled from a duplicate, else flagged | Counts against completeness; a person can fill it by editing. |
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

- **All of a field's ratios fail and some other ratio passes:** that field is the culprit. Clear it and flag it.
- **Failures with no single culprit:** flag every field involved, keep the values, and send them to review.

This answers "what if ARV is the typo": ARV is checked against sqft and rent, not just price. The price ÷ sqft band is wide, so it only catches large errors. When the evidence is weak, the system asks rather than guesses.

**Layer 3: comparison with approved history.** Price per sqft is compared with the median of *approved* properties: robust z-score (median and MAD), city first, then state. A group needs at least 10 properties before the check switches on; with fewer it is skipped. The file being checked never sets its own baseline, because a feed that's wrong throughout looks normal compared to itself.

**Seeding history:** `properties.csv` can be loaded as a **reference import** with source `Reference Set`. This is a separate action, not automatic, so a fresh system can be tested on unseen data. No synthetic records are generated. What the seed enables, at the 10-house minimum:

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
4. On a tie, open a review item. The source order in `rules.yaml` is shown as a suggestion only.

**Why not a fixed "county records wins" rule:** after removing invalid values, the sample has 3 real price conflicts. County Records is the odd one out in all three, and the reference set agrees with the other sources each time. A fixed county-wins rule would be wrong 3 times out of 3. Three cases is thin evidence, so we don't hard-code "distrust county" either. Agreement decides; ties go to a person. Once per-source quality scores exist, they can replace the static suggestion order.

**Blanks** are filled from any duplicate that has the value, logged as fixed.

**Across imports:** an approved property value is never overwritten automatically.

- An incoming value that differs becomes a **proposed change** in the review queue, showing old value, new value, source and import.
- Filling an empty field is automatic and logged.

This is deliberately conservative. Real prices do change, so a later rule could auto-accept small changes from a newer listing date.

## 7. Keeping a bad import from corrupting good data

- **Refuse bad files before writing anything:** unreadable files, duplicate headers, missing required columns, or two columns that mean the same field.
- **Raw records are immutable.** Each import is stored as a unit, stamped with the rules version (`fingerprint`) it ran under.
- **Golden values change only through the merge rules above**, and every change has an audit entry: what changed it (rule id or reviewer), from, to, why, and when.
- **Rollback:** undoing an import removes its records and recomputes the affected properties from the remaining records and stored review decisions.

## 8. Data quality as numbers

Two numbers per import, broken down by source and tracked week to week:

- **Arrival quality** (holds the feed accountable): % of records that arrived with no issues of any kind. Auto-fixes count against it, because the source sent the data messy.
- **Ready rate** (what we deliver): % of properties that need no human decision and have no cleared critical field. The critical fields are address, city, state, ZIP and price.

Supporting counts on the import screen: issues by rule, before vs after, and review items opened vs closed. A source whose arrival quality drops is the one to push back on.

## 9. Rules people can change

- `rules.yaml` holds the defaults: column header spellings, vocabularies, date setting, validation thresholds, merge suggestion order.
- **Planned, after the required features work:** a Rules page in the app. First a read-only view of the current rules, then editing of thresholds and city aliases. Edits will be saved to the database, checked before saving (one spelling mapped to two cities is already refused by `Rules.from_dict`), and audited.
- Each import records the rules fingerprint it used, so last week's flags stay explainable after a threshold changes.
- Planned: preview a rule change against the last import ("this would flag 14 more records") before saving.

## 10. Storage and deployment

- **Production:** Postgres on Neon, connected with the pooled connection string (hostname contains `-pooler`). Neon's Free plan suspends the database after 5 minutes idle, so SQLAlchemy uses `pool_pre_ping=True` to replace connections closed during sleep. Schema setup uses the direct (non-pooled) string.
- **Tests and local development:** SQLite. The same SQLAlchemy code runs on both; only `DATABASE_URL` changes.
- **App:** Streamlit. Its local disk is not relied on for anything that must persist.

## Not doing (yet)

- AI-assisted near-duplicate matching. The rule-based candidates in section 1 come first.
- Auto-accepting price updates across imports.
- A full ZIP reference list (section 3).
- Two-digit years and spreadsheet serial-number dates (they are flagged).
