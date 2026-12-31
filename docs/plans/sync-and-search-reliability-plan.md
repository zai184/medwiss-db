# Safe reconcile, non-blocking API, usable keyword chunk search

**Loop:** small-change (Weight A)
**Status:** implemented, except any-word chunk search (withdrawn, see Notes)
**Date:** 2026-12-31
**Author model:** anthropic/claude-opus-5-6

## Goal

Stop reconcile from deleting entries when a source folder is unavailable, stop one slow request from freezing the API, make natural questions work in keyword chunk search, and index files that are restored to a path seen before.

## Evidence (2026-12-31, local instance)

| Problem | Observation |
|---|---|
| Reconcile deletes | Mock DB, 5 entries: empty content root → 5 deleted; one missing source folder → 5 deleted; content root missing → `FileNotFoundError`, 0 deleted |
| Blocked API | `/health` took 21.5 s during one `/search/chunks` call, 2 ms idle |
| Keyword chunk search | 16 clinical questions, expected guideline in top 6: all words 5/16 (10 with no result), any word 15/16 and 16/16 in two runs (rank ties) |
| Watcher | Two create events for one path → one ingest; `_processed_files` never expires |

## Constraints

- No schema, API contract or dependency change. `./scripts/gen-api.sh` must produce no diff.
- Source files stay read-only to the app.
- `api/services/file_sync.py`, `api/config.py`, `api/database.py`, `tests/test_ingest_ondemand.py`, `AGENTS.md` and `CHANGELOG.md` already hold uncommitted work by the user. Keep it; do not mix it into this change's commit.

## Skills

- Steps 1–4: `cod-test-driven-development`

## Files allowed

- `api/services/file_sync.py`
- `api/services/source_watcher.py`
- `api/routers/entries.py`, `files.py`, `interactions.py`, `pipeline.py`, `references.py`, `search.py`
- `search/chunks.py`
- `tests/test_sync_guard.py` (new), `tests/test_api_nonblocking.py` (new), `tests/test_chunk_keyword_mode.py`
- `AGENTS.md`, `CHANGELOG.md`

## Files forbidden

- `database/`, `alembic/`, `contracts/`, `ui/`

## Non-goals

- Access control: planned separately.
- Expired guidelines, incremental guideline import, `halfvec` index, PDF text extraction, merging the schema sources: separate plans.
- Guarding live watcher deletes. Those come from real delete events, not from absence.
- `POST /admin/classify-from-filename`. It is `async` but does synchronous database work, so it still blocks the API while it runs. It is a rare, manual admin action.

## Success criteria

- [x] WHEN a source folder is missing or holds no file the scanner would index, reconcile SHALL keep that folder's entries and report the folder in `SyncResult.errors` → check: `tests/test_sync_guard.py`, cases empty root, one missing folder, and a folder holding only dot-files
- [x] WHEN a manual sync keeps entries, its response message SHALL name the folder → check: `tests/test_sync_guard.py`
- [x] WHEN one file is gone but its source folder still holds supported files, reconcile SHALL delete that entry → check: `tests/test_sync_guard.py`
- [x] WHEN a source folder is renamed, reconcile SHALL move its entries by hash and keep their IDs → check: `tests/test_sync_guard.py`
- [x] WHEN `POST /files/sync` runs with a source folder missing, it SHALL keep that folder's entries → check: `tests/test_sync_guard.py`
- [x] WHEN a sync starts while another runs, the second SHALL change nothing, report that a sync is running, and leave the `running` status true → check: `tests/test_sync_guard.py`
- [x] WHEN a sync fails, including a failed commit in `POST /files/sync`, the next sync SHALL be able to start → check: `tests/test_sync_guard.py`
- [x] WHEN the watcher has already created an entry for a path, `sync_new_file` SHALL update it instead of adding a second one → check: `tests/test_sync_guard.py`
- [x] WHEN a chunk search is slow, `/health` SHALL answer in under 0.5 s → check: `tests/test_api_nonblocking.py`
- [ ] (withdrawn) WHEN a question has no quotes, keyword chunk search SHALL match any of its words, ranked by `ts_rank` → check: `tests/test_chunk_keyword_mode.py` and the live check in step 5
- [ ] (withdrawn) WHEN a query contains `"`, keyword chunk search SHALL keep today's `websearch_to_tsquery` semantics → check: `tests/test_chunk_keyword_mode.py`
- [x] WHEN a file is created, deleted and created again at one path, the watcher SHALL ingest it both times → check: `tests/test_sync_guard.py`
- [x] `uv run --extra test pytest` passes (baseline: 97 passed); `./scripts/gen-api.sh` leaves `contracts/` and `api-types.d.ts` unchanged

## Approach

1. **Deletion guard** (`file_sync.py`)
   - Add `split_deletable(entries) -> (deletable, kept)` to `FileSyncService`. `kept` maps folder name to entry count.
   - An entry's source folder is the first path component below `get_content_root()`. Do not derive it from `load_sources()`: an auto-discovered folder such as `10_Bücher` drops out of that list when it vanishes, which is the case to protect. Entries outside the content root are kept.
   - Move the scanner's file test (regular file, no dot-component, supported suffix) into one helper used by `scan_source_folders` and the guard. A folder is available when one file passes; stop at the first match and check each folder once per call.
   - Call it in `run_sync` **after** rename pairing and before the delete loop. Earlier would break folder renames.
   - Add one error per kept folder: `"<n> Einträge behalten: Quellordner <name> fehlt oder ist leer"`. This deliberately makes the sync report `success=False`, because someone should look at it. `trigger_manual_sync` appends the first three errors to its message; today it shows only a count.
   - Use the same method in the delete loop of `trigger_lightweight_sync` (`files.py`), which has its own copy of the unsafe check.
   - Verify: guard tests with `MEDWISS_CONTENT_ROOT` set to `tmp_path` and a stub session.

2. **One sync at a time** (`file_sync.py`, `files.py`)
   - The startup reconcile already runs in its own thread and can overlap a manual sync today. Step 3 also lets two manual syncs overlap. `source_path` has no unique constraint, so overlapping runs can create duplicate entries.
   - Add a module-level `threading.Lock`, acquired without blocking by `run_sync` and `trigger_lightweight_sync`. If taken, raise `RuntimeError("Synchronisierung läuft bereits")`; both endpoints report it as `success=False`.
   - Acquire it before `sync_state.set_running(True)`, so a refused sync never touches the running sync's status. Release it in `finally`, around the whole body, including the early return after a failed commit in `trigger_lightweight_sync`.
   - The watcher does not take this lock. Instead, `sync_new_file` first looks up an entry with the same `source_path` and, if found, calls `sync_modified_file`. A window of milliseconds remains; closing it fully needs a unique constraint, which is a schema change.

3. **Non-blocking handlers**
   - Change `async def` to `def` for the 22 route handlers that contain no `await`: `entries.py` (8), `files.py` (7), `search.py` (3), `references.py` (2), `interactions.py` (1), `pipeline.py` (1) — recount with an AST check before editing. FastAPI then runs them in its thread pool.
   - Leave handlers that `await` alone.
   - Thread safety checked: `get_db` yields one session per request; `interactions._load` opens and closes its SQLite connection inside one cached call; `process_uploaded_file` uses the synchronous `file.file`.
   - Verify: with `search_chunks` stubbed to sleep 1 s, request it and `/health` concurrently through `httpx.ASGITransport`.

4. **Any-word chunk search and watcher**
   - `_keyword_search_chunks`: without `"` in the query, join `(SELECT replace(plainto_tsquery('german', :query)::text, '&', '|')::tsquery AS q) z`; with `"`, keep `websearch_to_tsquery(...) q`. Both expose the scalar `q` that an existing test protects. A bare cast is a syntax error after `CROSS JOIN`, and `to_tsquery('german', …)` would stem twice ("zeitfen" → "zeitf").
   - Cap the count at 1,000 with `SELECT count(*) FROM (SELECT 1 … LIMIT 1000) s`. Any-word questions match a median of 22,143 chunks, and the full count costs as much as the search.
   - The unit tests use a fake database and cannot catch SQL errors, so the live check in step 5 is mandatory.
   - `source_watcher.py`: delete `_processed_files`, `_should_process`, `_mark_processed` and the unused import. A repeated create finds the existing entry and takes the update path, as modify events already do. In the test, patch `SETTLE_SECONDS` and `DELETE_GRACE_SECONDS` to 0.

5. **Final checks**
   - Run the full test suite and `gen-api.sh`.
   - Restart the local API. Time `/health` during a real chunk search. Call `_keyword_search_chunks` with the question "Wie lange antikoagulieren nach Lungenembolie?" and expect guideline 065-002 in the top 6. Also call it with a quoted phrase and with stopwords only; neither may fail.
   - `~/.agents/rsi/bin/check-rules` exits 0.
   - Update `CHANGELOG.md` and the File Sync and Chunk Search notes in `AGENTS.md`.

## Risks / Ask-first

- **Stale entries:** if you delete a whole source folder on purpose while the API is down, its entries stay and every sync reports them. They can be removed with `DELETE /api/v1/entries/{id}`. This is the intended trade: stale rows are recoverable, lost manual tags are not.
- **VPS load:** any-word search matches and ranks far more rows. Locally, without a GIN index, the search took a median of 0.8–1.8 s and at most 13.5 s with a cold cache; the full count adds about the same again, hence the cap. The VPS has one vCPU and 2 GB RAM and is **not measured**. Before deploying, confirm in `pg_indexes` that its `chunks.search_vector` has a GIN index; without one, do not deploy this step. Afterwards time three questions; if one exceeds 10 s, revert it.
- **RAG answers on the VPS:** RAG uses the same search, so questions that found nothing will now get six passages, some less relevant. Answer quality is not measured. After deploy, the user reads three answers against their sources.
- **Connection pool:** the pool allows 15 connections and the thread pool 40 threads. A 16th simultaneous slow request waits up to 30 s and then fails with a 500. Accepted for a few users.
- Ask-first: none for the code. Deploy only on request.

## Approval

- Status: approved by the user
- Date: 2026-12-31
- Notes: Implemented 2026-12-31.
  - **Any-word chunk search withdrawn before deploy.** The VPS has the GIN index, but ranking the many matches took 5.5–13.6 s for four of five test queries at least once, and 12.8 s even on a repeat run. That is over the plan's 10 s limit. All-word search takes under 50 ms. A future version must rank fewer rows, for example by requiring the rarest words first.
  - `split_deletable` is a module function, not a method, because the lightweight sync also uses it.
  - Live checks ran on a second instance with `--lifespan off` instead of restarting the user's API. `/health` took at most 3 ms during a 29 s chunk search.
  - `gen-api.sh` adds one `format: binary` line that the old code produces too (earlier dependency update). Not included here.
