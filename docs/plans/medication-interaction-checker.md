# Lokaler Medikamenten-Interaktionschecker

> **Status:** Planned (revised after critique; decisions resolved 2026-12-10) | **Date:** 2026-12-10

## Goal

Offline drug–drug interaction (DDI) checker: an offline dataset + a small query
tool that answers "do drug A and drug B interact, and how severely?" with no
network call and no external service.

## Problem

- There is no **structured, machine-queryable** DDI dataset anywhere in the
  corpus or database. (The guideline corpus contains interaction prose in
  ~594k AWMF chunks, but no drug pairs or severity.)
- Clinically the query is trivial (sorted-pair dict lookup). The two hard parts
  are (1) a legally usable structured dataset and (2) brand-name → ingredient
  (INN) normalization — Austrian prescriptions use brand names, datasets key on
  INN.

## Dataset decision: DDInter 2.0

Verified live 2026-12-10: 2,122 distinct drugs, **302,516 DDI records**, free
download as 14 CSV files (one per ATC class A–V, 0.3–4 MB each). Columns
`DDInterID_A,Drug_A,DDInterID_B,Drug_B,Level`; levels are
**`Major | Moderate | Minor | Unknown`** (four values — `Unknown` is ~30% of the
rows in classes B + M). Fields are quoted and may contain commas, so parse with
`csv`, never `split(",")`. Pairs are stored mostly in **one** direction; in the
B + M sample ~6% appear twice (`2,181` duplicate rows of `37,237`), so dedupe on
the sorted pair anyway. License **CC BY-NC-SA 4.0** — attribution,
non-commercial, share-alike. Personal/clinical-internal use is fine.

Smoke test: `Rivaroxaban × Ibuprofen → Major` present in classes B + M.

Ceilings accepted up front:
- CSV carries severity only; the 8,398 mechanism/management texts are web-only.
- No dose / indication / renal-hepatic context.
- 2,122 drugs < full Austrian market → alias coverage is the real quality gate.
- "No entry" ≠ no interaction, and `Unknown` ≠ safe.

## Architecture

```
scripts/ddi.py build
        |  download 14 CSVs (urllib) → validate → dedupe sorted pairs → SQLite
        v
data/ddi/interactions.sqlite
        drug(name_norm, name_display) · interaction(a,b,level) · alias(name,inn) · meta
        |
        v
scripts/ddi.py check --drugs "Xarelto" "Ibuprofen"
        |  normalize → resolve via drug/alias → all pairs → lookup
        v
Major: Rivaroxaban × Ibuprofen        (unknown names → loud error, not silence)
```

Phase 2 (in scope, medwiss integration) wraps the same SQLite behind
`GET /api/v1/interactions` + an `/interaktionen` Svelte route, deployed on the
VPS. The SQLite is loaded into memory **once at startup** (a few MB; fine on the
2 GB VPS); no per-request file I/O. Phase 3 fills the alias table from the BASG
register.

## Components

| File | Action | Purpose |
|---|---|---|
| `scripts/ddi.py` | Create | CLI: `build` + `check` subcommands (stdlib only: `urllib`, `csv`, `sqlite3`, `argparse`, `hashlib`) |
| `data/ddi/aliases.csv` | Create | Curated `alias\|inn` rows, one per line (committed) |
| `data/ddi/interactions.sqlite` | Build | Derived DB (gitignored) |
| `data/ddi/ATTRIBUTION.md` | Create | DDInter citation + CC BY-NC-SA notice (incl. that the derived DB inherits SA) |
| `.gitignore` | Modify | Ignore `data/ddi/ddinter_*.csv` + `data/ddi/*.sqlite`; `aliases.csv` + `ATTRIBUTION.md` stay tracked |
| `scripts/AGENTS.md` | Modify | Document the new CLI (Phase 1) |
| `AGENTS.md`, `CHANGELOG.md` | Modify | Endpoint table + entry with timestamp, LOC added, LOC total (per repo rule) |
| `api/routers/interactions.py` | Create (Phase 2) | `GET /api/v1/interactions?drugs=a,b,c` |
| `api/main.py` | Modify (Phase 2) | Register router under `prefix=f"/api/{settings.api_version}"` |
| `api/AGENTS.md` | Modify (Phase 2) | Router tree + endpoint row |
| `contracts/api/openapi.json`, `ui/src/lib/api-types.d.ts` | Regenerate (Phase 2) | `./scripts/gen-api.sh`, same commit |
| `ui/src/routes/interaktionen/+page.svelte` | Create (Phase 2) | Chip input + result list + disclaimer; nav label "Interaktionen" |
| `ui/src/routes/+layout.svelte` | Modify (Phase 2) | Nav entry under "Referenz" |
| `scripts/deploy-vps.sh` | Modify (Phase 2) | Ship `data/ddi/interactions.sqlite` to the VPS |

## Schema

```sql
CREATE TABLE drug (
  name_norm    TEXT PRIMARY KEY,   -- casefolded, whitespace-collapsed INN
  name_display TEXT NOT NULL       -- original DDInter casing ("Rivaroxaban")
);

CREATE TABLE interaction (
  a     TEXT NOT NULL REFERENCES drug(name_norm),  -- a < b (byte order)
  b     TEXT NOT NULL REFERENCES drug(name_norm),
  level TEXT NOT NULL CHECK (level IN ('Major','Moderate','Minor','Unknown')),
  PRIMARY KEY (a, b)
);

CREATE TABLE alias (
  name TEXT PRIMARY KEY,           -- casefolded brand/synonym
  inn  TEXT NOT NULL REFERENCES drug(name_norm)
);

CREATE TABLE meta (
  key   TEXT PRIMARY KEY,          -- ddinter_version, fetched_at, file:<name>:sha256
  value TEXT NOT NULL
);
```

Severity rank for sorting: `Major 3 > Moderate 2 > Minor 1 > Unknown 0`.
German labels: `Schwerwiegend`, `Mittel`, `Gering`, `Unbekannt (nicht als
sicher werten)`. `Unknown` is displayed, never dropped and never sorted as safe.

## Resolution algorithm (`check`)

```
resolve(name):
    n = normalize(name)              # casefold, collapse whitespace
    if n in drug:  return n          # already an INN
    if n in alias: return alias[n]   # brand → INN
    else: report n as UNKNOWN        # fail loud, never silent-drop
```

Then for all `C(k,2)` pairs of the resolved INNs → lookup. Output sorted by
severity rank (descending), followed by the unresolved-name list if any. Always
print the disclaimer: no entry found ≠ safe, `Unknown` ≠ safe, data
non-commercial, DDInter-incomplete, not a substitute for Fachinformation/SmPC.

## Build (`ddi.py build`)

1. Download the 14 class CSVs with `urlopen(..., timeout=60)` and a
   `User-Agent`. Fail loud on HTTP error, timeout, size < 1 KB, or a header that
   is not `DDInterID_A,Drug_A,DDInterID_B,Drug_B,Level`. No automatic retries —
   rerun manually (house rule). A truncated last line must not be accepted
   silently: validate each row has 5 fields and non-empty `Drug_A`/`Drug_B`.
2. Record per-file `sha256` + `fetched_at` + `ddinter_version=2.0` in `meta`.
3. Parse with `csv.DictReader`; upsert `drug` display names; insert
   `interaction` with the sorted key. On a conflicting reverse row, keep the
   higher severity rank (0 conflicts observed in B + M, but cheap to enforce).
4. Load `aliases.csv` into `alias`; validate every `inn` exists in `drug`
   (otherwise the alias silently resolves to "no data").
5. Self-check assertions (see Verification).

## CLI

```bash
uv run python scripts/ddi.py build
uv run python scripts/ddi.py check --drugs Xarelto Ibuprofen
uv run python scripts/ddi.py check --drugs Warfarin Ibuprofen Aspirin
uv run python scripts/ddi.py check --version   # DDInter version + fetched_at + hashes
```

## API (Phase 2)

```
GET /api/v1/interactions?drugs=xarelto,ibuprofen,aspirin
```

```json
{
  "interactions": [
    {"a": "Rivaroxaban", "b": "Ibuprofen", "level": "Major", "level_de": "Schwerwiegend"}
  ],
  "unresolved": [],
  "source": "DDInter 2.0 (CC BY-NC-SA 4.0)"
}
```

The SQLite is read once at startup into an in-memory dict (≈ 280k pairs, a few
MB); the request path does no file I/O. Unknown names are returned in
`unresolved`, never dropped. UI route: `/interaktionen` (lowercase URL per repo
convention — `/rechner`, `/notfall`; nav label "Interaktionen"), under
"Referenz".

## Alias coverage (Phase 3 — the real work)

- Target: the **national top-100** medication list (decided 2026-12-10).
  Fetch the national official list if available. Example fallback source:
  `~/Dokumente/Medizin/top-100-medikamente_10_19.pdf` — note this is the book
  *Die Top 100 Medikamente* (2019), organized by drug **class** (e.g. "Statine",
  "ADP-Rezeptor-Hemmer"), so it serves as a coverage checklist; expand each
  class entry to its INNs before matching.
- Then: BASG **Arzneispezialitätenregister** — the data.gv.at entry has no
  distribution files (metadata only, updated 2025-11-22); the register itself
  on `medikamente.basg.gv.at` is searchable and exportable. Scraping is
  acceptable (decided 2026-12-10); still keep a polite rate limit and a
  documented rerun. Skipping proprietary sources (Gelbe Liste, Rote Liste, ABDA).
- Gate before trusting output: ≥ 90 of the 100 target entries resolve to a
  DDInter INN; log the misses.

## Estimated LOC

| File | Lines |
|---|---|
| `scripts/ddi.py` (build ~70, check ~50, resolve/format ~25) | ~145 |
| `api/routers/interactions.py` | ~40 |
| `api/main.py` change | ~3 |
| `interaktionen/+page.svelte` | ~80 |
| `+layout.svelte` nav | ~5 |
| `scripts/deploy-vps.sh` change | ~10 |

**Total: ~145 (Phase 1) / ~285 (with Phase 2)**

## Verification

- `ddi.py build` self-check: unique pairs > 200,000 (expected ≈ 280k from
  302,516 records minus ~6% duplicates), `a < b`, levels ⊆ 4 values, no empty
  names, every `alias.inn` in `drug`, `meta` holds 14 file hashes.
- `ddi.py check --drugs Rivaroxaban Ibuprofen` → `Major` (already smoke-tested
  against the live CSVs).
- `ddi.py check --drugs Cyclosporine "Folic acid"` → `Unknown` shown as
  `Unbekannt (nicht als sicher werten)` (real row DDInter458/DDInter771).
- Unknown name → non-zero exit + `UNKNOWN` report (tested with a made-up brand).
- Benign pair (e.g. two drugs with no DDInter row) → empty result + disclaimer.
- `git status --porcelain data/ddi/` lists `aliases.csv` + `ATTRIBUTION.md` as
  untracked, not ignored.
- Coverage (Phase 3): ≥ 90/100 target entries resolve.
- Phase 2: `./scripts/gen-api.sh` produces a clean diff; `cd ui && bun run check`
  passes; endpoint returns display-case names and all four levels; after deploy,
  `curl` the endpoint on the VPS. UI smoke (`/interaktionen`) is the boss's
  manual check per repo rule — agent reports what to look at, does not drive it.

## Execution order

1. `scripts/ddi.py` with `build` + `check` (stdlib only, 4 levels, `meta`,
   display names, validation).
2. `data/ddi/aliases.csv` (starter list) + `ATTRIBUTION.md` + `.gitignore`
   entries; verify `git status` shows both files untracked.
3. Smoke the CLI end-to-end on the downloaded CSVs (incl. the `Unknown` case).
4. `CHANGELOG.md` + `scripts/AGENTS.md` + root `AGENTS.md` updates.
5. (Phase 2) API router + `main.py` + `/interaktionen` route + nav +
   `./scripts/gen-api.sh` + `api/AGENTS.md` + deploy step.
6. (Phase 3) national top-100 list → alias expansion → BASG scrape → coverage
   audit.

## Non-goals

- No mechanism/management text (web-only; would need scraping + NC-licensed redistribution).
- No dose/indication/renal-hepatic reasoning.
- No drug–food / drug–disease / therapeutic-duplication checks (DDInter has these
  as separate downloads; out of scope).
- No commercial distribution.

## Resolved decisions (2026-12-10)

1. **Coverage target:** national top-100 is sufficient; fetch the national
   official list, fallback example `~/Dokumente/Medizin/top-100-medikamente_10_19.pdf`
   (class-based book list — expand classes to INNs).
2. **Initial alias scope:** national top-100 (same target as coverage).
3. **BASG access:** scraping `medikamente.basg.gv.at` is acceptable.
4. **Phase 2 scope:** in scope and deployed on the VPS at `/interaktionen`.
