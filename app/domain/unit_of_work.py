from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass

from app.domain.repositories import OrderIdempotencyRepository, OrderRepository, ProductRepository


@dataclass
class UnitOfWork:
    order_repo: OrderRepository
    product_repo: ProductRepository
    idempotency_repo: OrderIdempotencyRepository


UnitOfWorkFactory = Callable[[], AbstractContextManager[UnitOfWork]]
