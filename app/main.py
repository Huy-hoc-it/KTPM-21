from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.availability import handle_database_error
from app.core.config import settings
from app.core.database import engine, Base
from app.api.v1.router import api_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Khoi tao bang trong co so du lieu neu chua ton tai
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Backend API cho he thong dat hang Flash Sale",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    lifespan=lifespan,
)

# Gan router v1
app.include_router(api_router, prefix=settings.API_V1_STR)
app.add_exception_handler(SQLAlchemyError, handle_database_error)


logger = logging.getLogger("uvicorn.error.availability")


def database_is_reachable() -> bool:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.warning("event=db_probe_failed error=%s", type(exc).__name__)
        return False
    return True


@app.get("/health", tags=["System"], summary="Kiem tra trang thai he thong")
def health_check():
    """Kiem tra tinh trang ket noi cua backend va co so du lieu."""

    return {
        "status": "healthy",
        "database": "connected" if database_is_reachable() else "disconnected",
    }


class ReadinessResponse(BaseModel):
    status: str


@app.get(
    "/ready",
    tags=["System"],
    summary="Kiem tra kha nang phuc vu",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "Co so du lieu chua san sang"}},
)
def readiness_check(response: Response):
    if database_is_reachable():
        return ReadinessResponse(status="ready")
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="not_ready")
