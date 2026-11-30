import logging
from threading import BoundedSemaphore

from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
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
