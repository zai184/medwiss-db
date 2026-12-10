# Critique: Lokaler Medikamenten-Interaktionschecker

**Reviewed:** `docs/plans/medication-interaction-checker.md` (2026-12-10)
**Reviewer date:** 2026-12-10
**Plan author model:** unstated (plan header carries no `Author model:` line)
**Reviewer model:** deepseek/deepseek-flash (in-chat; `PLAN_REVIEW_MODEL` not set)
**Sources cross-checked:** `docs/plans/medication-interaction-checker.md`; live DDInter 2.0 CSVs classes B + M (downloaded and parsed with `csv.DictReader`, 37,237 rows); `api/main.py` router registration; `api/routers/`; `api/AGENTS.md`; `scripts/`; `.gitignore`; `data/`; `~/Dokumente/Medizin/md/`; DDInter stats/terms/download pages; data.gv.at BASG dataset page.

---

## Summary verdict

The architecture is right and unusually well-scoped: static SQLite lookup, stdlib-only build/query script, no new service, no PostgreSQL table, honest non-goals. The dataset choice is verified and the smoke pair is real.

The plan's data model does not survive contact with the actual CSVs. DDInter has **four** severity values, not three — `Unknown` is ~30% of the rows in the two classes checked — and the plan's schema, sort order and API mapping silently mishandle them. Two further errors are mechanical but silent: the proposed `.gitignore` pattern swallows the very `aliases.csv` the plan wants committed, and the lowercased-only schema cannot produce the capitalized drug names its own API example shows. All fixable; none block starting, but the first two produce wrong output without any error.

| Severity | Count | Summary |
|----------|-------|---------|
| 🔴 Blocker | 0 | Nothing hard-fails in this environment |
| 🟠 Bug | 3 | Unknown severity level dropped; display-name contradiction; ignore pattern swallows aliases |
| 🟡 Inconsistency | 5 | Bidirectional-storage claim false; corpus claim overreaches; API load strategy self-contradicts; repo bookkeeping omitted; Phase-3 source not actually bulk |
| 🔵 Missing | 4 | Provenance/version pinning; VPS deploy path; download robustness; Unknown rendered safely |

---

## 1. Blockers

None. The Phase 1 CLI can be implemented as written in this repo (uv, `data/`, `scripts/`, stdlib).

---

## 2. Bugs

### U1 — `Level` has a fourth value: `Unknown` (~30% of rows)

**Problem:** The plan's schema comment locks `level` to `'Major' | 'Moderate' | 'Minor'`, the sort order covers only those three, and the Phase 2 `level_de` map has no fourth entry. The real vocabulary is four values. Parsed evidence (classes B + M, 37,237 rows):

| Level | B | M |
|---|---|---|
| Moderate | 7,359 | 12,097 |
| Unknown | **4,242** | **7,062** |
| Major | 2,739 | 2,340 |
| Minor | 800 | 598 |

Unknown rows are genuine, e.g. `Cyclosporine × Folic acid → Unknown` (DDInter458/DDInter771), `Goserelin × Zoledronic acid → Unknown`. Without handling, these rows either break the sort (`KeyError`/arbitrary position) or get silently bucketed as if safe — the dangerous direction for a clinical tool.

**Impact:** ~30% of stored rows have undefined display semantics; sorting and `level_de` mapping produce wrong or crashing output on a large fraction of real queries.

**Fix:** Treat `level` as the 4-value enum in the schema comment; rank `Major > Moderate > Minor > Unknown`; map `Unknown → "Unbekannt / keine Angabe"`; state in the disclaimer and CLI banner that Unknown is *not* evidence of safety. Add one verification case with a known Unknown pair (e.g. Cyclosporine/Folic acid).

### U2 — Lowercased-only schema cannot emit the API's drug names

**Problem:** Both tables store `TEXT` lowercased (`a`, `b` are "lowercased INN"; `alias.name` lowercased). But the Phase 2 example response is `{"a": "Rivaroxaban", "b": "Ibuprofen"}` and the CLI prints `Major: Rivaroxaban × Ibuprofen`. Nothing in the schema retains the original casing/display spelling, and DDInter names include multiword forms (`Ferrous fumarate`, `Potassium chloride`).

**Impact:** Either the API/CLI emits lowercase names (inconsistent with the plan's own contract) or a display-name source is invented ad hoc. Silent wrong output at the presentation layer.

**Fix:** Store the original-case name and key on the normalized form: `interaction(a_norm,b_norm,level)` with a `drug(name_norm PRIMARY KEY, name_display)` table populated in `build`, or store `a`, `b` in original case and normalize only at query time. Pick one and make the API example match the schema.

### U3 — `.gitignore` pattern would swallow `aliases.csv`

**Problem:** The Components table says `.gitignore` ignores `data/ddi/*.csv` and *keeps* `aliases.csv` + `ATTRIBUTION.md`. `data/ddi/*.csv` matches `data/ddi/aliases.csv` too — no negation, no exception. Existing `.gitignore` precedent ignores files individually (`data/filenames.txt`, `data/filename_stems.txt`), not whole `data/` subtrees.

**Impact:** The curated alias file never reaches the repo; a fresh clone has no aliases and every brand query becomes `UNKNOWN` — silently, since the build still succeeds locally.

**Fix:** Ignore the raw download names only, e.g. `data/ddi/ddinter_*.csv` (or `data/ddi/ddinter_downloads_*.csv`), plus `data/ddi/*.sqlite`; commit `aliases.csv` + `ATTRIBUTION.md` explicitly. Note `.gitignore`'s existing `*.db` does *not* cover the `.sqlite` file — the explicit pattern is still required.

---

## 3. Inconsistencies

### I1 — "Pairs stored in both directions" is false

**Problem:** The plan states pairs are "stored in **both directions** (dedupe on sorted pair)". Parsed evidence: 37,237 rows in B+M collapse to 35,056 unique pairs — 2,181 duplicate/reverse rows (~5.9%). The earlier smoke test (`Iron × Dolutegravir` appearing twice) was the exception, not the rule.

**Impact:** Wrong mental model of the row math (302,516 records ≈ ~285k unique pairs, not ~151k) and a mis-stated reason for dedupe. Harmless to the sorted-key design, but it is a factual error in a plan that leans on data facts.

**Fix:** Reword: "pairs are stored in one direction; a minority (~6%) appear twice, so dedupe on the sorted pair anyway." Keep `INSERT OR IGNORE`.

### I2 — "No local DDI data anywhere in the corpus or database" overstates

**Problem:** True for `~/Dokumente/Medizin/md/` (verified: no interaction matches) and true for *structured* data. But the database holds ~594k AWMF guideline chunks whose text discusses interactions extensively — the repo docs state this explicitly.

**Impact:** Low, but the Problem section is the rationale; an over-broad claim invites a wrong follow-up ("we already have interaction data, just search it").

**Fix:** "There is no structured, machine-queryable DDI dataset; the guideline corpus contains interaction prose but no pairs/severity."

### I3 — Phase 2 load strategy contradicts itself

**Problem:** "SQLite is opened read-only per request; the dataset is loaded into memory once at startup (or `@lru_cache`)."

**Impact:** Two different designs in one sentence; implementers pick one at random, and the per-request-open variant adds file I/O per API call for no reason.

**Fix:** Choose in-memory: load ~35k–285k pairs into a dict once at startup (few MB), serve from memory. Drop the per-request wording, or explicitly say the sqlite is a build artifact only.

### I4 — Repo bookkeeping omitted from Phase 2

**Problem:** This repo's AGENTS mandates: every codebase change gets a `CHANGELOG.md` entry with timestamp + LOC added + LOC total, and AGENTS docs updated; `api/AGENTS.md` documents the router list; and after any API-shape change `./scripts/gen-api.sh` must run "same commit" (regenerates `contracts/api/openapi.json` + `ui/src/lib/api-types.d.ts`). The plan's Components/Execution order mention none of these.

**Impact:** Phase 2 as written leaves the contract stale and the docs wrong; the UI types would drift from the endpoint.

**Fix:** Add to the Components table / execution order: `api/AGENTS.md` router list, `scripts/AGENTS.md` (new CLI), root `AGENTS.md` endpoint table, `CHANGELOG.md`, and `./scripts/gen-api.sh` as a mandatory step of Phase 2.

### I5 — Phase 3's "bulk alias rows" source is not actually bulk

**Problem:** The plan says the BASG register is "public, ATC + Wirkstoff per product" and Phase 3 will "bulk" alias rows from it. The data.gv.at dataset entry for the Arzneispezialitäten-Register (published by BASG, updated 2025-11-22) has **0 distributions** — metadata only; the actual data lives behind `medikamente.basg.gv.at` search and must be exported/scraped. Also, "the ~100 most-prescribed Austrian brands" names no source for that list.

**Impact:** Phase 3 is the real quality gate (brand→INN), and its claimed data path is not a download. Effort estimate and legality (scraping terms) are unpriced.

**Fix:** State the concrete access path: register's own export function (CSV/Excel) on `medikamente.basg.gv.at`, or a scrape with a documented robots/ToS check; name the brand-frequency list source (e.g. a published top-100 dispensing list) or make it a hand-curated file from the user's own prescriptions.

---

## 4. Missing / omissions

### M1 — No dataset provenance pin

**Problem:** DDInter CSVs are served from unversioned static paths (`/static/media/download/ddinter_downloads_code_X.csv`). The data will change under you; the plan stores no DDInter version, download date, or checksums.

**Impact:** A medical lookup whose results silently drift; no way to reproduce a past answer or notice a dataset swap.

**Fix:** During `build`, write a `meta` table: `ddinter_version` (2.0), `fetched_at`, and one row per source file with `sha256`. Print it in `check --version`. If a later run changes a hash, fail loud and require an explicit `--force`.

### M2 — Phase 2 has no VPS/deploy path

**Problem:** `medwiss-web`/`medwiss-api` run on the VPS; the corpus rsync covers only `~/Dokumente/Medizin`, not `data/ddi/*.sqlite`. The plan's Phase 2 says "wraps the same SQLite" but never says how the file gets there.

**Impact:** Endpoint works locally, 500s or silently reports nothing on the deployed instance.

**Fix:** Add to Phase 2: run `ddi.py build` on the VPS (it has outbound access) as part of deploy, or ship the `.sqlite` in `scripts/deploy-vps.sh` like `database/`; verify `/api/v1/interactions` after restart.

### M3 — Download robustness not addressed

**Problem:** Build downloads ~20 MB across 14 CSVs from a slow host (class C: 3.4 MB took ~10 s in this check). No timeout, no User-Agent, no partial-download detection. The house rule forbids automatic retries, so a flaky run must fail loudly and be rerun manually.

**Impact:** `build` can hang or produce a truncated CSV that parses into garbage (a truncated last line is silently accepted by `csv.reader`).

**Fix:** `urlopen(..., timeout=60)` with UA; read to file, verify byte size > 1 KB and header row equals the expected columns; record sha256 (M1). Never auto-retry; document "rerun the build".

### M4 — `Unknown` must be rendered as unsafe-by-default

**Problem:** The plan's disclaimer covers "no entry ≠ safe" but not the Unknown-level case. A query hitting `Cyclosporine × Folic acid → Unknown` is different from "no row".

**Impact:** A user reads "Unbekannt" as benign; with 30% of rows Unknown, this is a common path.

**Fix:** In CLI + Phase 2 UI: Unknown renders as "Schweregrad nicht angegeben — wie fehlend behandeln; Fachinformation prüfen." Disclaimer says the tool is not a substitute for the Fachinformation/SmPC.

---

## 5. What the plan gets right

| Decision | Assessment |
|----------|------------|
| SQLite file instead of a PostgreSQL table | ✅ Static lookup, no app state, no schema churn |
| stdlib-only (`urllib`, `csv`, `sqlite3`, `argparse`) | ✅ Zero new deps; matches the repo's uv stack |
| DDInter 2.0 as dataset | ✅ Verified: 302,516 records / 2,122 drugs / 14 ATC CSVs / CC BY-NC-SA |
| Sorted-pair dedupe | ✅ Correct lookup model even though the bidirectional rationale is wrong |
| Fail-loud on unknown names | ✅ Prevents the silent-false-negative class |
| Non-goals (mechanism text, dose context, food/disease) | ✅ Honest; keeps v1 small |
| Router shape `GET /api/v1/interactions` | ✅ Matches `api/main.py:90–101` (`prefix=f"/api/{settings.api_version}"`) |
| `data/` + `scripts/` placement | ✅ Follows `data/classification_library.txt` and `scripts/*.py` precedent |
| Smoke evidence (Rivaroxaban × Ibuprofen → Major) | ✅ Reproduced against live class B + M CSVs |

---

## 6. Codebase facts verified

| Claim in plan | Verified against | Result |
|---------------|------------------|--------|
| Endpoint prefix `/api/v1` | `api/main.py:90–101`, `settings.api_version` | ✅ |
| New router fits `api/routers/*.py` convention | `api/routers/` (12 routers), `api/AGENTS.md:27` | ✅ (but AGENTS update required) |
| `scripts/ddi.py` fits script conventions | `scripts/*.py`, `uv run` usage in docs | ✅ |
| `data/` holds tracked data files | `data/classification_library.txt` etc. | ✅ |
| `.gitignore` needs a `.sqlite` rule | `.gitignore` has `*.db` only | ✅ |
| No interaction data in `~/Dokumente/Medizin/md/` | `rg` over that dir | ✅ |
| No DDI data "anywhere in … database" | repo docs: 594k AWMF chunks (prose) | ❌ wording (I2) |
| Level ∈ {Major, Moderate, Minor} | parsed B+M CSVs | ❌ four values (U1) |
| Pairs stored in both directions | parsed B+M CSVs: 2,181/37,237 duplicates | ❌ (I1) |
| Rivaroxaban × Ibuprofen → Major | parsed B+M CSVs | ✅ |
| 14 class CSVs downloadable | download page + probes C/G/J/M/N/S | ✅ |
| BASG data bulk-available | data.gv.at dataset page: 0 distributions | ❌ (I5) |
| CC BY-NC-SA 4.0 | DDInter `/terms/` | ✅ |

---

## 7. Recommended plan revisions (priority order)

1. **U1** — accept 4 levels; rank `Major > Moderate > Minor > Unknown`; map Unknown to "Unbekannt" and test a Cyclosporine pair.
2. **U2** — add a display-name column/table so the API's capitalized output is real; make the JSON example match the schema.
3. **U3** — narrow the ignore pattern to `data/ddi/ddinter_*.csv` + `interactions.sqlite`; confirm `git status` shows `aliases.csv` untracked.
4. **M1/M3** — `meta` table (version, fetched_at, sha256), download timeout + header/size validation, fail loud, no retries.
5. **I4/M2** — add Phase 2 bookkeeping: `gen-api.sh`, CHANGELOG (timestamp + LOC), `api/AGENTS.md`/`scripts/AGENTS.md`/root `AGENTS.md`, and the VPS build/deploy step.
6. **I1/I2/I3** — fix the two factual claims and pick one load strategy.
7. **I5** — name the exact BASG access path (register export vs scrape + ToS) and the source of the brand-frequency list.

---

## 8. Conclusion

**Implement with errata.** The core design (offline SQLite, one stdlib script, sorted-pair lookup, brand→INN alias layer) is the right lazy architecture and the dataset is verified and usable. Fix U1–U3 before writing the build script — those three produce silent wrong output — then proceed; Phase 2 needs the repo's contract/doc bookkeeping and a VPS delivery step, and Phase 3 needs its data path priced honestly.
