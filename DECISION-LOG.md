# Decision log

Full reasoning and evidence: [DECISIONS.md](DECISIONS.md), section numbers in brackets.

**1. A house is its standardized address + city + state** [§1]. The source's `id` is reused across unrelated houses (P031 is three houses in three cities), and building details repeat across addresses, so neither is used. Result: 187 rows → 120 houses, matching all 30 reference houses.

**2. Near-duplicates are suggested, never merged automatically** [§1]. 3954 vs 3945 Magnolia St could be a typo or a neighbour, so a person decides, once. Pairs whose known sqft, year, beds or baths differ aren't suggested. Trade-off: a real duplicate that also has a typo in its building details (sqft 2630 vs 2360) won't be suggested; I accepted that to keep neighbours out of the queue.

**3. Fix what loses nothing, clear what's impossible, ask about the rest, reject only what can't be identified** [§2]. Casing, spellings, `$144,000.0` and ZIP+4 are fixed. A $12 price is cleared and the house goes to review. Only a row with no usable address is rejected; a bad value never rejects a house.

**4. Plausibility uses three checks, cheapest first** [§5]. Fixed limits catch the impossible. Checks between numbers (price vs ARV, size, rent) find the one value that doesn't fit, or ask. History means *approved* data, never the file being checked.

**5. When sources disagree, the majority wins per field; a tie goes to a person** [§6]. County Records was the odd one out in all 3 real price conflicts, so no source is trusted by default. Suggestions come from each source's track record on that field. For listing dates, the earliest wins.

**6. Approved values are never overwritten silently** [§6]. A new import's different value becomes a proposed change. A question already answered isn't asked again.

**7. Ambiguous dates are settled by evidence, not guessed** [§4]. `05-04-2026` is read day-first only if other dates in the same import prove that order and none contradict it; otherwise both readings go to review.

**8. A truncated ZIP's state decides which digit is missing** [§3]. MA `2108` lost its leading zero (fixed to `02108`); MO `6414` lost its last digit (review, with the 10 candidates).

**9. A bad import can't corrupt good data** [§7]. Unreadable files, missing columns and repeated files are refused before anything is saved. Each import is one transaction; raw rows are never changed.

**10. Postgres on Neon from day one** [§12]. So database problems show up while building, not at deploy time. Testing on Neon early found imports making 255 round trips (about 25 seconds per upload); batching cut it to 18.

**11. Data quality is one number: rows usable as sent** [§8]. Formatting fixes don't count against a source (sources score 74–86% on the sample). Under 5 rows, a source or file isn't compared, so one bad row can't read as a collapse.

**12. Every change explains itself** [§7, §11]. Who or what (person or rules version), field, from, to, why. Each house's page shows its full history.

**13. People can change the rules, with a reason and a preview** [§9]. Changes apply from then on; every version is kept and restorable. The $600/sqft limit learned here flags normal Boston prices: a Rules page job.

**Deliberately not built:**
- **AI matching.** Rule-based matching gives a clear reason for every suggestion, always gives the same answer and is fully tested, which matters when every change must be explainable. Trade-off: it misses duplicates written very differently ("MLK Blvd" vs "Martin Luther King Jr Blvd"). AI could suggest those later, with a person still confirming.
- **A rollback button.** The merge can be replayed from stored records, so it can be added.
- **Login.** Names are recorded, not verified.

**How it was checked:**
- 352 tests, the database ones also on Postgres.
- An end-to-end test reproduces the 30 reference houses field for field.
- A file of unseen cases found five bugs the sample never triggered, now fixed.
