import logging
from itertools import count
from pathlib import Path
from time import perf_counter

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import QueuePool

from app.core.config import Settings, settings

logger = logging.getLogger("uvicorn.error.database")
_pool_timeouts = count(1)


class TimedQueuePool(QueuePool):
    def connect(self):
        start = perf_counter()
        try:
            connection = super().connect()
        except PoolTimeout:
            logger.warning(
                "db_pool_timeout count=%d wait_ms=%.2f", next(_pool_timeouts), (perf_counter() - start) * 1000
            )
            raise
        acquired = perf_counter()
        connection.info["checkout"] = (acquired, (acquired - start) * 1000)
        return connection


def _log_checkin(_connection, record):
    timing = record.info.pop("checkout", None)
    if timing is not None:
        acquired, wait_ms = timing
        logger.debug("db_connection wait_ms=%.2f hold_ms=%.2f", wait_ms, (perf_counter() - acquired) * 1000)


def create_db_engine(config: Settings) -> Engine:
    url = make_url(config.DATABASE_URL)
    # Keep URL options such as the isolated search_path used by integration tests.
    options = (
        f"{url.query.get('options', '')} -c lock_timeout={config.DB_LOCK_TIMEOUT_MS} "
        f"-c statement_timeout={config.DB_STATEMENT_TIMEOUT_MS}"
    ).strip()
    db_engine = create_engine(
        url,
        pool_pre_ping=True,
        poolclass=TimedQueuePool,
        pool_size=config.DB_POOL_SIZE,
        max_overflow=config.DB_MAX_OVERFLOW,
        pool_timeout=config.DB_POOL_TIMEOUT_SECONDS,
        connect_args={"connect_timeout": config.DB_CONNECT_TIMEOUT_SECONDS, "options": options},
    )
    event.listen(db_engine, "checkin", _log_checkin)
    return db_engine


engine = create_db_engine(settings)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def migrate_database() -> None:
    """Equivalent to python -m alembic upgrade head for Docker and Kaggle."""
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    command.upgrade(config, "head")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
