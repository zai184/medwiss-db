**Goal:** keep the Leitlinien chunk index (`chunks` / `awmf_documents`) within one sync cycle of the
guideline mirror, so chunk search never answers from a superseded PDF and never misses a current one.
The corpus mirror is refreshed weekly since 2026-11-30; the index was built once on 2026-08-25 and
has not moved since.

Status: draft. Author: agent, for Boss review. Date: 2026-11-30.

---

## Context (verified 2026-11-30)

- **Mirror**: `~/Dokumente/Medizin/3_Leitlinien/AWMF_Leitlinien/` — 866 guidelines, 1,837 current
  PDFs in 95 society folders, synced weekly by user timer `awmf-guidelines-sync` (boot + 85 min,
  `OnUnitActiveSec=7d`, no retries). Manifest:
  `~/Dokumente/Medizin/KI/scripts/AWMF_Leitlinien dl/manifest_awmf.json` (gid → class, title,
  `validUntil`, `releaseType`, pdfs). Superseded files carry `-abgelaufen` in the name and are
  **not** in the manifest.
- **Index artifacts**: `/mnt/data/bin/embeddings/Leitlinien/data/` — `chunks.jsonl` (594,079),
  `vectors.f32` (594,079 × 2048 fp32, L2), `vector_ids.jsonl`, `meta.sqlite` (`pdfs` 1,886 rows,
  `chunks`), `index.faiss`; all dated 2026-08-24/25.
- **Drift** (measured against today's manifest):
  - 318 current PDFs missing from the index — 97 from guidelines the KB never saw, 221 newer
    versions or parts of known ones.
  - 367 indexed PDFs no longer current — 186 superseded versions of still-listed guidelines,
    181 delisted.
  - Observed on the VPS: `q=Pankreatitis` returns `021-003l_S3_Pankreatitis_2022-04-abgelaufen.pdf`;
    `q=Knochenzysten` returns no hit for `006-029` (S1, published 2026-11).
- **Local DB** (docker `medwiss-db`, pgvector/pgvisor pg15): `chunks` (`id BIGSERIAL`,
  `source_type`, `source_id`, `source_path`, `title`, `awmf`, `society`, `page`, `seq`, `text`,
  `embedding vector(2048) NOT NULL`, `search_vector`, `metadata`, timestamps; index
  `(source_type, source_id)`) and `awmf_documents` (`id SERIAL`, `awmf`, `title`, `society`,
  `path UNIQUE`, `file_hash`, timestamps). Loaded by `scripts/import_awmf_chunks.py`, which refuses
  to run when rows exist without `--truncate`. Chunk ids in the DB are surrogates — unlike the KB,
  where ids are `{awmf}_{seq:04d}`.
- **VPS**: text-only `chunks` table (no `embedding`, no `metadata`, no timestamps; `id` copied from
  tux), `search_vector` computed on tux with `to_tsvector('german', text)`, GIN index
  `idx_chunks_fts`; API runs `CHUNK_SEARCH_MODE=keyword` on a 2 GB box. Playbook:
  `~/Projekte/nixos/nixos-vps/docs/medwissen-deploy-playbook.md` slice 4b. Vectors never leave tux
  (hard rule 3).
- **Nothing links mirror to index.** The rsync has a timer, the index build has none, and the sync
  publishes no change list.

## Scope

In: incremental chunk index for the AWMF corpus on tux, delta propagation to local pgvector and to
the VPS keyword table, and a weekly trigger.

Out: library (`knowledge_entries`) re-embedding, chat RAG, vectors on the VPS, OCR of PDFs in
`data/unusable.txt`, embedding-model change, UI changes.

## Architecture

**Identity of a document = `(awmf, filename)`**, not the path. Society folders and guideline
subfolders get renamed (the 2026-11-30 sync created 44 new guideline dirs and merged one), so
`source_path` is informational. `file_hash` (sha256) catches an in-place re-upload under the same
name.

**State lives with the index**, not with the sync: `meta.sqlite.pdfs` gains `filename`, `file_hash`,
`ingested_at`, `deleted_at`. The indexer diffs mirror ↔ state itself, so it stays correct whether or
not the sync ran, and a partially finished sync only means fewer changes.

**Artifacts grow append-only.** `chunks.jsonl` and `vectors.f32`/`vector_ids.jsonl` (positionally
aligned) are appended per document. Removals are tombstones in `meta.sqlite`; compaction (rewrite of
`vectors.f32`, rebuild of `index.faiss`) is a monthly batch, not part of the weekly path. `index.faiss`
serves only `src/search.py`, never the API.

**Replacement, never append, in the DBs.** Per changed document: delete `chunks` rows for its
`source_id`, keep the `awmf_documents` row, update `file_hash`/`title`/`path`, insert the new chunks
with the same model/quant/pooling (Qwen3-Embedding-8B Q6_K, 2048 dims, slice→normalize) so query
vectors stay comparable.

**Path-only changes** (same filename, new folder) are an `UPDATE chunks SET source_path = …`, so the
"Original öffnen" pointer follows the mirror without re-embedding.

## Phases

### S0 — Measure (0.5 h)

Benchmark the embedder on 20 documents from today's diff with the local llama-server (GGUF at
`/mnt/data/bin/gguf/embedders/Qwen3-Embedding-8B-Q6_K.gguf`, 3070 8 GB, batch+checkpoint like
`src/embed.py`). Record chunks/s and the VRAM margin; that number decides local vs rented GPU for
the 318-document catch-up (~100k chunks at 315 chunks/doc).

**Verify:** measured throughput + projected catch-up time written into this plan before S1 starts.

### S1 — Document identity (schema + state, ~2 h)

- Alembic `005_awmf_chunk_filename`: `awmf_documents.filename TEXT`, unique index, backfill from
  `path` basename (`split_part(path, '/', -1)`); keep `path` as-is.
- `meta.sqlite`: add `filename`, `file_hash`, `ingested_at`, `deleted_at` to `pdfs`; backfill from
  the current mirror bytes (one pass over 6.6 GB; hashes only, no extraction).
- VPS: no schema change (its table has no doc registry and keeps working off `source_path`).
- Contract: `scripts/gen-api.sh` not needed (no API shape change); `database/AGENTS.md` updated.

**Verify:** migration up/down on the local DB; `SELECT count(DISTINCT filename)` == row count;
`pg_dump --schema-only` diff shows only the new column/index.

### S2 — Incremental builder (`/mnt/data/bin/embeddings/Leitlinien/src/sync.py`, ~1 day)

One command, four states per document: new → extract+chunk+embed+append; changed hash → replace;
path-only → update paths; gone from manifest → tombstone. Options `--dry-run`, `--limit N`,
`--only <gid>`, `--json`. Requires llama-server for embedding; exits non-zero and changes nothing if
the server is unreachable (fail closed, no retries). `--self-test`: states on a tmp fixture, no
network, no GPU.

**Verify:** `--dry-run` lists exactly the 318 + 367 + path-only sets from Context; `--self-test` ok;
`--limit 5` then `src/search.py "Knochenzysten"` returns chunks of `006-029`.

### S3 — Local DB delta (medwiss-db, ~0.5 day)

Extend `scripts/import_awmf_chunks.py`: `--paths FILE` (per filename: delete chunks by `source_id`,
upsert doc, insert new chunks) and `--prune` (delete docs+chunks whose state is tombstoned). Keep
the existing full-load path for a cold start. `--self-test` on a scratch schema.

**Verify:** after catch-up, `SELECT count(*) FROM chunks WHERE source_type='awmf'` matches the live
chunk count in `chunks.jsonl`; per-document `max(seq)+1 == count`; spot-check three documents'
`chunks.text` against fresh extraction; `embedding` L2 norm = 1.0 ± 1e-6.

### S4 — VPS keyword delta (~0.5 day, needs operator sudo)

New `scripts/export_chunks_delta.py`: CSV + deletes file for the changed filenames, column list
exactly slice 4b (`id, source_type, source_id, source_path, title, awmf, society, page, seq, text,
to_tsvector('german', text)`). The export rewrites the path prefix like the playbook already does
(`/home/tux/Dokumente/Medizin` → `/srv/medwiss/corpus`); the VPS rows carry `/srv/medwiss/...`
(verified in a live hit today), so delete-by-`source_path` must use that form. Import on the VPS
must no longer `COPY` straight into `chunks` (ids collide with existing rows now, unlike slice 4b's
empty table): `COPY` into a temp table, delete `chunks` rows for the same `source_path`s, insert,
drop temp. Playbook gains slice 4c with these commands; `idx_chunks_fts` unchanged.

**Verify:** on the VPS `GET /api/v1/search/chunks?q=Knochenzysten` returns `006-029`;
`q=Pankreatitis` top hit is the 2026-11 edition, the `-abgelaufen` 2022 PDF no longer appears;
`SELECT count(*) FROM chunks` equals the live local count.

### S5 — Trigger (0.25 day)

Extend the existing user service instead of a second timer: `systemd.user.services.awmf-guidelines-sync`
gets a second `ExecStart` — `${pkgs.python3}/bin/python3 …/check_updates.py --download` then the
indexer. `Type=oneshot` runs them in order; a failed sync skips the indexer (systemd default), a
failed indexer leaves the mirror updated and retries next week. No `Restart=`. The builder needs
llama-server up; when it is down the step fails cleanly and the week is skipped.

**Verify:** `systemctl --user start awmf-guidelines-sync` on a no-change week: sync prints
"keine neuen PDFs", indexer prints "0 documents", exit 0, no rows written; on a seeded change
(touch a hash) exactly one document is re-embedded.

## Migration & rollback

- Additive only: one column + index (migration 005), new columns in `meta.sqlite`, new script flags.
  No table drops, no truncation. Rollback = `alembic downgrade 004`, delete the new columns in
  `meta.sqlite` (it is a build artifact, regenerable from PDFs).
- The catch-up itself is reversible the same way the first load was: `import_awmf_chunks.py
  --truncate` from the artifacts, and a full slice-4b re-import on the VPS.
- The mirror stays the source of truth; no code path writes it.

## Success criteria

- After one weekly cycle, a guideline published or updated since the last run is findable in chunk
  search (local and VPS) and no `-abgelaufen` PDF is returned for a topic whose current edition is
  indexed.
- `chunks` count == live chunks in `chunks.jsonl`, on both tux and the VPS.
- `sync.py --dry-run` on an unchanged mirror lists zero work.
- No hand edits in either DB; both are produced by the two commands in S5.

## Risks

| Risk | Mitigation |
|---|---|
| Embedder unavailable (llama-server down, VRAM) | Indexer fails closed before writing; next weekly run catches up. S0 measures headroom. |
| 2 GB VPS chokes on a large delta | Delta CSVs are per-run small; import in one transaction; monitor `idx_chunks_fts` size. |
| Path renames break pointers | Identity is `(awmf, filename)`; path-only changes are UPDATEs. |
| Stale `search_vector` on the VPS | Always recomputed on tux from the new text in the delta export. |
| Chunk ids diverge (tux sequence vs VPS copy) | Delta import via temp table + delete-by-`source_path`; ids remain tux-assigned, VPS `id` is not referenced by the API. |
| `data/unusable.txt` PDFs (OCR gap) | Out of scope; keep the list visible so the RAG answer can say the source is unreadable. |
| Secret handling during deploy | Slice 4c runs as `medwiss` per playbook; never open `.env`/sops. |

## Open questions

1. Local GPU or rented GPU for the catch-up? S0 answers with a number; the weekly deltas are local either way.
2. Should delisted guidelines be deleted from the index (proposal) or kept queryable with an explicit `abgelaufen` marker? Deleting is simpler; the RAG then cannot cite a retracted guideline at all.
3. Monthly FAISS compaction: acceptable that `src/search.py` lags up to a month for deletions, or rebuild on every run (minutes, not needed for the API)?

## Relation to other plans

- `plans/awmf-foldin-dashboard.md` — schema, loader, search backend this builds on.
- `plans/unified-embedding-rewrite.md` — R2 (library re-embed) stays deferred; this plan touches only the AWMF corpus.
