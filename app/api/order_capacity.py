import logging
from collections.abc import AsyncIterator
from itertools import count
from threading import BoundedSemaphore

from fastapi import HTTPException, Request
from sqlalchemy.exc import DBAPIError, OperationalError, TimeoutError as PoolTimeout

from app.core.config import settings

logger = logging.getLogger("uvicorn.error.orders")
_slots = BoundedSemaphore(settings.ORDER_MAX_CONCURRENCY)
_rejections = count(1)


def _temporary_db_error(error: DBAPIError) -> bool:
    if error.connection_invalidated:
        return True
    # psycopg 3 exposes sqlstate, psycopg2 exposes pgcode. Connection failures
    # before PostgreSQL can respond often have neither.
    code = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
    if not code:
        return isinstance(error, OperationalError)
    return code.startswith("08") or code in {
        "40001",  # serialization failure
        "40P01",  # deadlock
        "53300",  # too many connections
        "55P03",  # lock not available
        "57014",  # query canceled (including statement timeout)
        "57P01",  # administrative shutdown
        "57P02",  # crash shutdown
        "57P03",  # cannot connect now
    }


def _unavailable(code: str) -> HTTPException:
    return HTTPException(status_code=503, detail=code, headers={"Retry-After": "1"})


async def order_write_guard(request: Request) -> AsyncIterator[None]:
    """Run first on the orders router so database dependencies unwind before release."""
    if request.method != "POST":
        yield
        return

    if not _slots.acquire(blocking=False):
        logger.info("order_capacity_exceeded count=%d", next(_rejections))
        raise _unavailable("ORDER_CAPACITY_EXCEEDED")
    try:
        yield
    except (PoolTimeout, DBAPIError) as exc:
        if isinstance(exc, DBAPIError) and not _temporary_db_error(exc):
            raise
        raise _unavailable("DB_TEMPORARILY_UNAVAILABLE") from exc
    finally:
        _slots.release()
