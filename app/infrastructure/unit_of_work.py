from collections.abc import Iterator
from contextlib import contextmanager

from app.core.database import SessionLocal
from app.domain.unit_of_work import UnitOfWork
from app.infrastructure.repositories import SqlAlchemyOrderRepository, SqlAlchemyProductRepository


@contextmanager
def unit_of_work() -> Iterator[UnitOfWork]:
    # Hai repository dung chung transaction. Loi o bat ky buoc nao deu rollback.
    with SessionLocal.begin() as db:
        yield UnitOfWork(
            order_repo=SqlAlchemyOrderRepository(db),
            product_repo=SqlAlchemyProductRepository(db),
        )
