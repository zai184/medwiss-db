"""Drug–drug interaction lookup over the offline DDInter 2.0 SQLite dataset.

Dataset provenance and license: data/ddi/ATTRIBUTION.md.
"""

from __future__ import annotations

import sqlite3
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

router = APIRouter(tags=["interactions"])

DB_PATH = Path(__file__).resolve().parents[2] / "data" / "ddi" / "interactions.sqlite"

SEVERITY = {"Major": 3, "Moderate": 2, "Minor": 1, "Unknown": 0}
SEVERITY_DE = {
    "Major": "Schwerwiegend",
    "Moderate": "Mittel",
    "Minor": "Gering",
    "Unknown": "Unbekannt (nicht als sicher werten)",
}


class InteractionOut(BaseModel):
    a: str
    b: str
    level: str
    level_de: str


class InteractionResponse(BaseModel):
    interactions: list[InteractionOut]
    unresolved: list[str]
    source: str = "DDInter 2.0 (CC BY-NC-SA 4.0)"


def _norm(name: str) -> str:
    return " ".join(name.casefold().split())


@lru_cache(maxsize=1)
def _load() -> tuple[dict[str, str], dict[str, list[str]], dict[tuple[str, str], str]]:
    """Load drug names, aliases and pairs once; the SQLite is a build artifact."""
    if not DB_PATH.exists():
        raise HTTPException(
            status_code=503,
            detail="Interaktions-Datensatz fehlt — scripts/ddi.py build ausführen",
        )
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        drugs = dict(db.execute("SELECT name_norm, name_display FROM drug"))
        aliases: dict[str, list[str]] = {}
        for name, inn in db.execute("SELECT name, inn FROM alias"):
            aliases.setdefault(name, []).append(inn)
        pairs = {(a, b): level for a, b, level in db.execute("SELECT a, b, level FROM interaction")}
    finally:
        db.close()
    return drugs, aliases, pairs


@router.get("/interactions", response_model=InteractionResponse)
async def get_interactions(
    drugs: str = Query(..., description="Comma-separated drug names (brand or INN)"),
) -> InteractionResponse:
    """Look up pair interactions for the given drugs; unknown names are returned."""
    inputs = [part.strip() for part in drugs.split(",") if part.strip()]
    if not inputs:
        raise HTTPException(status_code=400, detail="drugs must not be empty")

    drug_map, alias_map, pairs = _load()
    resolved: dict[str, str] = {}
    unresolved: list[str] = []
    for name in inputs:
        key = _norm(name)
        if key in drug_map:
            resolved.setdefault(key, drug_map[key])
            continue
        inns = alias_map.get(key)
        if not inns:
            unresolved.append(name)
            continue
        for inn in inns:
            resolved.setdefault(inn, drug_map.get(inn, inn))

    names = sorted(resolved)
    hits: list[InteractionOut] = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            level = pairs.get((a, b))
            if level is not None:
                hits.append(InteractionOut(a=resolved[a], b=resolved[b], level=level, level_de=SEVERITY_DE[level]))
    hits.sort(key=lambda h: (-SEVERITY[h.level], h.a, h.b))
    return InteractionResponse(interactions=hits, unresolved=unresolved)
