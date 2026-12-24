# AI log

## How I used AI

I used Claude as a pair programmer for this one-day Python build. Before any code, I asked it to explore the messy file with me, so decisions came from the data; for example, the source `id` was reused across different houses, so it couldn't match records. We then built in steps, from cleaning rules and tests to deployment and a Rules page. My part was running everything myself (tests on my Mac and a Neon test branch, the live app, my phone) and sending back what I saw. I also asked for a file of unseen cases with the expected outcome for each row, so I could check the app instead of taking its word.

## Decisions I made

- Build against Neon Postgres from the start, keeping tests on SQLite.
- Use the state to work out which digit a short ZIP lost.
- Flag dates where day and month can't be told apart, instead of guessing.
- Seed price history with the reference file, and check ARV too, since it can be the typo.
- Make the limits editable without code, which became the Rules page.
- Don't compare a source that sent fewer than 5 rows.
- Record the video myself after trying an AI-generated one.

## Where AI was wrong, and testing caught it

**In the app:**
- The "Needs a person" column added up to 57 while the review queue said 26.
- A $12 price was counted as "fixed" when it had only been removed.
- Times showed Dec 24 when it was Dec 23 here.
- The queue suggested County Records' price for 4347 Ash Ave, though County was the odd one out in every price disagreement. Suggestions now come from each source's track record.
- After Claude said no reset was needed, older review items had no buttons.

**In test runs:**
- My Neon test run took 105 seconds. That showed 255 database round trips per import, which were cut to 18.
- A failing test on my Mac showed Claude had changed four files without giving them to me; after that I asked for the whole project as one zip.
- The unseen-cases file found five bugs the sample never triggered, such as a wrong "ready" count.
- Claude's own tests caught neighbours (1 Elm St / 2 Elm St) being suggested as duplicates.

**On my phone:** tables lost their first column when scrolled sideways.

## Where I questioned or pushed back

- How is a bad price decided on new data, and can the limit change without code?
- The decision document said seeding history wouldn't help, but Texas had 14 reference houses, enough for a state-level check.
- Rollback and near-duplicates were in the design but missing from the build order.
- A 1-row source showing "0%, worse by 74 points" was unfair.
- I asked Claude to check our work against the brief's floor: the mobile layout had never been checked, and the decision log was far longer than a page.

## What I learned

AI was fast at building, but the bugs that mattered were found by running the app myself, on real and unseen data, and by asking whether the numbers added up.
