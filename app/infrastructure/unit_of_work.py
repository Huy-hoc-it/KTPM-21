from sqlalchemy.orm import Session, SessionTransaction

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

    def transaction(self) -> SessionTransaction:
        return self.db.begin()
