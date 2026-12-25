# Property data cleaner

Takes messy property listings from several sources and produces data people can trust. Every row is cleaned by rules that are written down; duplicates become one property; anything a machine shouldn't decide goes to a review queue; and every change can be traced: who or what made it, from what, to what, and why.

**Live app:** https://property-cleaner-manmeet.streamlit.app/

The live app starts empty. To try it, download [data/messy-properties.csv](data/messy-properties.csv) (on GitHub, open it and click "Download raw file") and upload it on the Imports page. [data/test-unseen.csv](data/test-unseen.csv) is a second file with problems the sample doesn't have.

**Why it works the way it does:** [DECISION-LOG.md](DECISION-LOG.md) is the one-page summary. [DECISIONS.md](DECISIONS.md) has every rule, threshold and trade-off in detail, with the evidence from the sample data behind it.

## What a manager sees

**Imports.** Upload a CSV. One screen then shows:

- the **data quality score** (rows usable as sent) with its change since the last import and a trend;
- a one-sentence summary, e.g. *187 rows arrived from 5 sources and became 120 properties; 67 rows were duplicates of others. 94 are ready to use; 26 properties need a decision*;
- every problem type: found, fixed automatically, left empty or flagged, and needs a person;
- each source, worst first, compared with its previous import.

**Review queue.** One decision at a time, most important first. Each button says what it does, such as *Use $322,000 (Legacy System), suggested*, and suggestions come from each source's track record on that field. Approve, reject or edit; exclude a property that can't be fixed; side-by-side view for possible duplicates.

**Properties.** Any house's current values, which source each came from, its records exactly as received, and its full history.

**Export.** Clean data as CSV: ready properties only, or everything with its status.

**Rules.** Every limit, check and spelling in plain language, editable without code. Changes are listed in words and previewed on the last import before they're put in force, each version is kept with who and why, and any earlier version can be restored.

## How the brief's requirements are met

| Requirement | Where |
|---|---|
| Import the messy file through the product | Imports page: upload. Unreadable files, missing columns and repeated files are refused before anything is saved. |
| Report what it found, by problem type, before and after | Imports page: the found / fixed / left / needs-a-person table and the per-source table. |
| Duplicates detected and handled by an explainable rule | Same house = same standardized address + city + state (DECISIONS.md §1). Near-misses go to review, never merged automatically. |
| Human decisions land in a review queue; approve, reject or edit; persists | Review queue page. Decisions are stored with name, time and note, and later imports respect them (DECISIONS.md §11). |
| Clean data can be exported | Export page. |
| Validation and dedupe rules are tested | `tests/`: 352 tests, including an end-to-end check that all 30 reference houses come out exactly matching `data/properties.csv`. |

And the open questions: what's fixed, flagged or rejected (§2), which source wins and whether it depends on the field (§6), data quality as one number (§8), and keeping a bad import from corrupting good data (§7).

## Run it locally

Needs Python 3.10 or newer.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
```

Point it at a database, either Postgres (Neon) or a local SQLite file for a quick look:

```bash
# Option A: Neon. Copy the example and paste your POOLED connection string into it.
cp .streamlit/secrets.toml.example .streamlit/secrets.toml

# Option B: no setup at all
export DATABASE_URL="sqlite:///local.db"
```

```bash
streamlit run app.py
```

Tables are created on first start. Enter your name in the sidebar, then import `data/messy-properties.csv`.

To load the clean set as trusted reference data, import `data/properties.csv` with **This is reference data** ticked, *before* the messy file. Prices are then also checked against approved history (DECISIONS.md §5).

## Trying it on unseen data

`data/test-unseen.csv` has what the sample doesn't: different column names, new cities and states, New England and New Jersey ZIPs missing their leading 0, impossible and implausible prices, dates where day and month can't be told apart, a near-duplicate address, and a new price for a house that's already approved. `data/test-missing-address.csv` has no address column.

Import the messy file first, then `test-unseen.csv`. With the default rules, each row should do this:

| Row | What's in it | Expected |
|---|---|---|
| 1 | 14 Beacon St, Boston MA, ZIP `2108`, $1,250,000, 1,850 sqft | ZIP restored to `02108` (MA ZIPs start with 0). Price per sqft is $676, above the $600 limit tuned on the sample's markets, so **price and sqft go to review** as "numbers that don't add up". |
| 2 | Same house, different capitals and `Street`, ZIP `02108` | Merged with row 1 (two sources, one property). Its identical questions don't create extra review items. The earlier listing date (Nov 2) is kept. |
| 3 | 220 Broad St, Newark NJ, ZIP `7102`, date `03-04-2026` | ZIP restored to `07102`. "For Sale" becomes Active. The date could be Mar 4 or Apr 3, and no date in the file shows which order is used, so it **goes to review** with both readings. |
| 4 | 1 Hudson Pl, Hoboken NJ, ZIP `07030`, date `05-06-2026` | ZIP kept. "Townhome" becomes Townhouse. **Date to review**, as row 3. |
| 5 | 4410 East Camelback Road, `PHOENIX`, price `$950` | Address becomes "4410 E Camelback Rd", city "Phoenix". $950 is below the $10,000 minimum: cleared, and the house **needs a price** (review). |
| 6 | 77 W Roosevelt St, Phoenix, $25,000 with $300,000 ARV, 1,500 sqft | $25,000 passes the minimum, but it fits neither ARV nor size, and ARV fits size, so **price is cleared as the one number out of line** (review, with "Restore $25,000"). "Under Contract" becomes Pending. |
| 7 | 1800 Larimer St Apt 12b, Denver, source `Zillow Export` | Address becomes "1800 Larimer St Unit 12B". Unknown source is flagged (counts against that source's quality score) but needs no decision. **Ready.** |
| 8 | 2765 WALNUT DRIVE, dallas, Texas, $162,000, source `agent listing` | Matches the existing 2765 Walnut Dr (approved at $147,000). Price **stays $147,000** and a **proposed change** goes to review. Its later listing date is ignored (earliest wins) without a question. "agent listing" becomes Agent Spreadsheet. |
| 9 | 2658 Juniper Ct, `Ft. Worth`, same size and year as 2685 Juniper Ct | New property in Fort Worth, plus a **possible duplicate** review item pairing it with 2685 Juniper Ct (digits swapped). |
| 10 | No address | **Rejected**: can't tell which house it is. |

The report should say: *10 rows arrived from 6 sources and became 8 properties; 1 row was a duplicate of another. 1 row couldn't be matched to a house and was rejected. 1 is ready to use; 7 properties need a decision.* There should be **8 new review items** (rows 1, 3, 4, 5, 6, 8 and 9: Boston has two), data quality **20%**, and "Notes" listed as an unused column.

Then:

- Importing `test-unseen.csv` a second time is refused: already imported.
- Importing `test-missing-address.csv` is refused with *Missing required column 'address'*, and nothing is saved.
- On the **Rules** page, raising *Price per sqft, highest allowed* from 600 to 1000 and previewing shows the two Boston items going away. Put it in force, and the next import of Boston-priced data won't flag them.

`tests/test_unseen_file.py` checks every row of this table automatically.

## Tests

```bash
pytest                                   # everything, on SQLite
TEST_DATABASE_URL="postgresql://..." pytest tests/test_store.py tests/test_store_review.py
```

The second line runs the database tests on Postgres. Use a **separate Neon branch**: these tests drop and recreate tables.

## Deploy (Streamlit Community Cloud + Neon)

1. Push this repository to GitHub. `.gitignore` keeps `.streamlit/secrets.toml` out of git; check it isn't committed.
2. At [share.streamlit.io](https://share.streamlit.io): **Create app** → your repository, branch `main`, file `app.py`.
3. **Advanced settings**:
   - Python version: **3.12** (what the test suite runs on).
   - Secrets: paste `DATABASE_URL = "postgresql://..."` with your Neon **pooled** connection string.
4. Deploy. The first start creates or updates the tables.
5. Decide who can see it. An app from a public repository is public, and **anyone with the link can import files and make decisions** (there's no login; DECISIONS.md §10). To restrict it, set the app to private in its settings and invite viewers by email. Community Cloud allows one private app per account.

Community Cloud hosts apps in the US, so a US region for the Neon project keeps the two close.

## Recording the walkthrough video

`tools/walkthrough/record_walkthrough.py` records a narrated 4-minute walkthrough of the live app. Playwright drives Chromium at 1280×720, macOS `say` speaks the narration, and ffmpeg joins them into `tools/walkthrough/output/walkthrough.mp4`. The narration quotes the app's real numbers, worked out on the day of recording, so the database must start empty:

```bash
brew install ffmpeg
pip install -r tools/walkthrough/requirements.txt
python -m playwright install chromium
python -m propclean.db reset --yes          # DELETES ALL DATA in the database DATABASE_URL points to
python tools/walkthrough/record_walkthrough.py
```

Options: `--headed` to watch it run, `--voice` and `--rate` for the voice, `--url` for another copy of the app.

## Layout

```
app.py                  the Streamlit app: Imports, Review queue, Properties, Export
rules.yaml              thresholds, spellings and policies, editable without touching code
DECISION-LOG.md         the key decisions on one page
DECISIONS.md            what the system does and why, in detail
propclean/
  schema.py             reading CSVs, mapping column headers
  normalize.py          standardizing values: cities, addresses, ZIPs, numbers, dates
  validate.py           impossible values, numbers that check each other, history
  dedupe.py             grouping duplicates, merging them, finding near-duplicates
  pipeline.py           one import end to end, and its report counts
  review.py             what each review item offers, checking typed values, track records
  rules_edit.py         the Rules page: editable tables, describing changes, previews
  report.py             the sentences and tables the screens show
  store.py              the database: imports in one transaction, review actions, history
  db.py                 tables and connection settings (Postgres/Neon and SQLite)
tests/                  352 tests; the database ones also run on Postgres
tools/walkthrough/      records the narrated walkthrough video
data/                   the sample files from the brief, plus two test files (below)
```

## Known limits

- **No login.** Names are typed into the sidebar and recorded, but not verified.
- **No rollback button yet.** The design supports it: merging is repeatable from stored records and decisions (DECISIONS.md §7).
- **ZIP checks use the first digit's region,** not a full ZIP list.
- **Near-duplicate matching is rule-based.** No AI matching.
