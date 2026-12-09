from contextlib import AbstractContextManager
from typing import Protocol

from app.domain.repositories import OrderIdempotencyRepository, OrderRepository, ProductRepository


class OrderUnitOfWork(Protocol):
    orders: OrderRepository
    products: ProductRepository
    idempotency: OrderIdempotencyRepository

    def transaction(self) -> AbstractContextManager[object]:
        """Commit all order writes together on success, or roll them all back."""
        ...
