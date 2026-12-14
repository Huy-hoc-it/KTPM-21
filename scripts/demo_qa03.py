"""Run the lost-response demo over HTTP against a private PostgreSQL schema."""

import argparse
import json
import os
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

import httpx
import uvicorn
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.schema import CreateSchema, DropSchema


@contextmanager
def demo_database(test_url: str):
    with ExitStack() as cleanup:
        admin = create_engine(test_url)
        cleanup.callback(admin.dispose)
        schema = f"qa03_{uuid4().hex}"
        with admin.begin() as db:
            db.execute(CreateSchema(schema))

        @cleanup.callback
        def drop_schema():
            with admin.begin() as db:
                db.execute(DropSchema(schema, cascade=True))

        # The CLI runs in a fresh process. Configure the search path before the app imports.
        url = admin.url.update_query_dict({"options": f"-csearch_path={schema}"})
        os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)
        from app.core.database import engine

        if engine.url != url:
            raise RuntimeError("Ứng dụng chưa kết nối đúng schema thử nghiệm.")
        cleanup.callback(engine.dispose)
        yield engine


@contextmanager
def local_api():
    from app.main import app

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 20
            while not server.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("API thử nghiệm không khởi động được.")
                time.sleep(0.05)
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=6) as client:
                yield client
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            if worker.is_alive():
                raise RuntimeError("API thử nghiệm chưa dừng sau 10 giây.")


def prepare(engine: Engine, client: httpx.Client):
    from app.core.security import create_access_token
    from app.infrastructure.models import ProductModel, UserModel

    user_id, product_id = uuid4(), uuid4()
    with engine.begin() as db:
        db.execute(UserModel.__table__.insert(), {"id": user_id, "username": "buyer", "password_hash": "!"})
        db.execute(
            ProductModel.__table__.insert(),
            {"id": product_id, "name": "QA-03", "original_price": 12, "flash_sale_price": 10, "stock": 10},
        )
    client.headers["Authorization"] = "Bearer " + create_access_token({"sub": str(user_id)})
    return {"product_id": str(product_id), "quantity": 2}


def snapshot(engine: Engine):
    # There is exactly one product in the private schema. Read committed state on a
    # separate connection, independently of which responses reached the buyer.
    with engine.connect() as db:
        stock = db.scalars(text("SELECT stock FROM products")).one()
        orders = db.execute(text("SELECT id, status, quantity FROM orders")).all()
        keys = db.execute(text("SELECT order_id, response_body FROM order_idempotency")).all()
    active = sum(row.quantity for row in orders if row.status != "CANCELLED")
    if len(orders) != 1 or len(keys) != 1 or keys[0].order_id != orders[0].id:
        raise RuntimeError(f"Cần một đơn gắn với một khóa, có {len(orders)} đơn và {len(keys)} khóa.")
    result = {
        "order_id": str(orders[0].id),
        "status": orders[0].status,
        "orders": len(orders),
        "keys": len(keys),
        "stock": stock,
        "active_quantity": active,
        "stock_error": stock + active - 10,
    }
    if result["stock_error"] != 0:
        raise RuntimeError(f"Sai lệch kho: {result['stock_error']}")
    return result, keys[0].response_body


def cancel_and_replay(engine, client, orders, headers, body, original):
    detail_url = f"{orders}/{original['id']}"
    cancel_url = f"{detail_url}/cancel"
    with ThreadPoolExecutor(max_workers=2) as pool:
        cancellations = list(pool.map(client.post, [cancel_url, cancel_url]))
    cancellations.append(client.post(cancel_url))
    cancelled = {**original, "status": "CANCELLED"}
    if any(r.status_code != 200 or r.json() != cancelled for r in cancellations):
        raise RuntimeError("Các lượt hủy phải cùng trả 200 với đơn CANCELLED.")

    replay = client.post(orders, headers=headers, json=body)
    current = client.get(detail_url)
    if replay.status_code != 201 or replay.json() != original or original["status"] != "PENDING":
        raise RuntimeError("Gửi lại sau khi hủy phải trả phản hồi PENDING ban đầu.")
    if current.status_code != 200 or current.json() != cancelled:
        raise RuntimeError("Tra cứu phải trả đơn đã hủy.")
    final, saved = snapshot(engine)
    if final["order_id"] != original["id"] or final["status"] != "CANCELLED" or saved != original:
        raise RuntimeError("Trạng thái đơn hoặc phản hồi đã lưu không khớp sau khi hủy.")
    print("5. Hai lượt hủy đồng thời và một lượt hủy lại đều nhận 200. Kho trở về 10.")
    print("6. Gửi lại yêu cầu tạo đơn trả 201 PENDING. Tra cứu đơn trả 200 CANCELLED.")
    return {
        "cancel_statuses": [r.status_code for r in cancellations],
        "replay_status": replay.json()["status"],
        "current_status": current.json()["status"],
        "after_cancel": final,
    }


def demonstrate(engine: Engine, client: httpx.Client) -> dict:
    from app.core.config import settings

    orders = f"{settings.API_V1_STR}/orders"
    body = prepare(engine, client)
    headers = {"Idempotency-Key": "qa03:cart-1"}
    print("1. Kho đầu 10. Khách đặt 2 món với khóa qa03:cart-1.")
    # Close the first response without consuming its body. The buyer never sees an ID.
    with client.stream("POST", orders, headers=headers, json=body):
        pass
    committed, original = snapshot(engine)
    if committed["stock"] != 8 or committed["status"] != "PENDING":
        raise RuntimeError("Lần đặt đầu chưa tạo đúng đơn PENDING mua 2 món.")
    print("2. Bỏ qua phản hồi đầu. PostgreSQL đã ghi 1 đơn, 1 khóa, kho còn 8.")

    def submit(_):
        return client.post(orders, headers=headers, json=body)

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(submit, range(20)))
    for response in responses:
        response.raise_for_status()
        if response.status_code != 201 or response.json() != original:
            raise RuntimeError("Gửi lại không trả đúng phản hồi 201 đã lưu.")
    ids = {r.json()["id"] for r in responses}
    if ids != {committed["order_id"]}:
        raise RuntimeError("Mã đơn trả về không khớp đơn trong PostgreSQL.")
    print(f"3. 20/20 lượt gửi lại qua 8 client nhận cùng 201, mã đơn {original['id']}.")

    changed = client.post(orders, headers=headers, json={**body, "quantity": 1})
    invalid = client.post(orders, headers={"Idempotency-Key": "bad key"}, json=body)
    if changed.status_code != 409 or changed.json() != {"detail": "IDEMPOTENCY_KEY_REUSED"}:
        raise RuntimeError("Cùng khóa, đổi số lượng phải trả 409 IDEMPOTENCY_KEY_REUSED.")
    if invalid.status_code != 422:
        raise RuntimeError("Khóa sai định dạng phải trả 422.")
    after, saved = snapshot(engine)
    if after != committed or saved != original:
        raise RuntimeError("Gửi lại đã làm thay đổi dữ liệu.")
    print("4. Đổi số lượng nhận 409. Khóa sai nhận 422. Vẫn có 1 đơn, 1 khóa, kho còn 8.")
    return {
        "after_loss": committed,
        "retry": {
            "status_code": responses[0].status_code,
            "order_id": responses[0].json()["id"],
            "responses_201": sum(r.status_code == 201 for r in responses),
            "unique_orders": len(ids),
        },
        "changed_payload": changed.status_code,
        "invalid_key": invalid.status_code,
        "after_retry": after,
        **cancel_and_replay(engine, client, orders, headers, body, original),
    }


def main():
    parser = argparse.ArgumentParser(description="Demo QA-03 qua HTTP và PostgreSQL.")
    parser.add_argument("--temp-db", action="store_true", help="Tạo PostgreSQL tạm bằng gói pgserver.")
    parser.add_argument("--report", type=Path, help="Ghi kết quả đối soát dạng JSON.")
    args = parser.parse_args()
    with ExitStack() as stack:
        if args.temp_db:
            try:
                import pgserver
            except ImportError:
                parser.error("Cài pgserver hoặc bỏ --temp-db và đặt TEST_DATABASE_URL.")
            folder = stack.enter_context(TemporaryDirectory(prefix="qa03-"))
            server = stack.enter_context(pgserver.get_server(Path(folder) / "db", cleanup_mode="delete"))
            url = server.get_uri()
        else:
            url = os.environ.get("TEST_DATABASE_URL")
            if not url or make_url(url).get_backend_name() != "postgresql":
                parser.error("Cần đặt TEST_DATABASE_URL trỏ tới PostgreSQL thử nghiệm hoặc dùng --temp-db.")
        with demo_database(url) as engine, local_api() as client:
            result = demonstrate(engine, client)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("QA-03 đạt. Đã dọn schema thử nghiệm.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
