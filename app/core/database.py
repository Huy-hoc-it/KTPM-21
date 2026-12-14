import logging
from time import perf_counter

from sqlalchemy import create_engine, event
from sqlalchemy.exc import TimeoutError
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import QueuePool

from app.core.config import settings


logger = logging.getLogger("uvicorn.error.database")


class TimedQueuePool(QueuePool):
    def connect(self):
        started = perf_counter()
        try:
            connection = super().connect()
        except TimeoutError:
            logger.warning("event=db_pool_timeout duration_ms=%.2f", (perf_counter() - started) * 1000)
            raise
        logger.debug("event=db_checkout duration_ms=%.2f", (perf_counter() - started) * 1000)
        return connection


# Cau hinh engine ket noi PostgreSQL
engine = create_engine(
    settings.DATABASE_URL,
    poolclass=TimedQueuePool,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
    pool_timeout=settings.DB_POOL_TIMEOUT_SECONDS,
    connect_args={
        "connect_timeout": settings.DB_CONNECT_TIMEOUT_SECONDS,
        "options": (
            f"-c lock_timeout={settings.DB_LOCK_TIMEOUT_MS} "
            f"-c statement_timeout={settings.DB_STATEMENT_TIMEOUT_MS}"
        ),
    },
)


@event.listens_for(engine, "checkout")
def record_checkout(_connection, entry, _proxy):
    entry.record_info["checked_out_at"] = perf_counter()


@event.listens_for(engine, "checkin")
def record_checkin(_connection, entry):
    started = entry.record_info.pop("checked_out_at", None)
    if started is not None:
        logger.debug("event=db_checkin held_ms=%.2f", (perf_counter() - started) * 1000)


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    with SessionLocal() as db:
        yield db
