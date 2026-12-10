#!/usr/bin/env python3
"""Offline drug–drug interaction checker (DDInter 2.0 + BASG alias mapping).

Build the SQLite lookup from the DDInter 2.0 CSVs (plus Austrian brand aliases
from the BASG register), then query it offline:

    uv run python scripts/ddi.py build
    uv run python scripts/ddi.py check --drugs Xarelto Ibuprofen
    uv run python scripts/ddi.py coverage
    uv run python scripts/ddi.py --version

Data: DDInter 2.0 — CC BY-NC-SA 4.0 (see data/ddi/ATTRIBUTION.md).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
import sqlite3
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data" / "ddi"
DB_PATH = DATA_DIR / "interactions.sqlite"
ALIASES_PATH = DATA_DIR / "aliases.csv"
SYNONYMS_PATH = DATA_DIR / "inn_synonyms.csv"
TOP100_PATH = DATA_DIR / "top100.csv"
DDINTER_CACHE = DATA_DIR / "ddinter_downloads_code_{}.csv"
BASG_CACHE = DATA_DIR / "basg_export.csv"

DDINTER_CLASSES = "ABCDGHJLMNPRSV"
DDINTER_URL = "https://ddinter2.scbdd.com/static/media/download/ddinter_downloads_code_{}.csv"
DDINTER_HEADER = ["DDInterID_A", "Drug_A", "DDInterID_B", "Drug_B", "Level"]
DDINTER_VERSION = "2.0"

BASG_PAGE = "https://medikamente.basg.gv.at/de/"
BASG_EXPORT = "https://medikamente.basg.gv.at/api/api/v1/medication/export?type=csv"

SEVERITY = {"Major": 3, "Moderate": 2, "Minor": 1, "Unknown": 0}
SEVERITY_DE = {
    "Major": "Schwerwiegend",
    "Moderate": "Mittel",
    "Minor": "Gering",
    "Unknown": "Unbekannt (nicht als sicher werten)",
}

DISCLAIMER = (
    "Hinweis: keine Angabe ist kein Ausschluss, 'Unbekannt' bedeutet nicht "
    "sicher. DDInter 2.0 ist unvollständig (CC BY-NC-SA 4.0, nicht "
    "kommerziell). Kein Ersatz für Fachinformation/SmPC."
)


def norm(name: str) -> str:
    """Casefold + collapse whitespace — the lookup key for names."""
    return " ".join(name.casefold().split())


def _fetch(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None) -> bytes:
    req = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": "medwiss-ddi/1.0", **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 — fixed https URLs
        return resp.read()


def download_ddinter(*, refresh: bool = False) -> dict[str, Path]:
    """Download (or reuse) the 14 DDInter class CSVs; validate before writing."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    for cls in DDINTER_CLASSES:
        path = Path(str(DDINTER_CACHE).format(cls))
        if refresh or not path.exists() or path.stat().st_size < 1024:
            raw = _fetch(DDINTER_URL.format(cls))
            text = raw.decode("utf-8-sig", errors="replace")
            first = text.splitlines()[0].strip() if text else ""
            if first != ",".join(DDINTER_HEADER):
                raise SystemExit(f"ddinter {cls}: unexpected header {first!r}")
            path.write_bytes(raw)
            print(f"downloaded ddinter class {cls}: {len(raw) / 1024:.0f} KB")
        out[cls] = path
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_basg_token() -> str:
    """Read the public API token the MiA SPA ships to every browser."""
    html = _fetch(BASG_PAGE).decode("utf-8", errors="replace")
    m = re.search(r'src="(main-[^"]+\.js)"', html)
    if not m:
        raise SystemExit("basg: main bundle not found on register page")
    bundle = _fetch(BASG_PAGE + m.group(1)).decode("utf-8", errors="replace")
    t = re.search(r'apiToken:"([^"]+)"', bundle)
    if not t:
        raise SystemExit("basg: apiToken not found in bundle")
    return t.group(1)


def fetch_basg_export() -> bytes:
    """POST the register export (CSV, all medicinal products)."""
    token = fetch_basg_token()
    return _fetch(
        BASG_EXPORT,
        data=b"{}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept-Language": "DE",
            "Content-Type": "application/json",
        },
    )


def _split_substances(value: str) -> list[str]:
    """Split on commas outside parentheses (plant extracts contain commas)."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in value:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]


def parse_basg(raw: bytes) -> list[tuple[str, list[str], str]]:
    """Return [(brand, [substances], atc)] for human medicinal products."""
    text = raw.decode("utf-8-sig", errors="replace")
    out: list[tuple[str, list[str], str]] = []
    for row in csv.DictReader(io.StringIO(text)):
        if row.get("Typ") != "Arzneispezialität":
            continue
        brand = (row.get("Name") or "").strip()
        substances = _split_substances(row.get("Wirkstoff(e)") or "")
        atc = (row.get("ATC Code") or "").strip()
        if brand and substances:
            out.append((brand.replace("|", "/"), substances, atc))
    return out


# Salt / hydrate suffixes the register appends to the substance (German forms).
_SALT_TOKENS = {
    "hydrochlorid", "dihydrochlorid", "trihydrat", "dihydrat", "monohydrat",
    "besilat", "cilexetil", "fumarat", "hemifumarat", "maleat", "mesilat",
    "citrat", "succinat", "tartrat", "sulfat", "phosphat", "acetat",
    "oxalat", "tosilat", "olamin", "palmitat",
    "propionat", "valerat", "gluconat", "lactat", "malat", "oxid",
    "xinafoat", "pamoat", "embonat", "nitrat", "chlorid", "bromid", "iodid",
    "natrium", "kalium", "calcium", "zink", "eisen",
}
_SALT_SUFFIXES = tuple(sorted(_SALT_TOKENS | {"hydrochlorid", "hydrogencarbonat"}, key=len, reverse=True))


def _umlaut(text: str) -> str:
    return text.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")


def _candidates(substance: str) -> list[str]:
    """Deterministic English-INN candidates; only used when they hit the table."""
    base = re.sub(r"\s*\([^)]*\)", "", norm(substance)).strip()
    out: list[str] = []
    if not base:
        return out
    out.append(base)
    tokens = base.split()
    while len(tokens) > 1 and tokens[-1] in _SALT_TOKENS:
        tokens = tokens[:-1]
        joined = " ".join(tokens)
        out.extend([joined, joined + "e"])
    for salt in _SALT_SUFFIXES:
        if base.endswith(salt) and len(base) - len(salt) >= 5:
            stripped = base[: -len(salt)].strip()
            if stripped:
                out.extend([stripped, stripped + "e"])
                umlaut = _umlaut(stripped)
                out.extend([umlaut, umlaut + "e"])
    umlaut = _umlaut(base)
    out.extend([umlaut, umlaut + "e"])
    return out


_FORM_WORDS = (
    "tablett", "granulat", "kapsel", "tropfen", "salbe", "creme", "lösung",
    "suspension", "zäpfchen", "pflaster", "spray", "saft", "pulver", "sticks",
    "injektion", "infusion", "ampulle", "retard",
)


def _brand_aliases(brand: str) -> list[str]:
    """Full register name plus the bare brand (dose/form suffix stripped).

    "Aspirin 500 mg Kautabletten" -> ["Aspirin 500 mg Kautabletten", "Aspirin"].
    The bare form is what people actually type.
    """
    brand = brand.replace("®", "").strip()
    out = [brand]
    tokens = brand.split()
    for i, token in enumerate(tokens):
        if i == 0:
            continue
        low = token.casefold()
        if token[:1].isdigit() or any(word in low for word in _FORM_WORDS):
            out.append(" ".join(tokens[:i]))
            break
    return out


def _load_pairs(path: Path) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if not path.exists():
        return rows
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 2 or not all(parts):
            raise SystemExit(f"{path.name}:{lineno}: expected 'a|b', got {line!r}")
        rows.append((parts[0], parts[1]))
    return rows


def build(*, refresh: bool = False, no_basg: bool = False) -> None:
    files = download_ddinter(refresh=refresh)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DB_PATH.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)

    drugs: dict[str, str] = {}
    pairs: dict[tuple[str, str], str] = {}
    for cls, path in sorted(files.items()):
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                a, b = (row.get("Drug_A") or "").strip(), (row.get("Drug_B") or "").strip()
                level = (row.get("Level") or "").strip()
                if not a or not b:
                    raise SystemExit(f"{path.name}: empty drug name")
                if level not in SEVERITY:
                    raise SystemExit(f"{path.name}: unknown level {level!r}")
                na, nb = norm(a), norm(b)
                drugs.setdefault(na, a)
                drugs.setdefault(nb, b)
                key = (na, nb) if na < nb else (nb, na)
                current = pairs.get(key)
                if current is None or SEVERITY[level] > SEVERITY[current]:
                    pairs[key] = level

    if len(pairs) < 200_000:
        raise SystemExit(f"self-check: only {len(pairs)} unique pairs (expected > 200k)")
    if len(drugs) < 1_500:
        raise SystemExit(f"self-check: only {len(drugs)} distinct drugs (expected > 1.5k)")

    synonyms = {norm(k): norm(v) for k, v in _load_pairs(SYNONYMS_PATH)} if SYNONYMS_PATH.exists() else {}

    def resolve_inn(substance: str) -> str | None:
        s = norm(substance)
        if s in drugs:
            return s
        target = synonyms.get(s)
        if target is not None and target in drugs:
            return target
        for candidate in _candidates(substance):
            if candidate in drugs:
                return candidate
        return None

    alias_rows: dict[tuple[str, str], None] = {}
    if not no_basg:
        raw = BASG_CACHE.read_bytes() if BASG_CACHE.exists() and not refresh else None
        if raw is None:
            print("fetching BASG register export …")
            raw = fetch_basg_export()
            BASG_CACHE.write_bytes(raw)
        skipped = 0
        for brand, substances, _atc in parse_basg(raw):
            inns: set[str] = set()
            for substance in substances:
                resolved = resolve_inn(substance)
                if resolved is not None:
                    inns.add(resolved)
            if not inns:
                skipped += 1
                continue
            for alias_name in _brand_aliases(brand):
                for inn in inns:
                    alias_rows[(norm(alias_name), inn)] = None
        print(f"BASG: {len(alias_rows)} brand aliases, {skipped} unresolved products")

    for name, inn in _load_pairs(ALIASES_PATH):
        resolved = resolve_inn(inn)
        if resolved is None:
            raise SystemExit(f"aliases.csv: INN {inn!r} not in DDInter drug table")
        alias_rows[(norm(name), resolved)] = None

    db = sqlite3.connect(tmp)
    try:
        db.executescript(
            """
            CREATE TABLE drug (name_norm TEXT PRIMARY KEY, name_display TEXT NOT NULL);
            CREATE TABLE interaction (
                a TEXT NOT NULL, b TEXT NOT NULL,
                level TEXT NOT NULL CHECK (level IN ('Major','Moderate','Minor','Unknown')),
                PRIMARY KEY (a, b)
            );
            CREATE TABLE alias (name TEXT NOT NULL, inn TEXT NOT NULL, PRIMARY KEY (name, inn));
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """
        )
        db.executemany("INSERT INTO drug VALUES (?, ?)", [(n, d) for n, d in drugs.items()])
        db.executemany(
            "INSERT INTO interaction VALUES (?, ?, ?)",
            [(a, b, level) for (a, b), level in pairs.items()],
        )
        db.executemany("INSERT OR IGNORE INTO alias VALUES (?, ?)", list(alias_rows))
        meta = {
            "ddinter_version": DDINTER_VERSION,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        for cls, path in sorted(files.items()):
            meta[f"file:{path.name}:sha256"] = _sha256(path)
        db.executemany("INSERT INTO meta VALUES (?, ?)", list(meta.items()))
        db.commit()
    finally:
        db.close()

    DB_PATH.unlink(missing_ok=True)
    tmp.replace(DB_PATH)
    print(
        f"built {DB_PATH.name}: {len(drugs)} drugs, {len(pairs)} pairs, "
        f"{len(alias_rows)} aliases, {len(files)} source files"
    )


def _open_db() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise SystemExit(f"{DB_PATH} missing — run: uv run python scripts/ddi.py build")
    return sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)


def _resolve(db: sqlite3.Connection, name: str) -> list[tuple[str, str]]:
    """Resolve an input name to [(name_norm, name_display)] via drug then alias."""
    n = norm(name)
    row = db.execute("SELECT name_norm, name_display FROM drug WHERE name_norm = ?", (n,)).fetchone()
    if row:
        return [row]
    inns = [r[0] for r in db.execute("SELECT inn FROM alias WHERE name = ?", (n,))]
    if not inns:
        return []
    rows = [db.execute("SELECT name_norm, name_display FROM drug WHERE name_norm = ?", (i,)).fetchone() for i in inns]
    return [r for r in rows if r]


def check(drugs_in: list[str]) -> int:
    db = _open_db()
    resolved: dict[str, str] = {}
    unresolved: list[str] = []
    for name in drugs_in:
        hits = _resolve(db, name)
        if not hits:
            unresolved.append(name)
            continue
        for n, display in hits:
            resolved.setdefault(n, display)

    results: list[tuple[int, str, str, str]] = []
    names = sorted(resolved)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            level = db.execute("SELECT level FROM interaction WHERE a = ? AND b = ?", (a, b)).fetchone()
            if level:
                results.append((SEVERITY[level[0]], resolved[a], resolved[b], level[0]))
    results.sort(key=lambda r: (-r[0], r[1], r[2]))

    if not results:
        print("Keine Einträge zu diesen Wirkstoffen.")
    for _, a, b, level in results:
        print(f"{level:<8} {a} × {b}  ({SEVERITY_DE[level]})")
    if unresolved:
        print(f"UNKNOWN: {', '.join(unresolved)}")
    print(DISCLAIMER)
    return 2 if unresolved else 0


def coverage() -> int:
    if not TOP100_PATH.exists():
        raise SystemExit(f"{TOP100_PATH} missing")
    db = _open_db()
    total = resolved = 0
    missing: list[str] = []
    for lineno, line in enumerate(TOP100_PATH.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 2:
            raise SystemExit(f"top100.csv:{lineno}: expected 'label|inn1,inn2', got {line!r}")
        label, inns = parts
        total += 1
        found = [i for i in inns.split(",") if db.execute(
            "SELECT 1 FROM drug WHERE name_norm = ?", (norm(i),)
        ).fetchone()]
        if found:
            resolved += 1
        else:
            missing.append(label)
    print(f"coverage: {resolved}/{total} top-100 entries resolve")
    if missing:
        print("missing:", ", ".join(missing))
    return 0 if resolved >= 90 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline drug–drug interaction checker (DDInter 2.0)")
    sub = parser.add_subparsers(dest="cmd")

    b = sub.add_parser("build", help="(re)build data/ddi/interactions.sqlite")
    b.add_argument("--refresh", action="store_true", help="re-download DDInter + BASG sources")
    b.add_argument("--no-basg", action="store_true", help="skip the BASG brand alias fetch")

    c = sub.add_parser("check", help="look up interactions between drugs")
    c.add_argument("--drugs", nargs="+", required=True, metavar="NAME")

    sub.add_parser("coverage", help="check the top-100 target list against the dataset")

    parser.add_argument("--version", action="store_true", help="print dataset version and source hashes")

    args = parser.parse_args()
    if args.version:
        db = _open_db()
        for key, value in db.execute("SELECT key, value FROM meta ORDER BY key"):
            print(f"{key}: {value}")
        return 0
    if args.cmd == "build":
        build(refresh=args.refresh, no_basg=args.no_basg)
        return 0
    if args.cmd == "check":
        return check(args.drugs)
    if args.cmd == "coverage":
        return coverage()
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
