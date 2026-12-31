# Critique: Safe reconcile, non-blocking API, usable keyword chunk search

**Reviewed:** `docs/plans/sync-and-search-reliability-plan.md` (plan date 2026-12-31)  
**Reviewer date:** 2026-12-31  
**Plan author model:** anthropic/claude-opus-5-6  
**Reviewer model:** deepseek/deepseek-flash  
**Sources cross-checked:** `api/services/file_sync.py`, `api/services/source_watcher.py`, `api/services/sync_state.py`, `api/services/hierarchy_labels.py`, `api/services/regex_classifier.py`, `api/routers/{entries,files,search,references,interactions,pipeline,admin,stats,classifications,summarize,pubmed,icd11,sources}.py`, `api/main.py`, `api/config.py`, `api/database.py`, `config/__init__.py`, `config/discover_sources.py`, `config/sources.yaml`, `search/chunks.py`, `search/rag.py`, `database/schema.sql`, `database/models.py`, `tests/test_chunk_keyword_mode.py`, `tests/test_ingest_ondemand.py`, `tests/conftest.py`, `ui/src/routes/+page.svelte`, `ui/src/lib/api.ts`, `CHANGELOG.md`, `AGENTS.md`, local Postgres (`chunks` table, `pg_indexes`), `load_sources()` executed against a stub content root, `uv run --extra test pytest -q`, an AST scan of `api/routers/*.py`, `git status`.

---

## Summary verdict

The diagnosis is real and the direction is right: putting the deletion guard *after* rename pairing is the correct seam, the 22-handler list is exactly right (AST-verified), the watcher `_processed_files` bug is real, and any-word tsquery with `has_quote?` fallback is a sound idea that actually finds the plan's own test guideline. There are no architectural blockers and no reason to park the plan.

But several implementation-level details are wrong or unspecified in ways that would either fail at runtime (the tsquery expression cannot be a `CROSS JOIN` item), silently defeat the guard's own edge case (the folder-availability predicate doesn't match the scanner's filter), or leave the stated duplicate-entry risk open (lock lifecycle + the watcher writer). The plan's keyword-search latency evidence also looks understated because it counted one statement, not the two the endpoint actually runs.

| Severity | Count | Summary |
|----------|-------|---------|
| 🔴 Blocker | 0 | — |
| 🟠 Bug | 3 | tsquery SQL shape fails to parse; lock lifecycle unspecified (leak / wrong `running` flag); guard predicate ≠ scanner predicate |
| 🟡 Inconsistency | 5 | Hard-coded "first component" vs configurable source roots; subfolder loss unprotected; lock rationale ignores existing startup/watcher threads; `success` semantics changed silently; latency evidence counts one of two statements |
| 🔵 Missing | 6 | Watcher↔reconcile duplicate race still open; RAG not evaluated; VPS index/`count` pre-check; `classify_all` still blocks the loop; test sleeps; pool saturation failure mode |

---

## 1. Blockers

None found. Every step is implementable with the existing code and dependencies.

---

## 2. Bugs

### U1 — The stated tsquery expression cannot be used as a `CROSS JOIN` item (Postgres syntax error)

**Problem:** Step 4 says to build the tsquery as `replace(plainto_tsquery('german', :query)::text, '&', '|')::tsquery` and to "keep the scalar alias `q`". The current SQL (`search/chunks.py:116-119`) joins a *function call* (`websearch_to_tsquery(...) q`), which is a valid table expression. A cast expression is not: running
`SELECT count(*) FROM chunks c CROSS JOIN replace(plainto_tsquery('german', :query)::text, '&', '|')::tsquery q WHERE ...`
against the local DB returns `psycopg.errors.SyntaxError: syntax error at or near "::"`.
Also, `tests/test_chunk_keyword_mode.py::TestKeywordSearchSQL` only inspects SQL **text** through a `FakeDB` (it never executes the statement), so a broken expression passes the unit test and only shows up in the step-5 live check.

**Impact:** The core keyword change fails with a 500 on first call if the expression is copied as written; the unit check cannot catch it.

**Fix:** Use a function call so the join shape and the scalar alias stay intact:
`CROSS JOIN to_tsquery('german', replace(plainto_tsquery('german', :query)::text, '&', '|')) q`
(verified on the local 594,079-row `chunks` table: parses, `c.search_vector @@ q` / `ts_rank(c.search_vector, q)` still readable, existing test's assertions still hold; for the plan's own question "Wie lange antikoagulieren nach Lungenembolie?" the top 10 is 065-002 at #1 and 8× more 065-002, 1× 057-016). Edge cases verified too: stopword-only queries give an empty tsquery (`''`, no error), the `"`-branch keeps `websearch_to_tsquery`.

### U2 — Lock lifecycle is unspecified; two concrete failure modes follow

**Problem:** Step 2 says only "a module-level `threading.Lock`, acquired without blocking by `run_sync` and `trigger_lightweight_sync`. If taken, raise `RuntimeError`." Two places in the code make the ordering matter:
- `run_sync` (`file_sync.py:613-706`) sets `sync_state.set_running(True)` as its first statement and `set_running(False)` in `finally`. If the busy-check / raise happens after that first statement (e.g. inside the `try`), the *second* caller's `finally` clears `running` while the first sync is still working — `/files/admin/sync-status.running` then lies (`api/services/sync_state.py`).
- `trigger_lightweight_sync` (`files.py:407-507`) has an **early `return`** on commit failure (~`files.py:485-492`). A lock acquired at function entry and released at the end (no `try/finally`) leaks permanently: every later sync (manual, lightweight, startup reconcile) fails with "Synchronisierung läuft bereits" until the API restarts.

**Impact:** Either a permanently stuck sync or a wrong `running` flag — both are operational bugs that survive the test suite (the plan's test only holds the lock and asserts nothing is written).

**Fix:** State the contract explicitly: acquire the lock as the very first action (before `set_running(True)`); never touch `sync_state` on a failed acquire; release in a `finally` (or use `with`); in `trigger_lightweight_sync`, wrap the whole body, including the commit-error return, so the lock is always released.

### U3 — The guard's "folder is available" predicate does not match what the scanner considers a file

**Problem:** Step 1 defines availability as "contains at least one file with a suffix in `SUPPORTED_EXTENSIONS`". `scan_source_folders` (`file_sync.py:214-240`) additionally skips any path with a dot-prefixed component (rsync temp files, editor temp files) and only counts files it could hash. A folder holding only `.tmp`/dot files (e.g. rsync mid-flight, or a folder whose real files were just removed and only the hidden temp remains) would be judged "available" by the guard, so the very entries the guard should protect are deleted, because the scan saw no supported files.

**Impact:** Guard defeats itself in exactly the transient-rsync state it exists for. Silent entry loss.

**Fix:** Reuse the scanner's predicate (same extension set *and* dot-part skip; ideally one shared helper used by both `scan_source_folders` and `split_deletable`), and short-circuit on the first match so the check is an `os.scandir`-style walk that stops early, not a full `rglob` of a 2 000-file folder.

---

## 3. Inconsistencies

### I1 — "First path component below `get_content_root()`" is a hard-coded assumption about configurable source roots

**Problem:** `load_sources()` (`config/__init__.py:140-210`) resolves each `source.path` / `additional_paths` entry via `_resolve_content_path`, which accepts **absolute** paths and multi-segment relative paths, and `find_source_for_file` (`hierarchy_labels.py:89-114`) already returns the resolved source root (deepest match). Verified with a stub content root that *today's* config resolves to 12 top-level paths plus `Fortbildung` additional paths (`Fortbildung 2025/2026`) — so the heuristic happens to fit the current YAML. But the plan says "Entries outside the content root are kept", which turns any entry under an absolute-path source (legal per `_resolve_content_path`) into a permanent zombie that reconcile will never clean; and a future multi-segment source path would break the guard silently.

**Fix:** Build the folder→roots map once per call from `load_sources()` (main + `additional_paths`), and treat an entry as guardable when its path resolves under one of them. Same cost ("each folder once per call"), correct for any config, and uses existing helpers instead of a new path convention.

### I2 — Only whole source folders are protected; a vanished *subfolder* still deletes its entries

**Problem:** Step 1's guard is top-level: `5_Fächer` still holds files when `5_Fächer/Kardiologie` (or `2_Notfall/00_Notfall_SOPs/md`) disappears, so all entries from that subfolder are deleted. The corpus is pushed by an hourly rsync mirror; a partially populated mirror (subfolder missing while the parent has other files) is the realistic failure mode, and the plan protects only one of the two shapes.

**Fix:** Add a second cheap signal: keep an entry when its **immediate parent directory** does not exist (a missing parent is evidence of a missing subtree, not a deleted file). Keep the delete for "parent exists, file gone". Costs one `Path(entry.source_path).parent.is_dir()` per candidate; needs no new scans.

### I3 — Lock rationale ignores writers that already run in parallel today

**Problem:** Step 2 says "Today the event loop happens to serialize manual syncs. Step 3 removes that". Only the two HTTP endpoints are serialized. `api/main.py:59` already runs `run_sync` in a separate `startup-reconcile` thread, and the watcher thread (`source_watcher.py` `_upsert` → `sync_new_file`/`sync_modified_file`) writes entries independently. So overlapping `run_sync`s were possible before step 3, and the lock is needed regardless; conversely, the lock does not cover those writers (see M1).

**Fix:** Correct the rationale; state the lock's scope as "the two HTTP-triggered sync paths plus whatever calls `run_sync` in-process (`main._startup_reconcile`)", and handle the watcher writer separately (M1).

### I4 — Reporting kept folders in `SyncResult.errors` flips `success` to False on a clean reconcile

**Problem:** `SyncResult.success` is `len(errors) == 0` (`file_sync.py:101-110`). `trigger_manual_sync` returns `success=False, message="Sync completed with N errors"` whenever `errors` is non-empty (`files.py:379-392`), and the dashboard renders that result box with the error style (`ui/src/routes/+page.svelte:165-176`). So a permanently empty or missing source folder makes every manual sync show a red "errors" result, and `sync_state.errors` keeps the message in `/files/admin/sync-status` (`sync_errors`). The German kept message (`"<n> Einträge behalten: …"`) also ends up inside an English summary string.

**Impact:** Users and operators learn to ignore the error state — the very signal that should mean "reconcile is broken".

**Fix:** Decide explicitly. Either accept it (say so in the plan, and pick one language for the message) or keep kept-folder counts separate (log + an in-memory field) and leave `errors` for real failures. This does not require an API contract change either way.

### I5 — Keyword latency evidence counts one statement; the endpoint runs two

**Problem:** `_keyword_search_chunks` runs a `SELECT … LIMIT` **and** `SELECT count(*)` over the same `WHERE` (`search/chunks.py:127-146`). The plan's "median 1.8 s, at most 5.1 s" does not say whether that is one statement. Measured here (local 594,079 chunks, `pg_indexes` shows only `chunks_pkey` and `idx_chunks_source` — **no** GIN index on `search_vector`, matching the plan): OR `count(*)` = 3.49 s, OR top-20 (warm-ish) = 5.99 s → ~9.5 s for a single `/search/chunks` request. The VPS revert threshold (10 s) sits right at this number.

**Fix:** Measure and state both statements; consider not running `count(*)` for the chunk endpoint when pagination does not need the true total (the UI consumes `total` only for display, `ui/src/lib/api.ts`), or compute it capped.

---

## 4. Missing / omissions

### M1 — The duplicate-entry race the lock is meant to close stays open for the watcher

**Problem:** `sync_new_file` only adopts a stale entry at a **different** path (`file_sync.py:518-545`), then calls `ingest_file(path)` with `entry=None` → `_link_only_index` / `_create_entry_from_result` insert a new row for `source_path=str(path)` without checking whether a row for that exact path already exists. `source_path` has no unique constraint (`database/models.py:253`, `database/schema.sql:115` — verified). If the watcher ingests a newly created file between `detect_changes()` and the reconcile's new-file loop, reconcile inserts a second entry for the same path.

**Impact:** Exactly the duplicate-entry failure the plan says the lock prevents, via a different writer. Happens during rsync windows (files appearing while a manual sync runs).

**Fix:** Make the create path check by path first (look up an existing entry for `str(path)` and route to `sync_modified_file`, or fold the lookup into `ingest_file`). Small, inside the allowed file `api/services/file_sync.py`.

### M2 — RAG uses the same `search_chunks` and is not evaluated

**Problem:** `search/rag.py:149` calls `search_chunks(query, db, limit=top_k, offset=0)` with `TOP_K = 6`. Any-word matching changes what the 9B model is fed: 6 loosely OR-matched passages instead of the strict AND set (local: 16,320 hits for the sample question). The plan's evidence only measures "expected guideline in top 6" for the chunk list endpoint, never an answer.

**Impact:** `/search/chunks/rag` answers may degrade (more noise in the prompt, more confident wrong answers) while the chunk list looks better.

**Fix:** Either evaluate 3–4 RAG questions before/after, or use two-stage retrieval: AND first; only if it returns fewer than `limit` hits, fall back to OR (this keeps precision for the 6/16 already-working questions and improves the 10 empty ones).

### M3 — No VPS pre-deploy check for the GIN index (and the `count` statement)

**Problem:** `CHANGELOG.md` / `AGENTS.md` say the VPS gets a pre-computed `search_vector` + GIN index (deploy slice 4b), but the plan neither verifies that this is true on the VPS nor mentions the extra `count(*)` query there. The plan's mitigation is a post-deploy revert after timing one question.

**Fix:** Add a read-only pre-check to step 5: `SELECT indexname, indexdef FROM pg_indexes WHERE tablename='chunks'` on the VPS; if no GIN index on `search_vector` exists, stop before enabling the OR change. Time both the `SELECT` and the `count(*)` for three questions.

### M4 — Another event-loop blocker remains outside the 22 handlers

**Problem:** `api/routers/admin.py:25` `classify_from_filename` awaits `RegexClassifier.classify_all` (`api/services/regex_classifier.py:118`), which is `async def` but does synchronous SQLAlchemy queries/writes per entry across up to ~2,865 rows inside the loop. It can still stall `/health` for seconds; the plan's goal ("stop one slow request from freezing the API") is therefore only partially met. `summarize.py` and `pubmed.py` are fine (`await asyncio.to_thread(...)`, `await client.get`).

**Fix:** Out of scope for this change is acceptable, but name it: either wrap `classify_all` in `asyncio.to_thread` later or note it as a follow-up in the plan's non-goals.

### M5 — Watcher regression test will sleep ~2.5 s unless the constants are stubbed

**Problem:** `source_watcher.py` `SETTLE_SECONDS = 0.5` and `DELETE_GRACE_SECONDS = 2.0` are applied inside `_upsert` / `on_deleted`. Success criterion 9 (create → delete → create, ingest twice) drives those paths; the test will take ≥ 2.5 s per run unless the constants are monkeypatched.

**Fix:** Say in the test plan that the sleeps are monkeypatched (this is the kind of test the suite keeps fast, currently 97 tests in ~1 s).

### M6 — Pool saturation after step 3 (accepted risk, but name the failure mode)

**Problem:** Step 3 moves 22 handlers from the event loop into AnyIO's default 40-thread pool, each request holding a `get_db` session. `engine` is `pool_size=5, max_overflow=10` → 15 connections (`api/database.py:19-24`). More than 15 concurrent slow requests (e.g. chunk searches against a 60 s embedding timeout, `search/chunks.py:74`) wait on the pool (default 30 s) and then raise `QueuePool` timeout → 500. The plan's "Fine for a few users" is plausible for 2–3 WireGuard peers, but the concrete failure mode (15 concurrent slow requests, 30 s wait, 500) should be written down so the limit is a decision, not a surprise.

**Fix:** State the numbers in Risks; optionally size the pool or the thread limiter, or keep `search_chunks_endpoint` concurrency bounded.

---

## 5. What the plan gets right

| Decision | Assessment |
|----------|------------|
| Deletion guard placed after rename pairing, before the delete loop | ✅ Correct: folder renames keep entry IDs; earlier would break renames (`file_sync.py:645-665` pairing happens first). |
| `split_deletable` reused in `trigger_lightweight_sync`'s own delete loop | ✅ That loop (`files.py:498-512`) is a separate copy of the unsafe `not Path(...).exists()` check and would otherwise stay a back door. |
| Treat kept rows as recoverable, lost manual tags as not | ✅ Sound trade-off; documented in Risks. |
| Removing `_processed_files` / `_should_process` / `_mark_processed` from the watcher | ✅ Verified bug: `on_created` skips a re-created path forever because the set never expires; a repeated create now takes the existing-entry update path (`_upsert`, `source_watcher.py:150-176`), same as `on_modified`. |
| Changing 22 no-`await` `async def` handlers to `def` | ✅ AST-verified exactly 22, no others in any router; the sync-`def` + `Depends(get_db)` pattern is already in production (`stats.py`, `classifications.py`), `get_db` creates a session per request (`api/database.py:35-43`), and `async def`→`def` does not change the OpenAPI schema. |
| Thread-safety checks for `_load` (`lru_cache`, own SQLite conn opened/closed inside the call, `mode=ro`) and `process_uploaded_file` (`file.file`) | ✅ Verified in code. |
| No new dependency, no schema change, no contract change | ✅ Consistent with the constraints; `httpx.ASGITransport` is already available (`httpx` is imported by `search/chunks.py`). |
| Keeping the user's uncommitted files out of the change's commit | ✅ `git status` confirms the six files are modified and uncommitted. |
| Keeping the scalar alias `q` and reusing the existing test | ✅ Existing structural test asserts `c.search_vector @@ q` and `ts_rank(c.search_vector, q)` in both queries; the fix in U1 preserves it. |
| VPS risk acknowledged with a revert threshold | ✅ Honest, though see M3/I5. |

---

## 6. Codebase facts verified

| Claim in plan | Verified against | Result |
|---------------|------------------|--------|
| 22 route handlers contain no `await`: entries 8, files 7, search 3, references 2, interactions 1, pipeline 1 | AST scan of `api/routers/*.py` | ✅ Exactly those 22; no other router has an `async def` handler without `await` |
| `get_db` yields one session per request | `api/database.py:35-43` | ✅ |
| Pool 15 connections, thread pool 40 | `api/database.py:19-24` (`pool_size=5, max_overflow=10`), AnyIO default | ✅ |
| `source_path` has no unique constraint | `database/schema.sql:115`, `database/models.py:253` | ✅ |
| Existing test protects scalar alias `q` | `tests/test_chunk_keyword_mode.py::TestKeywordSearchSQL` | ✅ (but see U1: FakeDB does not execute SQL) |
| `interactions._load` opens/closes its SQLite connection inside one cached call | `api/routers/interactions.py:46-63` | ✅ (`lru_cache`, read-only URI, `finally: db.close()`) |
| `process_uploaded_file` uses synchronous `file.file` | `api/routers/pipeline.py` | ✅ |
| Content root missing → `FileNotFoundError`, nothing deleted | `config/discover_sources.py` `iterdir()` + `load_sources()`; ran `load_sources()` with `MEDWISS_CONTENT_ROOT` pointed at a nonexistent dir | ✅ `FileNotFoundError [Errno 2]` |
| Source folder = first path component below content root (for today's config) | `load_sources()` against a stub content root | ✅ 12 top-level paths (`1_SOPs … Fortbildungen`, `Fortbildung 2024` + additional `2025/2026`) — heuristic fits today, see I1 |
| `trigger_lightweight_sync` has its own delete loop | `api/routers/files.py:498-512` | ✅ |
| Watcher `_processed_files` never expires | `api/services/source_watcher.py:83-99, 170-171` | ✅ |
| The unused import after removing `_processed_files` | `from typing import Optional, Set` (`source_watcher.py:17`); `Set` used only there | ✅ (only `Set` becomes unused; `Optional` is still used) |
| Baseline: `uv run --extra test pytest` 97 passed | ran it | ✅ 97 passed, 1.09 s |
| Local chunks ~594k, no GIN index on `search_vector` | `pg_indexes` + `count(*)` on local DB | ✅ 594,079 rows, only `chunks_pkey` + `idx_chunks_source`; `search_vector` populated for all rows |
| Any-word matching finds 065-002 in top 6 for the sample question | ran the OR query on local DB | ✅ top-1 is `065-002l` p.153; 8 of top 10 are `065-002l` |
| `replace(...)::tsquery` as a `CROSS JOIN` item | ran it on local DB | ❌ `syntax error at or near "::"` (U1) |
| Keyword search latency 1.8 s median / 5.1 s max (no GIN) | measured one question locally | ⚠️ `count(*)` 3.49 s + top-20 5.99 s ≈ 9.5 s; plan likely counted one statement (I5) |
| RAG shares `search_chunks` | `search/rag.py:149` (`TOP_K = 6`) | ✅ affected, not covered (M2) |
| `docs/plans/access-control-plan.md` exists (non-goal) | file present | ✅ |
| User's uncommitted work in the named files | `git status` | ✅ six files modified and uncommitted |

---

## 7. Recommended plan revisions (priority order)

1. **Fix step 1 (guard) predicates and roots** — derive roots from `load_sources()` (main + `additional_paths`) instead of "first component" (I1), reuse `scan_source_folders`' filter incl. dot-part skip with a short-circuit (U3), and keep entries whose immediate parent directory is missing (I2).
2. **Fix step 4 SQL shape** — use `CROSS JOIN to_tsquery('german', replace(plainto_tsquery('german', :query)::text, '&', '|')) q`; state that the existing structural test cannot catch a SQL syntax error, so the step-5 live call is mandatory (U1).
3. **Specify step 2 lock lifecycle** — acquire before `set_running(True)`, never touch `sync_state` on a failed acquire, release in `finally` around the whole of `trigger_lightweight_sync` including its commit-error early return (U2); correct the rationale about pre-existing parallel writers (I3).
4. **Close the duplicate-entry path for the watcher writer** — path-existence check (or upsert) in `ingest_file`/`sync_new_file` (M1).
5. **Decide the `success` semantics for kept folders** — report in `errors` (accept red UI) or keep a separate count; pick one message language (I4).
6. **RAG decision** — evaluate 3–4 RAG questions, or two-stage AND-then-OR retrieval (M2).
7. **Measurement plan** — time both statements, not one (I5); add the VPS `pg_indexes` pre-check before enabling OR (M3); write down the pool-saturation failure mode (M6).
8. **Test notes** — monkeypatch `SETTLE_SECONDS` / `DELETE_GRACE_SECONDS` for the watcher test (M5); add one test that executes the generated SQL against a real/stub Postgres-compatible path if practical (U1).
9. **Non-goals** — name `Admin → Klassifizieren` (`classify_all`) as a known remaining loop blocker (M4).

---

## 8. Conclusion

**Revise before implement.** No architectural rework, no blockers: the plan is small and mostly right, and the core ideas (guard after rename pairing, one sync at a time, `async def`→`def`, quote-aware OR tsquery, dropping `_processed_files`) are verified against the code. Revisions 1–4 are required before coding, because as written the guard can still lose entries (U3/I2), the keyword change will not parse (U1), and the lock can leak or lie (U2). Revisions 5–9 are decisions/evidence the plan should carry so that the trade-offs are explicit.
