# Property data cleaner

Takes messy property listings from several sources and produces data people can trust. Every row is cleaned by rules that are written down; duplicates become one property; anything a machine shouldn't decide goes to a review queue; and every change can be traced: who or what made it, from what, to what, and why.

**Live app:** `https://property-cleaner-manmeet.streamlit.app/` (replace after deploying)

**Why it works the way it does:** [DECISIONS.md](DECISIONS.md). Every rule, threshold and trade-off, with the evidence from the sample data behind it.

## What a manager sees

**Imports.** Upload a CSV. One screen then shows:

- the **data quality score** (rows usable as sent) with its change since the last import and a trend;
- a one-sentence summary, e.g. *187 rows arrived from 5 sources and became 120 properties; 67 rows were duplicates of others. 94 are ready to use; 26 properties need a decision*;
- every problem type: found, fixed automatically, left empty or flagged, and needs a person;
- each source, worst first, compared with its previous import.

**Review queue.** One decision at a time, most important first. Each button says what it does, such as *Use $322,000 (Legacy System), suggested*, and suggestions come from each source's track record on that field. Approve, reject or edit; exclude a property that can't be fixed; side-by-side view for possible duplicates.

**Properties.** Any house's current values, which source each came from, its records exactly as received, and its full history.

**Export.** Clean data as CSV: ready properties only, or everything with its status.

## How the brief's requirements are met

| Requirement | Where |
|---|---|
| Import the messy file through the product | Imports page: upload. Unreadable files, missing columns and repeated files are refused before anything is saved. |
| Report what it found, by problem type, before and after | Imports page: the found / fixed / left / needs-a-person table and the per-source table. |
| Duplicates detected and handled by an explainable rule | Same house = same standardized address + city + state (DECISIONS.md §1). Near-misses go to review, never merged automatically. |
| Human decisions land in a review queue; approve, reject or edit; persists | Review queue page. Decisions are stored with name, time and note, and later imports respect them (DECISIONS.md §11). |
| Clean data can be exported | Export page. |
| Validation and dedupe rules are tested | `tests/`: 299 tests, including an end-to-end check that all 30 reference houses come out exactly matching `data/properties.csv`. |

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

## Layout

```
app.py                  the Streamlit app: Imports, Review queue, Properties, Export
rules.yaml              thresholds, spellings and policies, editable without touching code
DECISIONS.md            what the system does and why
propclean/
  schema.py             reading CSVs, mapping column headers
  normalize.py          standardizing values: cities, addresses, ZIPs, numbers, dates
  validate.py           impossible values, numbers that check each other, history
  dedupe.py             grouping duplicates, merging them, finding near-duplicates
  pipeline.py           one import end to end, and its report counts
  review.py             what each review item offers, checking typed values, track records
  report.py             the sentences and tables the screens show
  store.py              the database: imports in one transaction, review actions, history
  db.py                 tables and connection settings (Postgres/Neon and SQLite)
tests/                  299 tests; the database ones also run on Postgres
data/                   the sample files from the brief
```

## Known limits

- **No login.** Names are typed into the sidebar and recorded, but not verified.
- **No rollback button yet.** The design supports it: merging is repeatable from stored records and decisions (DECISIONS.md §7).
- **Rules are edited in `rules.yaml`,** not yet from a page in the app.
- **ZIP checks use the first digit's region,** not a full ZIP list.
- **Near-duplicate matching is rule-based.** No AI matching.
