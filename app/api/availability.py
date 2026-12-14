import logging

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, OperationalError, PendingRollbackError, SQLAlchemyError, TimeoutError

logger = logging.getLogger("uvicorn.error.availability")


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
        getattr(route, "path", "-"),
        type(error).__name__,
        sqlstate or "-",
    )
    return JSONResponse(
        status_code=503, content={"detail": "DB_TEMPORARILY_UNAVAILABLE"}, headers={"Retry-After": "1"}
    )
