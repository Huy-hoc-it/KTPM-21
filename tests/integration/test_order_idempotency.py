"""Set TEST_DATABASE_URL to a PostgreSQL database where tests can create schemas."""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from threading import BoundedSemaphore, Event
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from app.api import order_capacity
from app.api.availability import handle_database_error
from app.api.v1.router import api_router
from app.core.config import Settings
from app.core.database import create_db_engine, get_db
from app.core.security import create_access_token
from app.domain.exceptions import ConflictException
from app.domain.models import Order
from app.infrastructure.models import Base, OrderIdempotencyModel, OrderModel, ProductModel, UserModel
from app.infrastructure.repositories import SqlAlchemyOrderIdempotencyRepository


@pytest.fixture
def database():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to run PostgreSQL integration tests")
    schema = f"test_orders_{uuid4().hex}"
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    scoped_url = make_url(url).update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_db_engine(
        Settings(DATABASE_URL=scoped_url.render_as_string(hide_password=False), DB_LOCK_TIMEOUT_MS=250)
    )
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()


def run_module(database, *args):
    subprocess.run(
        [sys.executable, "-m", *args],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "DATABASE_URL": database.url.render_as_string(hide_password=False)},
        check=True,
    )


def migrate(database):
    run_module(database, "alembic", "upgrade", "head")


def test_migration_initializes_empty_database_and_can_run_again(database):
    migrate(database)
    migrate(database)
    run_module(database, "alembic", "check")

    schema = inspect(database)
    assert {"users", "products", "orders", "order_idempotency"} <= set(schema.get_table_names())
    assert schema.get_pk_constraint("order_idempotency")["constrained_columns"] == [
        "user_id",
        "idempotency_key",
    ]
    assert any(
        fk["constrained_columns"] == ["order_id"] and fk["referred_table"] == "orders"
        for fk in schema.get_foreign_keys("order_idempotency")
    )


def test_seed_upgrades_phase1_without_changing_existing_data(database):
    tables = [model.__table__ for model in (UserModel, ProductModel, OrderModel)]
    Base.metadata.create_all(database, tables=tables)
    user_id, product_id, order_id = uuid4(), uuid4(), uuid4()
    with database.begin() as db:
        db.execute(
            UserModel.__table__.insert(), {"id": user_id, "username": "legacy", "password_hash": "hashed"}
        )
        db.execute(
            ProductModel.__table__.insert(),
            {
                "id": product_id,
                "name": "Book",
                "stock": 8,
                "original_price": 12,
                "flash_sale_price": 10,
            },
        )
        db.execute(
            OrderModel.__table__.insert(),
            {
                "id": order_id,
                "user_id": user_id,
                "product_id": product_id,
                "quantity": 2,
                "unit_price": 10,
                "total_price": 20,
                "status": "PENDING",
            },
        )

    def original_rows():
        with database.connect() as db:
            return [
                db.execute(select(table).where(table.c.id == row_id)).one()
                for table, row_id in zip(tables, (user_id, product_id, order_id))
            ]

    before = original_rows()
    run_module(database, "scripts.seed")
    migrate(database)
    assert original_rows() == before
    assert inspect(database).has_table("order_idempotency")


@pytest.fixture
def order(database):
    migrate(database)
    user_id, product_id = uuid4(), uuid4()
    with database.begin() as db:
        db.execute(
            UserModel.__table__.insert(), {"id": user_id, "username": "buyer", "password_hash": "hashed"}
        )
        db.execute(
            ProductModel.__table__.insert(),
            {
                "id": product_id,
                "name": "Book",
                "stock": 10,
                "original_price": 12,
                "flash_sale_price": 10,
            },
        )
    return Order(
        id=uuid4(),
        user_id=user_id,
        product_id=product_id,
        quantity=2,
        unit_price=Decimal("10.00"),
        total_price=Decimal("20.00"),
        status="PENDING",
        created_at=datetime(2026, 1, 1, 12, 30),
    )


def test_claim_replays_the_original_order_even_after_cancellation(database, order):
    with Session(database, autoflush=False) as session, session.begin():
        keys = SqlAlchemyOrderIdempotencyRepository(session)
        assert keys.claim(order.user_id, "Sale:1", "a" * 64) is None
        session.add(OrderModel(**vars(order)))
        keys.save_response("Sale:1", order)

    with Session(database) as session, session.begin():
        session.get(OrderModel, order.id).status = "CANCELLED"

    with Session(database) as session:
        keys = SqlAlchemyOrderIdempotencyRepository(session)
        assert keys.claim(order.user_id, "Sale:1", "a" * 64) == order


def test_same_key_with_a_different_fingerprint_is_rejected(database, order):
    with Session(database) as session, session.begin():
        keys = SqlAlchemyOrderIdempotencyRepository(session)
        keys.claim(order.user_id, "Sale:1", "a" * 64)
        session.add(OrderModel(**vars(order)))
        keys.save_response("Sale:1", order)

    with Session(database) as session, pytest.raises(ConflictException, match="IDEMPOTENCY_KEY_REUSED"):
        SqlAlchemyOrderIdempotencyRepository(session).claim(order.user_id, "Sale:1", "b" * 64)


@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_competing_claim_observes_the_first_transaction_outcome(database, order, commit):
    ready = Event()

    def retry():
        with Session(database) as session:
            session.connection()
            ready.set()
            return SqlAlchemyOrderIdempotencyRepository(session).claim(order.user_id, "Sale:1", "a" * 64)

    with ThreadPoolExecutor(max_workers=1) as pool, Session(database) as first:
        keys = SqlAlchemyOrderIdempotencyRepository(first)
        assert keys.claim(order.user_id, "Sale:1", "a" * 64) is None
        first.add(OrderModel(**vars(order)))
        keys.save_response("Sale:1", order)
        waiting = pool.submit(retry)
        assert ready.wait(timeout=5)
        if commit:
            first.commit()
        else:
            first.rollback()
        assert waiting.result(timeout=5) == (order if commit else None)


def test_keys_are_case_sensitive_and_scoped_per_user(database, order):
    other_user = uuid4()
    with Session(database) as session:
        session.add(UserModel(id=other_user, username="buyer2", password_hash="hashed"))
        session.flush()
        keys = SqlAlchemyOrderIdempotencyRepository(session)
        assert keys.claim(order.user_id, "Sale:1", "a" * 64) is None
        assert keys.claim(order.user_id, "sale:1", "a" * 64) is None
        assert keys.claim(other_user, "Sale:1", "a" * 64) is None


@pytest.fixture
def client(database, order):
    def test_session():
        with Session(database, autoflush=False) as session:
            yield session

    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    app.add_exception_handler(SQLAlchemyError, handle_database_error)
    app.dependency_overrides[get_db] = test_session
    token = create_access_token({"sub": str(order.user_id)})
    with TestClient(
        app, headers={"Authorization": f"Bearer {token}"}, raise_server_exceptions=False
    ) as client:
        yield client


def test_create_order_checks_the_optional_header(client, order, database):
    data = {"product_id": str(order.product_id), "quantity": 1}
    for invalid in ["", "x" * 129, "has space", "a/b", "bad!"]:
        response = client.post("/api/v1/orders", headers={"Idempotency-Key": invalid}, json=data)
        assert response.status_code == 422, invalid
        assert response.json()["detail"][0]["loc"] == ["header", "Idempotency-Key"]

    created_ids = set()
    for key in [None, None, "A", "a", "Sale.1_:-", "x" * 128]:
        headers = {"Idempotency-Key": key} if key else {}
        response = client.post("/api/v1/orders", headers=headers, json=data)
        assert response.status_code == 201, response.text
        created_ids.add(response.json()["id"])
    assert len(created_ids) == 6
    with Session(database) as db:
        assert {str(key) for key in db.scalars(select(OrderModel.id))} == created_ids
        assert len(db.scalars(select(OrderIdempotencyModel)).all()) == 4
        assert db.get(ProductModel, order.product_id).stock == 4


def test_concurrent_retries_create_one_order_and_deduct_stock_once(client, order, database):
    data = {"product_id": str(order.product_id), "quantity": 2}
    headers = {"Idempotency-Key": "sale:retry-1"}

    def submit(_):
        return client.post("/api/v1/orders", headers=headers, json=data)

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(submit, range(20)))

    assert [response.status_code for response in responses] == [201] * 20
    original = responses[0].json()
    assert all(response.json() == original for response in responses)
    with Session(database) as db:
        stored = db.scalars(select(OrderModel)).one()
        key = db.scalars(select(OrderIdempotencyModel)).one()
        assert str(stored.id) == original["id"]
        assert key.order_id == stored.id
        assert key.response_body == original
        assert db.get(ProductModel, order.product_id).stock == 8


def test_concurrent_cancels_refund_once_and_creation_still_replays_original(client, order, database):
    headers = {"Idempotency-Key": "cancel.1"}
    data = {"product_id": str(order.product_id), "quantity": 2}
    created = client.post("/api/v1/orders", headers=headers, json=data)
    assert created.status_code == 201
    original = created.json()
    assert original["status"] == "PENDING"
    url = f"/api/v1/orders/{original['id']}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        cancellations = list(pool.map(client.post, [f"{url}/cancel"] * 2))
    cancellations.append(client.post(f"{url}/cancel"))
    assert [response.status_code for response in cancellations] == [200] * 3
    assert all(response.json() == {**original, "status": "CANCELLED"} for response in cancellations)

    replay = client.post("/api/v1/orders", headers=headers, json=data)
    assert replay.status_code == 201
    assert replay.json() == original
    assert client.get(url).json()["status"] == "CANCELLED"
    with Session(database) as db:
        assert db.scalars(select(OrderModel)).one().status == "CANCELLED"
        assert db.get(ProductModel, order.product_id).stock == 10


def test_lost_response_replays_before_stock_checks_and_rejects_changed_payload(client, order, database):
    headers = {"Idempotency-Key": "retry-after-timeout"}
    data = {"product_id": str(order.product_id), "quantity": 10}
    # Ignore the first response. The second request has no order ID to look up.
    client.post("/api/v1/orders", headers=headers, json=data)
    with Session(database) as db:
        original = db.scalars(select(OrderIdempotencyModel)).one().response_body
        assert db.get(ProductModel, order.product_id).stock == 0

    retry = client.post(
        "/api/v1/orders", headers=headers, json={**data, "product_id": order.product_id.hex.upper()}
    )
    assert retry.status_code == 201
    assert retry.json() == original
    for change in ({"quantity": 1}, {"product_id": str(uuid4())}):
        conflict = client.post("/api/v1/orders", headers=headers, json={**data, **change})
        assert conflict.status_code == 409
        assert conflict.json() == {"detail": "IDEMPOTENCY_KEY_REUSED"}
    with Session(database) as db:
        assert str(db.scalars(select(OrderModel)).one().id) == original["id"]
        assert db.get(ProductModel, order.product_id).stock == 0


def test_two_users_can_use_the_same_key_but_cannot_cancel_each_others_orders(client, order, database):
    other_user = uuid4()
    with Session(database) as db, db.begin():
        db.add(UserModel(id=other_user, username="other", password_hash="hashed"))
    auth = {"Authorization": "Bearer " + create_access_token({"sub": str(other_user)})}
    headers = {"Idempotency-Key": "shared"}
    data = {"product_id": str(order.product_id), "quantity": 2}
    one = client.post("/api/v1/orders", headers=headers, json=data)
    two = client.post("/api/v1/orders", headers={**auth, **headers}, json=data)
    assert one.status_code == two.status_code == 201
    assert one.json()["id"] != two.json()["id"]
    assert one.json()["user_id"] == str(order.user_id)
    assert two.json()["user_id"] == str(other_user)
    with Session(database) as db:
        assert len(db.scalars(select(OrderModel)).all()) == 2
        assert len(db.scalars(select(OrderIdempotencyModel)).all()) == 2
        assert db.get(ProductModel, order.product_id).stock == 6

    url = f"/api/v1/orders/{one.json()['id']}/cancel"
    assert client.post(url, headers=auth).status_code == 403
    assert client.post(url).status_code == 200
    assert client.post(url, headers=auth).status_code == 403


@pytest.mark.parametrize(
    ("table", "check"),
    [("orders", "quantity <> 2"), ("order_idempotency", "response_body IS NULL")],
)
def test_failed_write_rolls_back_stock_order_and_key_then_allows_retry(client, order, database, table, check):
    # These constraints exist only inside this test's private PostgreSQL schema.
    with database.begin() as db:
        db.execute(text(f"ALTER TABLE {table} ADD CONSTRAINT fail_write CHECK ({check})"))
    data = {"product_id": str(order.product_id), "quantity": 2}
    headers = {"Idempotency-Key": "retry-after-rollback"}
    assert client.post("/api/v1/orders", headers=headers, json=data).status_code == 500
    with Session(database) as db:
        assert db.get(ProductModel, order.product_id).stock == 10
        assert db.scalar(select(OrderModel)) is None
        assert db.scalar(select(OrderIdempotencyModel)) is None

    with database.begin() as db:
        db.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT fail_write"))
    retry = client.post("/api/v1/orders", headers=headers, json=data)
    assert retry.status_code == 201
    with Session(database) as db:
        assert db.get(ProductModel, order.product_id).stock == 8
        assert str(db.scalars(select(OrderModel)).one().id) == retry.json()["id"]
        assert db.scalars(select(OrderIdempotencyModel)).one().response_body == retry.json()


def test_failed_refund_keeps_order_pending_and_retry_restores_stock_once(client, order, database):
    data = {"product_id": str(order.product_id), "quantity": 2}
    created = client.post("/api/v1/orders", json=data)
    assert created.status_code == 201
    url = f"/api/v1/orders/{created.json()['id']}/cancel"
    with database.begin() as db:
        db.execute(text("ALTER TABLE products ADD CONSTRAINT fail_refund CHECK (stock <= 8)"))
    assert client.post(url).status_code == 500
    with Session(database) as db:
        assert db.scalars(select(OrderModel)).one().status == "PENDING"
        assert db.get(ProductModel, order.product_id).stock == 8
    with database.begin() as db:
        db.execute(text("ALTER TABLE products DROP CONSTRAINT fail_refund"))
    assert client.post(url).status_code == 200
    assert client.post(url).status_code == 200
    with Session(database) as db:
        assert db.scalars(select(OrderModel)).one().status == "CANCELLED"
        assert db.get(ProductModel, order.product_id).stock == 10


def test_rejected_order_can_retry_after_restock(client, order, database):
    data = {"product_id": str(order.product_id), "quantity": 11}
    headers = {"Idempotency-Key": "restock"}
    assert client.post("/api/v1/orders", headers=headers, json=data).status_code == 400
    with Session(database) as db, db.begin():
        assert db.scalar(select(OrderIdempotencyModel)) is None
        db.get(ProductModel, order.product_id).stock = 11
    assert client.post("/api/v1/orders", headers=headers, json=data).status_code == 201
    with Session(database) as db:
        assert db.get(ProductModel, order.product_id).stock == 0
        assert db.scalars(select(OrderModel)).one().quantity == 11


def test_order_releases_auth_connection_before_starting_the_write(client, order, database):
    events = []
    event.listen(database, "checkout", lambda *_: events.append("checkout"))
    event.listen(database, "checkin", lambda *_: events.append("checkin"))
    data = {"product_id": str(order.product_id), "quantity": 2}
    created = client.post("/api/v1/orders", json=data, headers={"Idempotency-Key": "session-1"})
    assert created.status_code == 201
    assert events == ["checkout", "checkin", "checkout", "checkin"]

    events.clear()
    cancelled = client.post(f"/api/v1/orders/{created.json()['id']}/cancel")
    assert cancelled.status_code == 200
    assert events == ["checkout", "checkin", "checkout", "checkin"]


def test_slot_is_free_when_the_client_receives_a_success_response(monkeypatch, client, order):
    slot = BoundedSemaphore(1)
    monkeypatch.setattr(order_capacity, "_slots", slot)
    available = []

    # Observe the first response bytes. TestClient.post() alone also waits for cleanup.
    async def observe_response(scope, receive, send):
        async def forward(message):
            if message["type"] == "http.response.start":
                acquired = slot.acquire(blocking=False)
                available.append(acquired)
                if acquired:
                    slot.release()
            await send(message)

        await client.app(scope, receive, forward)

    probe = TestClient(observe_response, headers=client.headers)
    try:
        data = {"product_id": str(order.product_id), "quantity": 2}
        created = probe.post("/api/v1/orders", json=data)
        assert created.status_code == 201
        assert probe.post(f"/api/v1/orders/{created.json()['id']}/cancel").status_code == 200
        assert available == [True, True]
    finally:
        probe.close()


def test_lock_timeout_releases_key_and_allows_safe_retries(client, order, database):
    data = {"product_id": str(order.product_id), "quantity": 2}
    headers = {"Idempotency-Key": "retry-after-lock"}

    def assert_db_unavailable(response):
        assert response.status_code == 503
        assert response.json() == {"detail": "DB_TEMPORARILY_UNAVAILABLE"}
        assert response.headers["Retry-After"] == "1"

    with database.begin() as blocker:
        blocker.execute(select(ProductModel.id).where(ProductModel.id == order.product_id).with_for_update())
        assert_db_unavailable(client.post("/api/v1/orders", headers=headers, json=data))
        assert blocker.scalar(select(OrderIdempotencyModel.order_id)) is None
        assert blocker.scalar(select(OrderIdempotencyModel.user_id)) is None
        assert blocker.scalar(select(OrderModel.id)) is None
        assert blocker.scalar(select(ProductModel.stock)) == 10

    created = client.post("/api/v1/orders", headers=headers, json=data)
    assert created.status_code == 201
    url = f"/api/v1/orders/{created.json()['id']}/cancel"
    with database.begin() as blocker:
        blocker.execute(select(ProductModel.id).where(ProductModel.id == order.product_id).with_for_update())
        assert_db_unavailable(client.post(url))
        assert blocker.scalar(select(OrderModel.status)) == "PENDING"
        assert blocker.scalar(select(ProductModel.stock)) == 8

    assert client.post(url).status_code == 200
    assert client.post("/api/v1/orders", headers=headers, json=data).json() == created.json()
    with Session(database) as db:
        assert db.scalars(select(OrderModel)).one().status == "CANCELLED"
        assert db.get(ProductModel, order.product_id).stock == 10
