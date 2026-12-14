import logging
from collections.abc import AsyncIterator
from itertools import count
from threading import BoundedSemaphore

from fastapi import HTTPException, Request

from app.core.config import settings

logger = logging.getLogger("uvicorn.error.availability")
_slots = BoundedSemaphore(settings.ORDER_MAX_IN_FLIGHT)
_rejections = count(1)


async def order_write_guard(request: Request) -> AsyncIterator[None]:
    """Acquire before authentication and release after the database session closes."""
    if not _slots.acquire(blocking=False):
        route = request.scope.get("route")
        logger.warning(
            "event=order_capacity_exceeded route=%s count=%d", getattr(route, "path", "-"), next(_rejections)
        )
        raise HTTPException(status_code=503, detail="ORDER_CAPACITY_EXCEEDED", headers={"Retry-After": "1"})
    try:
        yield
    finally:
        _slots.release()
