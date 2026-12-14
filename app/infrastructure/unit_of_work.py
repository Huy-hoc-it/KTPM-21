from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.orm import Session

from app.domain.unit_of_work import UnitOfWork
from app.infrastructure.repositories import (
    SqlAlchemyOrderIdempotencyRepository,
    SqlAlchemyOrderRepository,
    SqlAlchemyProductRepository,
)


@contextmanager
def unit_of_work(db: Session) -> Iterator[UnitOfWork]:
    """Commit the order, stock change and replay record together, or roll them all back."""
    with db.begin():
        yield UnitOfWork(
            order_repo=SqlAlchemyOrderRepository(db),
            product_repo=SqlAlchemyProductRepository(db),
            idempotency_repo=SqlAlchemyOrderIdempotencyRepository(db),
        )
