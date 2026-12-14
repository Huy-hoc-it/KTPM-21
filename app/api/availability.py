import logging
from threading import BoundedSemaphore

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy.exc import DBAPIError, OperationalError, PendingRollbackError, SQLAlchemyError, TimeoutError
from starlette.types import Receive, Scope, Send

from app.core.config import settings


logger = logging.getLogger("uvicorn.error.availability")
order_slots = BoundedSemaphore(settings.ORDER_MAX_IN_FLIGHT)


class UnavailableResponse(BaseModel):
    detail: str


ORDER_WRITE_RESPONSES = {
    503: {
        "model": UnavailableResponse,
        "description": "ORDER_CAPACITY_EXCEEDED hoac DB_TEMPORARILY_UNAVAILABLE",
        "headers": {"Retry-After": {"schema": {"type": "integer"}, "description": "So giay truoc khi thu lai"}},
    },
}


def retryable_response(detail: str) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": detail}, headers={"Retry-After": "1"})


async def handle_database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    error = exc
    if isinstance(exc, PendingRollbackError) and isinstance(exc.__context__, DBAPIError):
        error = exc.__context__

    sqlstate = ""
    if isinstance(error, DBAPIError):
        sqlstate = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None) or ""
        transient = (
            error.connection_invalidated
            or sqlstate.startswith("08")
            or sqlstate in {"40001", "40P01", "53300", "55P03", "57014", "57P01", "57P02", "57P03"}
            or (isinstance(error, OperationalError) and not sqlstate)
        )
    else:
        transient = isinstance(error, TimeoutError)
    if not transient:
        raise exc

    route = request.scope.get("route")
    logger.warning(
        "event=db_request_unavailable route=%s error=%s sqlstate=%s",
        getattr(route, "path", "-"), type(error).__name__, sqlstate or "-",
    )
    return retryable_response("DB_TEMPORARILY_UNAVAILABLE")


class OrderWriteRoute(APIRoute):
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] != "POST":
            await super().handle(scope, receive, send)
            return
        if not order_slots.acquire(blocking=False):
            logger.warning("event=order_capacity_exceeded route=%s", self.path)
            await retryable_response("ORDER_CAPACITY_EXCEEDED")(scope, receive, send)
            return
        try:
            await super().handle(scope, receive, send)
        finally:
            order_slots.release()
