from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.orm import Session

from app.infrastructure.repositories import (
    SqlAlchemyOrderIdempotencyRepository,
    SqlAlchemyOrderRepository,
    SqlAlchemyProductRepository,
)


class SqlAlchemyOrderUnitOfWork:
    def __init__(self, db: Session):
        self.db = db
        self.orders = SqlAlchemyOrderRepository(db)
        self.products = SqlAlchemyProductRepository(db)
        self.idempotency = SqlAlchemyOrderIdempotencyRepository(db)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        # Authentication can already have started a transaction on this request's session.
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
