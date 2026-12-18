"""HTTP-level tests for memory-service/main.py (FastAPI + Redis).

Redis is replaced with fakeredis, so no server is needed.

Run:
    pip install -r memory-service/requirements.txt pytest httpx fakeredis
    pytest tests/unit/test_memory_service.py -v
"""
import importlib
import os
import sys

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
fakeredis = pytest.importorskip("fakeredis")

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "memory-service",
    ),
)


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient

    main = importlib.import_module("main")
    monkeypatch.setattr(
        main.aioredis, "from_url", lambda *a, **kw: fakeredis.FakeAsyncRedis(decode_responses=True)
    )
    monkeypatch.setattr(main, "MAX_HISTORY", 3)
    with TestClient(main.app) as c:
        yield c


def test_health_reports_redis_connected(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "redis": "connected"}


def test_messages_roundtrip_and_history_cap(client):
    for i in range(5):
        r = client.post("/sessions/s1/messages", json={"role": "user", "content": f"m{i}"})
        assert r.status_code == 201
    body = client.get("/sessions/s1").json()
    assert body["count"] == 3
    assert [m["content"] for m in body["messages"]] == ["m2", "m3", "m4"]
    assert client.get("/sessions").json() == {"sessions": ["s1"], "count": 1}
    assert 0 < client.get("/sessions/s1/ttl").json()["ttl_seconds"] <= 3600


def test_message_validation_rejects_missing_field(client):
    r = client.post("/sessions/s1/messages", json={"role": "user"})
    assert r.status_code == 422


def test_reset_requires_system_role_and_clear(client):
    assert client.post("/sessions/s2/reset", json={"role": "user", "content": "x"}).status_code == 400
    r = client.post("/sessions/s2/reset", json={"role": "system", "content": "be brief"})
    assert r.json()["message_count"] == 1
    assert client.delete("/sessions/s2").json()["status"] == "cleared"
    assert client.get("/sessions/s2").json()["count"] == 0
