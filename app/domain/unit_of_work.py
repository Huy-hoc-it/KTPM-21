from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass

from app.domain.repositories import OrderRepository, ProductRepository


@dataclass
class UnitOfWork:
    order_repo: OrderRepository
    product_repo: ProductRepository


UnitOfWorkFactory = Callable[[], AbstractContextManager[UnitOfWork]]
