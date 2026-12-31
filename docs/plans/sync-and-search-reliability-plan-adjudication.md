# Adjudication: Safe reconcile, non-blocking API, usable keyword chunk search

**Plan:** `docs/plans/sync-and-search-reliability-plan.md`
**Critique:** `docs/plans/sync-and-search-reliability-plan-critique.md`
**Date:** 2026-12-31
**Round:** 1

| ID | Title | Decision | Response |
|----|-------|----------|----------|
| U1 | tsquery cast invalid after `CROSS JOIN` | accept | Problem is real; different fix. The proposed `to_tsquery('german', …)` stems twice: "zeitfen" → "zeitf", "erwachs" → "erwach" (checked on the local DB, 2 of 16 questions changed). Use a subquery that exposes `q`. |
| U2 | Lock lifecycle unspecified | accept | Step 2 now fixes the order, the `finally` release and the early return; two criteria added. |
| U3 | Guard and scanner disagree on what a file is | accept | One shared helper; dot-file case added to the tests. |
| I1 | "First path component" is hard-coded | wontfix | Deriving roots from `load_sources()` breaks the guard: with a stub root, removing the auto-discovered `10_Bücher` also removed it from the list. No configured source is absolute or nested today. |
| I2 | A vanished subfolder still deletes entries | wontfix | Inside an available source folder, a missing subfolder is a normal deletion. Keeping those entries would leave stale rows after everyday clean-ups. The mirror's rsync deletes only what is gone at the source. |
| I3 | Lock rationale incomplete | accept | Startup thread named; watcher handled under M1. |
| I4 | Kept folders flip `success` to false | accept | Kept as a deliberate signal, and the message now names the folder. |
| I5 | Latency evidence counts one of two statements | accept | Re-measured: search median 0.84 s, count median 0.83 s. Count capped at 1,000. |
| M1 | Watcher can still create duplicates | accept | `sync_new_file` looks up the path first. Remaining window named. |
| M2 | RAG not evaluated | accept | Risk and a user check after deploy added. Two-stage search (all words, then any word) rejected: hits in the top 6 were equal (16/16), MRR 0.82 vs 0.79 on 16 questions, for an extra branch. |
| M3 | No GIN index check on the VPS | accept | Required before deploying that step. |
| M4 | `classify_all` still blocks | accept | Confirmed; named as a non-goal. |
| M5 | Watcher test would sleep | accept | Constants patched to 0. |
| M6 | Pool exhaustion mode | accept | Failure mode written down. |

## Counts

| Decision | Count |
|----------|-------|
| accept | 12 |
| wontfix | 2 |
| needs-you | 0 |

## Plan edits this round

- Evidence, non-goals and success criteria: I4, I5, M1, M4, U2, U3
- Step 1: I1 (reason recorded), I4, U3
- Step 2: I3, M1, U2
- Step 4: I5, M5, U1
- Step 5 and risks: I5, M2, M3, M6, U1
