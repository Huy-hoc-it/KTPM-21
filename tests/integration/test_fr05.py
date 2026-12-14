from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from importlib import import_module
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4

import pytest


if os.environ.get("KTPM_TEST_POSTGRES") != "1":
    pytest.skip("Set KTPM_TEST_POSTGRES=1 to run the Docker PostgreSQL tests", allow_module_level=True)

httpx = import_module("httpx")
psycopg2 = import_module("psycopg2")


ROOT = Path(__file__).resolve().parents[2]
API = "/api/v1"


def docker(*args):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def wait_until(check, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    pytest.fail("Condition did not become true before the deadline")


def unused_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    password = uuid4().hex
    db_port = unused_port()
    container = docker(
        "run", "-d", "-p", f"127.0.0.1:{db_port}:5432",
        "-e", f"POSTGRES_PASSWORD={password}", "postgres:16-alpine",
    )
    try:
        dsn = f"postgresql://postgres:{password}@127.0.0.1:{db_port}/postgres"

        def database_online():
            try:
                with closing(psycopg2.connect(dsn, connect_timeout=1)):
                    return True
            except psycopg2.OperationalError:
                return False

        wait_until(database_online, timeout=25)
        env = dict(
            os.environ, DATABASE_URL=dsn, SECRET_KEY=uuid4().hex,
            API_V1_STR=API, ORDER_MAX_IN_FLIGHT="1",
            DB_LOCK_TIMEOUT_MS="3000", DB_STATEMENT_TIMEOUT_MS="5000",
        )
        subprocess.run([sys.executable, "-m", "scripts.seed"], cwd=ROOT, env=env, check=True, timeout=20)
        port = unused_port()
        logfile = tmp_path_factory.mktemp("fr05") / "server.log"
        with logfile.open("w", encoding="utf-8") as log, httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=8, trust_env=False,
        ) as client:
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port),
                 "--workers", "1", "--log-level", "debug"],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                def backend_online():
                    if process.poll() is not None:
                        pytest.fail(logfile.read_text(encoding="utf-8", errors="replace"))
                    try:
                        return client.get("/health").status_code == 200
                    except httpx.TransportError:
                        return False

                wait_until(backend_online)
                yield client, container, dsn, logfile
            finally:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=8)
    finally:
        docker("rm", "-f", "-v", container)


def login(client, username, password):
    response = client.post(f"{API}/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def create_product(client):
    admin = login(client, "admin", "admin123")
    response = client.post(
        f"{API}/products", headers=admin,
        json={"name": f"FR-05 {uuid4().hex}", "original_price": 100, "flash_sale_price": 80, "stock": 10},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_readiness_and_order_recover_when_postgres_restarts(server):
    client, container, _, _ = server
    product_id = create_product(client)
    headers = login(client, "customer1", "password123")
    response = client.get("/ready")
    assert (response.status_code, response.json()) == (200, {"status": "ready"})
    docker("stop", "-t", "2", container)
    try:
        response = client.get("/ready")
        assert (response.status_code, response.json()) == (503, {"status": "not_ready"})
        response = client.get("/health")
        assert (response.status_code, response.json()) == (200, {"status": "healthy", "database": "disconnected"})
        response = client.get(f"{API}/products/{product_id}")
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "1"
        assert response.json() == {"detail": "DB_TEMPORARILY_UNAVAILABLE"}
    finally:
        docker("start", container)
    wait_until(lambda: client.get("/ready").status_code == 200)
    response = client.post(f"{API}/orders", headers=headers, json={"product_id": product_id, "quantity": 1})
    assert response.status_code == 201, response.text


@contextmanager
def lock_product(dsn, product_id):
    with (
        closing(psycopg2.connect(dsn, connect_timeout=2)) as connection,
        connection,
        connection.cursor() as cursor,
    ):
        cursor.execute("SELECT id FROM products WHERE id = %s FOR UPDATE", (product_id,))
        yield connection.get_backend_pid()


def wait_for_blocked_write(dsn, blocker_pid):
    with closing(psycopg2.connect(dsn, connect_timeout=2)) as connection:
        connection.autocommit = True
        with connection.cursor() as cursor:
            def blocked():
                cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid)))", (blocker_pid,))
                return cursor.fetchone()[0]

            wait_until(blocked, timeout=2)


def test_order_and_cancel_share_capacity_while_reads_stay_available(server):
    client, _, dsn, _ = server
    product_id = create_product(client)
    headers = login(client, "customer1", "password123")
    orders = f"{API}/orders"
    product = f"{API}/products/{product_id}"
    payload = {"product_id": product_id, "quantity": 1}
    original = client.post(orders, headers=headers, json=payload)
    assert original.status_code == 201, original.text
    order_url = f"{orders}/{original.json()['id']}"
    with ThreadPoolExecutor(max_workers=1) as pool:
        with lock_product(dsn, product_id) as blocker:
            pending = pool.submit(client.post, orders, headers=headers, json=payload)
            wait_for_blocked_write(dsn, blocker)
            for path, body in [(orders, payload), (f"{order_url}/cancel", None)]:
                response = client.post(path, headers=headers, json=body, timeout=2)
                assert response.status_code == 503
                assert response.headers["Retry-After"] == "1"
                assert response.json() == {"detail": "ORDER_CAPACITY_EXCEEDED"}
            response = client.post(orders, json=payload, timeout=2)
            assert response.json() == {"detail": "ORDER_CAPACITY_EXCEEDED"}
            assert client.get(product, timeout=2).json()["stock"] == 9
            assert client.get(order_url, headers=headers, timeout=2).json()["status"] == "PENDING"
        assert pending.result().status_code == 201
    def cancel_after_release():
        response = client.post(f"{order_url}/cancel", headers=headers)
        if response.status_code == 503 and response.json()["detail"] == "ORDER_CAPACITY_EXCEEDED":
            return False
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "CANCELLED"
        return True

    wait_until(cancel_after_release, timeout=2)
    assert client.get(product).json()["stock"] == 9


def test_database_lock_timeout_releases_order_capacity(server):
    client, _, dsn, logfile = server
    product_id = create_product(client)
    headers = login(client, "customer1", "password123")
    orders = f"{API}/orders"
    payload = {"product_id": product_id, "quantity": 1}
    with lock_product(dsn, product_id):
        response = client.post(orders, headers=headers, json=payload)
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "1"
        assert response.json() == {"detail": "DB_TEMPORARILY_UNAVAILABLE"}
    assert client.get(f"{API}/products/{product_id}").json()["stock"] == 10

    def auth_after_release():
        response = client.post(orders, json=payload)
        if response.status_code == 503 and response.json()["detail"] == "ORDER_CAPACITY_EXCEEDED":
            return False
        assert response.status_code == 401, response.text
        return True

    wait_until(auth_after_release, timeout=2)

    def order_after_auth_error():
        response = client.post(orders, headers=headers, json=payload)
        if response.status_code == 503 and response.json()["detail"] == "ORDER_CAPACITY_EXCEEDED":
            return False
        assert response.status_code == 201, response.text
        return True

    wait_until(order_after_auth_error, timeout=2)
    assert client.get(f"{API}/products/{product_id}").json()["stock"] == 9
    logs = logfile.read_text(encoding="utf-8")
    assert "event=db_request_unavailable" in logs
    assert "event=db_checkout duration_ms=" in logs
    assert "event=db_checkin held_ms=" in logs
