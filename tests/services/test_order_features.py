from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.core.datetime_utils import utc_now
from app.domain.exceptions import ForbiddenException, NotFoundException, OutOfStockException, ValidationException
from app.domain.models import Product
from app.domain.unit_of_work import UnitOfWork
from app.services.order_service import OrderService


class FakeProductRepository:
    def __init__(self, product, reservation_succeeds=True):
        self.product = product
        self.reservation_succeeds = reservation_succeeds

    def get_by_id(self, product_id):
        return self.product if self.product.id == product_id else None

    def reserve_stock(self, product_id, quantity):
        if (
            not self.reservation_succeeds
            or self.product.id != product_id
            or self.product.sale_state() != "AVAILABLE"
            or self.product.stock < quantity
        ):
            return None
        self.product.stock -= quantity
        return self.product

    def release_stock(self, product_id, quantity):
        if self.product.id != product_id:
            return None
        self.product.stock += quantity
        return self.product


class FakeOrderRepository:
    def __init__(self, create_error=None):
        self.orders = []
        self.create_error = create_error

    def create(self, order):
        if self.create_error:
            raise self.create_error
        self.orders.append(order)
        return order

    def get_by_id(self, order_id):
        return next((order for order in self.orders if order.id == order_id), None)

    def list_by_user_id(self, user_id, status=None, offset=0, limit=None):
        orders = [order for order in self.orders if order.user_id == user_id]
        if status:
            orders = [order for order in orders if order.status == status]
        return orders[offset:] if limit is None else orders[offset : offset + limit]

    def cancel_pending(self, order_id, user_id):
        order = self.get_by_id(order_id)
        if not order or order.user_id != user_id or order.status != "PENDING":
            return None
        order.status = "CANCELLED"
        return order


def make_product(**overrides):
    values = {
        "id": uuid4(),
        "name": "Ban phim co",
        "description": None,
        "original_price": Decimal("1200000.00"),
        "flash_sale_price": Decimal("899999.99"),
        "stock": 30,
        "start_time": None,
        "end_time": None,
        "status": "ACTIVE",
        "created_at": utc_now(),
    }
    values.update(overrides)
    return Product(**values)


def make_service(product, order_repository=None, reservation_succeeds=True):
    order_repository = order_repository or FakeOrderRepository()
    product_repository = FakeProductRepository(product, reservation_succeeds)

    @contextmanager
    def unit_of_work():
        stock = product.stock
        orders = deepcopy(order_repository.orders)
        try:
            yield UnitOfWork(order_repository, product_repository, idempotency_repo=None)
        except Exception:
            product.stock = stock
            order_repository.orders = orders
            raise

    return OrderService(order_repository, unit_of_work)


def test_create_order_calculates_total_and_reduces_stock():
    product = make_product(stock=10)
    service = make_service(product)

    order = service.create_order(uuid4(), product.id, 3)

    assert order.unit_price == Decimal("899999.99")
    assert order.total_price == Decimal("2699999.97")
    assert product.stock == 7


@pytest.mark.parametrize("quantity", [0, -1, True, Decimal("1.5")])
def test_create_order_rejects_invalid_quantity(quantity):
    product = make_product()
    service = make_service(product)

    with pytest.raises(ValidationException):
        service.create_order(uuid4(), product.id, quantity)


def test_create_order_enforces_quantity_limit():
    product = make_product(stock=100)
    service = make_service(product)

    with pytest.raises(ValidationException, match="toi da 20"):
        service.create_order(uuid4(), product.id, 21)


@pytest.mark.parametrize(
    ("start_delta", "end_delta", "message"),
    [
        (timedelta(minutes=5), timedelta(hours=1), "chua bat dau"),
        (timedelta(hours=-2), timedelta(minutes=-1), "da ket thuc"),
    ],
)
def test_create_order_requires_open_sale_window(start_delta, end_delta, message):
    now = utc_now()
    product = make_product(start_time=now + start_delta, end_time=now + end_delta)
    service = make_service(product)

    with pytest.raises(ValidationException, match=message):
        service.create_order(uuid4(), product.id, 1)


def test_create_order_reports_sold_out_product():
    product = make_product(stock=0)
    service = make_service(product)

    with pytest.raises(OutOfStockException, match="het hang"):
        service.create_order(uuid4(), product.id, 1)


def test_create_order_rejects_when_atomic_reservation_loses_race():
    product = make_product(stock=2)
    service = make_service(product, reservation_succeeds=False)

    with pytest.raises(OutOfStockException, match="khong du"):
        service.create_order(uuid4(), product.id, 1)
    assert product.stock == 2


def test_create_order_rolls_back_stock_when_order_write_fails():
    product = make_product(stock=5)
    order_repository = FakeOrderRepository(create_error=RuntimeError("database unavailable"))
    service = make_service(product, order_repository)

    with pytest.raises(RuntimeError, match="database unavailable"):
        service.create_order(uuid4(), product.id, 2)
    assert product.stock == 5


def test_cancel_pending_order_restores_stock_once():
    product = make_product(stock=10)
    service = make_service(product)
    user_id = uuid4()
    order = service.create_order(user_id, product.id, 3)

    cancelled = service.cancel_order(order.id, user_id)

    assert cancelled.status == "CANCELLED"
    assert product.stock == 10
    assert service.cancel_order(order.id, user_id) == cancelled
    assert product.stock == 10


@pytest.mark.parametrize("status", ["CONFIRMED", "COMPLETED"])
def test_cancel_order_rejects_non_pending_status(status):
    product = make_product(stock=10)
    service = make_service(product)
    user_id = uuid4()
    order = service.create_order(user_id, product.id, 1)
    order.status = status

    with pytest.raises(ValidationException, match="dang cho xu ly"):
        service.cancel_order(order.id, user_id)


@pytest.mark.parametrize("new_state", ["CONFIRMED", "COMPLETED", "CANCELLED"])
def test_cancel_order_detects_competing_status_transition(new_state):
    product = make_product(stock=10)
    service = make_service(product)
    user_id = uuid4()
    order = service.create_order(user_id, product.id, 2)

    def lose_race(order_id, user_id):
        order.status = new_state

    service.order_repo.cancel_pending = lose_race
    if new_state == "CANCELLED":
        assert service.cancel_order(order.id, user_id).status == "CANCELLED"
    else:
        with pytest.raises(ValidationException, match="dang cho xu ly"):
            service.cancel_order(order.id, user_id)
    assert product.stock == 8


def test_cancel_order_requires_owner_even_after_cancellation():
    product = make_product(stock=10)
    service = make_service(product)
    owner = uuid4()
    order = service.create_order(owner, product.id, 2)
    with pytest.raises(ForbiddenException):
        service.cancel_order(order.id, uuid4())
    assert product.stock == 8
    service.cancel_order(order.id, owner)
    with pytest.raises(ForbiddenException):
        service.cancel_order(order.id, uuid4())
    assert product.stock == 10


def test_cancel_order_rejects_unknown_id():
    service = make_service(make_product())
    with pytest.raises(NotFoundException):
        service.cancel_order(uuid4(), uuid4())


def test_cancel_order_rolls_back_status_when_stock_cannot_be_restored(monkeypatch):
    product = make_product(stock=10)
    service = make_service(product)
    owner = uuid4()
    order = service.create_order(owner, product.id, 2)
    monkeypatch.setattr(FakeProductRepository, "release_stock", lambda *args: None)

    with pytest.raises(ValidationException, match="hoan lai"):
        service.cancel_order(order.id, owner)
    assert service.get_order_detail(order.id, owner).status == "PENDING"
    assert product.stock == 8


def test_list_orders_filters_status_and_applies_pagination():
    product = make_product(stock=30)
    service = make_service(product)
    user_id = uuid4()
    orders = [service.create_order(user_id, product.id, 1) for _ in range(5)]
    orders[1].status = "CANCELLED"
    orders[3].status = "CANCELLED"

    result = service.list_user_orders(
        user_id,
        order_status="pending",
        offset=1,
        limit=2,
    )

    assert result == [orders[2], orders[4]]


@pytest.mark.parametrize(
    "options",
    [
        {"order_status": "UNKNOWN"},
        {"offset": -1},
        {"limit": 0},
        {"limit": 101},
    ],
)
def test_list_orders_rejects_invalid_filter_options(options):
    service = make_service(make_product())

    with pytest.raises(ValidationException):
        service.list_user_orders(uuid4(), **options)


def test_order_summary_counts_statuses_and_excludes_cancelled_spending():
    product = make_product(stock=20, flash_sale_price=Decimal("100.00"))
    service = make_service(product)
    user_id = uuid4()
    pending = service.create_order(user_id, product.id, 2)
    completed = service.create_order(user_id, product.id, 3)
    cancelled = service.create_order(user_id, product.id, 1)
    completed.status = "COMPLETED"
    cancelled.status = "CANCELLED"

    summary = service.get_user_order_summary(user_id)

    assert summary == {
        "total_orders": 3,
        "pending_orders": 1,
        "completed_orders": 1,
        "cancelled_orders": 1,
        "total_spent": Decimal("500.00"),
    }
    assert pending.status == "PENDING"
