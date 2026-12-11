from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from app.core.database import get_db
from app.main import app


def test_readiness_changes_with_pool_availability_and_health_stays_compatible(monkeypatch):
    engine = create_engine(
        "sqlite://",
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.05,
        connect_args={"check_same_thread": False},
    )

    def session():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    client = TestClient(app)
    try:
        ready = client.get("/ready")
        assert (ready.status_code, ready.json()) == (200, {"status": "ready"})
        assert client.get("/health").json() == {"status": "healthy", "database": "connected"}
        with engine.connect():
            not_ready = client.get("/ready")
            assert (not_ready.status_code, not_ready.json()) == (503, {"status": "not_ready"})
            health = client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "healthy", "database": "disconnected"}
        assert client.get("/ready").status_code == 200
    finally:
        client.close()
        engine.dispose()
