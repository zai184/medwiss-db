"""A slow request must not freeze the rest of the API."""

import asyncio
import time

import httpx

from api.database import get_db
from api.main import app
from api.routers import search as search_router


def test_health_answers_during_a_slow_chunk_search(monkeypatch):
    def slow_search(query, db, limit, offset):
        time.sleep(1)
        return {"items": [], "total": 0}

    monkeypatch.setattr(search_router, "search_chunks", slow_search)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: None)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            start = time.monotonic()
            slow = asyncio.create_task(client.get("/api/v1/search/chunks", params={"q": "x"}))
            await asyncio.sleep(0.05)
            health = await client.get("/health")
            elapsed = time.monotonic() - start
            return health.status_code, elapsed, (await slow).status_code

    health_status, elapsed, slow_status = asyncio.run(scenario())

    assert (health_status, slow_status) == (200, 200)
    assert elapsed < 0.5
