from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, OperationalError, TimeoutError as PoolTimeout

from app.api import order_capacity
from app.core.database import get_db
from app.main import app


CREATE = "/api/v1/orders"
CANCEL = f"{CREATE}/{uuid4()}/cancel"
BODY = {"product_id": str(uuid4()), "quantity": 1}


def assert_unavailable(response, code):
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"
    assert response.json() == {"detail": code}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(order_capacity, "_slots", BoundedSemaphore(1))
    client = TestClient(app, raise_server_exceptions=False)
    try:
        yield client
    finally:
        client.close()


@pytest.mark.parametrize("url", [CREATE, CANCEL])
def test_pool_timeout_during_authentication_is_retryable(monkeypatch, client, url):
    def pool_busy():
        raise PoolTimeout("pool busy")

    monkeypatch.setitem(app.dependency_overrides, get_db, pool_busy)
    for _ in range(2):
        response = client.post(url, json=BODY)
        assert_unavailable(response, "DB_TEMPORARILY_UNAVAILABLE")


@pytest.mark.parametrize(("first", "second"), [(CREATE, CANCEL), (CANCEL, CREATE)])
def test_create_cancel_share_capacity_until_session_cleanup(monkeypatch, client, first, second):
    cleaning_up = Event()
    finish = Event()

    def hold_cleanup():
        try:
            yield None
        finally:
            cleaning_up.set()
            finish.wait(timeout=5)

    monkeypatch.setitem(app.dependency_overrides, get_db, hold_cleanup)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, first, json=BODY)
        try:
            assert cleaning_up.wait(timeout=3)
            # No token: a free slot would proceed to authentication and return 401.
            assert_unavailable(client.post(second, json=BODY), "ORDER_CAPACITY_EXCEEDED")
        finally:
            finish.set()
        assert pending.result(timeout=3).status_code == 401
    assert client.post(second, json=BODY).status_code == 401


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (OperationalError(None, None, OSError("connection refused")), True),
        (IntegrityError(None, None, ValueError("constraint violation")), False),
        (RuntimeError("application error"), False),
    ],
)
def test_database_unavailability_does_not_mask_unrelated_failures(monkeypatch, client, error, retryable):
    def failing_session():
        raise error

    monkeypatch.setitem(app.dependency_overrides, get_db, failing_session)
    response = client.post(CREATE, json=BODY)
    if retryable:
        assert_unavailable(response, "DB_TEMPORARILY_UNAVAILABLE")
    else:
        assert response.status_code == 500
