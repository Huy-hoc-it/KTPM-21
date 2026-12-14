import os
import socket
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryFile
from uuid import uuid4

import pytest

if os.getenv("KTPM_TEST_POSTGRES") != "1":
    pytest.skip("Set KTPM_TEST_POSTGRES=1 to run with Docker", allow_module_level=True)

import httpx
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
API = "/api/v1"


def docker(*args):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture(scope="module")
def database():
    password = uuid4().hex
    container = docker(
        "run", "--rm", "-d", "-p", "127.0.0.1::5432",
        "-e", f"POSTGRES_PASSWORD={password}", "postgres:16-alpine",
    )
    try:
        port = docker("port", container, "5432/tcp").split(":")[-1]
        dsn = f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"
        deadline = time.monotonic() + 30
        while True:
            try:
                db = psycopg.connect(dsn, autocommit=True, connect_timeout=2)
                break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        with db:
            yield db, dsn
    finally:
        docker("stop", "-t", "2", container)


@pytest.fixture(scope="module")
def client(database):
    _, dsn = database
    # Cho phep ca het gio ban giu khoa 2 giay khi chay cung FR-05.
    env = dict(
        os.environ, DATABASE_URL=dsn, SECRET_KEY=uuid4().hex, API_V1_STR=API,
        DB_LOCK_TIMEOUT_MS="6000", DB_STATEMENT_TIMEOUT_MS="8000",
    )
    subprocess.run([sys.executable, "-m", "scripts.seed"], cwd=ROOT, env=env, check=True, timeout=30)
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    with TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as log, httpx.Client(
        base_url=f"http://127.0.0.1:{port}{API}/", timeout=10, trust_env=False,
    ) as http:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(port), "--workers", "1"],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 30
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    ready = http.get("products").status_code == 200
                except httpx.TransportError:
                    ready = False
                if ready:
                    yield http
                    return
                time.sleep(0.1)
            log.seek(0)
            pytest.fail(log.read())
        finally:
            process.terminate()
            process.wait(timeout=10)


def login(client, username, password):
    response = client.post("auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture(scope="module")
def admin(client):
    return login(client, "admin", "admin123")


@pytest.fixture(scope="module")
def customer(client):
    return login(client, "customer1", "password123")


@pytest.fixture(scope="module")
def db(database):
    return database[0]


def create_product(client, admin, stock=10, **fields):
    response = client.post("products", headers=admin, json={
        "name": "Ban phim co", "original_price": "100.00", "flash_sale_price": "79.95",
        "stock": stock, **fields,
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def buy(client, customer, product_id, quantity=1):
    return client.post("orders", headers=customer, json={"product_id": product_id, "quantity": quantity})


def stock_and_orders(db, product_id):
    stock = db.execute("SELECT stock FROM products WHERE id = %s", (product_id,)).fetchone()[0]
    orders = db.execute(
        "SELECT id, quantity, status FROM orders WHERE product_id = %s ORDER BY id", (product_id,),
    ).fetchall()
    return stock, [(str(order_id), quantity, status) for order_id, quantity, status in orders]


def test_qa01_only_50_of_200_orders_succeed(client, admin, customer, db):
    product_id = create_product(client, admin, stock=50)
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _: buy(client, customer, product_id), range(200)))

    assert Counter(r.status_code for r in responses) == {201: 50, 400: 150}
    assert all("het hang" in r.json()["detail"] for r in responses if r.status_code == 400)
    ids = sorted(r.json()["id"] for r in responses if r.status_code == 201)
    assert len(set(ids)) == 50
    assert stock_and_orders(db, product_id) == (0, [(order_id, 1, "PENDING") for order_id in ids])


def test_qa02_order_insert_failure_rolls_back_stock(client, admin, customer, db):
    product_id = create_product(client, admin)
    # Rang buoc chi ap dung cho san pham cua ca thu nay.
    db.execute(sql.SQL("ALTER TABLE orders ADD CONSTRAINT reject_test_order "
                       "CHECK (product_id <> {}) NOT VALID").format(sql.Literal(product_id)))
    try:
        response = buy(client, customer, product_id, 2)
        assert response.status_code == 500
        assert stock_and_orders(db, product_id) == (10, [])
    finally:
        db.execute("ALTER TABLE orders DROP CONSTRAINT reject_test_order")
    retry = buy(client, customer, product_id, 2)
    assert retry.status_code == 201
    assert stock_and_orders(db, product_id) == (8, [(retry.json()["id"], 2, "PENDING")])


def test_qa02_stock_restore_failure_rolls_back_cancellation(client, admin, customer, db):
    product_id = create_product(client, admin)
    response = buy(client, customer, product_id, 2)
    assert response.status_code == 201
    order_id = response.json()["id"]
    db.execute(sql.SQL("ALTER TABLE products ADD CONSTRAINT reject_test_restore "
                       "CHECK (id <> {} OR stock = 8) NOT VALID").format(sql.Literal(product_id)))
    url = f"orders/{order_id}/cancel"
    try:
        response = client.post(url, headers=customer)
        assert response.status_code == 500
        assert stock_and_orders(db, product_id) == (8, [(order_id, 2, "PENDING")])
    finally:
        db.execute("ALTER TABLE products DROP CONSTRAINT reject_test_restore")
    assert client.post(url, headers=customer).status_code == 200
    assert stock_and_orders(db, product_id) == (10, [(order_id, 2, "CANCELLED")])


@contextmanager
def lock_row(db, query, row_id):
    with db.transaction():
        db.execute(query, (row_id,)).fetchone()
        yield


def wait_for_writers(db, count):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        waiting = db.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND cardinality(pg_blocking_pids(pid)) > 0"
        ).fetchone()[0]
        if waiting >= count:
            return
        time.sleep(0.02)
    pytest.fail(f"Expected {count} requests waiting for locks")


def test_qa04_admin_and_customer_change_the_same_stock(client, admin, customer, db):
    product_id = create_product(client, admin)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with lock_row(db, "SELECT id FROM products WHERE id = %s FOR UPDATE", product_id):
            purchase = pool.submit(buy, client, customer, product_id, 2)
            receipt = pool.submit(client.post, f"products/{product_id}/stock-adjustments",
                                   headers=admin, json={"adjustment": 5})
            wait_for_writers(db, 2)
        order = purchase.result()
        assert order.status_code == 201
        assert receipt.result().status_code == 200
    assert stock_and_orders(db, product_id) == (13, [(order.json()["id"], 2, "PENDING")])


def test_cancel_twice_in_parallel_restores_stock_once(client, admin, customer, db):
    product_id = create_product(client, admin)
    response = buy(client, customer, product_id, 2)
    assert response.status_code == 201
    order = response.json()
    assert Decimal(order["unit_price"]) == Decimal("79.95")
    assert Decimal(order["total_price"]) == Decimal("159.90")
    order_id = order["id"]
    url = f"orders/{order_id}/cancel"
    assert client.post(url, headers=admin).status_code == 403
    with ThreadPoolExecutor(max_workers=2) as pool:
        with lock_row(db, "SELECT id FROM orders WHERE id = %s FOR UPDATE", order_id):
            requests = [pool.submit(client.post, url, headers=customer) for _ in range(2)]
            wait_for_writers(db, 2)
        for request in requests:
            result = request.result()
            assert result.status_code == 200
            assert result.json() == {**order, "status": "CANCELLED"}
    assert client.post(url, headers=customer).status_code == 200
    assert client.post(url, headers=admin).status_code == 403
    assert stock_and_orders(db, product_id) == (10, [(order_id, 2, "CANCELLED")])


def test_order_quantity_access_and_missing_order(client, admin, customer, db):
    product_id = create_product(client, admin, stock=20)
    assert buy(client, {}, product_id).status_code == 401
    assert buy(client, customer, product_id, 0).status_code == 422
    assert buy(client, customer, product_id, 21).status_code == 400
    assert client.post(f"orders/{uuid4()}/cancel", headers=customer).status_code == 404
    assert stock_and_orders(db, product_id) == (20, [])
    response = buy(client, customer, product_id, 20)
    assert response.status_code == 201
    assert stock_and_orders(db, product_id) == (0, [(response.json()["id"], 20, "PENDING")])


def test_confirmed_order_cannot_be_cancelled_or_its_product_deleted(client, admin, customer, db):
    product_id = create_product(client, admin)
    response = buy(client, customer, product_id)
    assert response.status_code == 201
    order_id = response.json()["id"]
    db.execute("UPDATE orders SET status = 'CONFIRMED' WHERE id = %s", (order_id,))
    assert client.post(f"orders/{order_id}/cancel", headers=customer).status_code == 400
    assert client.delete(f"products/{product_id}", headers=admin).status_code == 409
    assert stock_and_orders(db, product_id) == (9, [(order_id, 1, "CONFIRMED")])


def test_delete_product_without_orders(client, admin):
    product_id = create_product(client, admin)
    url = f"products/{product_id}"
    assert client.delete(url, headers=admin).status_code == 204
    assert client.get(url).status_code == 404
    assert client.patch(url, headers=admin, json={"name": "Ten moi"}).status_code == 404
    assert client.post(f"{url}/stock-adjustments", headers=admin, json={"adjustment": 1}).status_code == 404


def test_adjustment_limits_and_permissions(client, admin, customer, db):
    product_id = create_product(client, admin, stock=0)
    url = f"products/{product_id}/stock-adjustments"
    assert client.post(url, headers=customer, json={"adjustment": 1}).status_code == 403
    assert client.post(url, headers=admin, json={"adjustment": -1}).status_code == 400
    assert client.post(url, headers=admin, json={"adjustment": 1_000_000}).status_code == 200
    assert client.post(url, headers=admin, json={"adjustment": 1}).status_code == 400
    assert stock_and_orders(db, product_id) == (1_000_000, [])
    assert client.post(url, headers=admin, json={"adjustment": -1_000_000}).status_code == 200
    assert stock_and_orders(db, product_id) == (0, [])


def test_patch_waits_for_stock_change_and_only_writes_sent_fields(client, admin, db):
    product_id = create_product(client, admin, description="Mo ta")
    url = f"products/{product_id}"
    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.transaction():
            db.execute("UPDATE products SET stock = 8, name = 'Ban phim Pro' WHERE id = %s", (product_id,))
            pending = pool.submit(client.patch, url, headers=admin, json={"description": None})
            wait_for_writers(db, 1)
        response = pending.result()
    assert response.status_code == 200
    assert response.json()["description"] is None
    assert response.json()["name"] == "Ban phim Pro"
    assert response.json()["stock"] == 8
    invalid = client.patch(url, headers=admin, json={"name": "Ten moi", "flash_sale_price": "120"})
    assert invalid.status_code == 400
    assert client.get(url).json() == response.json()
    assert stock_and_orders(db, product_id) == (8, [])


def test_closed_upcoming_and_inactive_products_cannot_be_sold(client, admin, customer, db):
    product_id = create_product(client, admin, end_time="2020-01-01T00:00:00Z")
    url = f"products/{product_id}"
    assert buy(client, customer, product_id).status_code == 400
    upcoming = {"end_time": None, "start_time": "2100-01-01T07:00:00+07:00"}
    response = client.patch(url, headers=admin, json=upcoming)
    assert response.status_code == 200
    assert response.json()["start_time"] == "2100-01-01T00:00:00"
    assert buy(client, customer, product_id).status_code == 400
    inactive = {"start_time": None, "status": "INACTIVE"}
    assert client.patch(url, headers=admin, json=inactive).status_code == 200
    assert buy(client, customer, product_id).status_code == 400
    assert stock_and_orders(db, product_id) == (10, [])


def test_sale_ends_while_order_waits_for_product_lock(client, admin, customer, db):
    product_id = create_product(client, admin)
    db.execute(
        "UPDATE products SET end_time = timezone('UTC', clock_timestamp()) + interval '2 seconds' "
        "WHERE id = %s", (product_id,),
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with lock_row(db, "SELECT id FROM products WHERE id = %s FOR UPDATE", product_id):
            request = pool.submit(buy, client, customer, product_id)
            wait_for_writers(db, 1)
            db.execute("SELECT pg_sleep_until(end_time AT TIME ZONE 'UTC') FROM products WHERE id = %s",
                       (product_id,))
        assert request.result().status_code == 400
    assert stock_and_orders(db, product_id) == (10, [])


def test_order_uses_price_after_waiting_for_update(client, admin, customer, db):
    product_id = create_product(client, admin)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.transaction():
            db.execute("UPDATE products SET flash_sale_price = 69.25 WHERE id = %s", (product_id,))
            request = pool.submit(buy, client, customer, product_id, 3)
            wait_for_writers(db, 1)
        response = request.result()
    assert response.status_code == 201
    assert Decimal(response.json()["unit_price"]) == Decimal("69.25")
    assert Decimal(response.json()["total_price"]) == Decimal("207.75")
    assert stock_and_orders(db, product_id) == (7, [(response.json()["id"], 3, "PENDING")])
