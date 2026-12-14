import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import migrate_database
from app.api.availability import handle_database_error
from app.api.dependencies import DatabaseSession
from app.api.schemas import HealthResponse, NotReadyResponse, ReadyResponse
from app.api.v1.router import api_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    migrate_database()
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


def database_available(db: Session) -> bool:
    try:
        with db.begin():
            return db.scalar(text("SELECT 1")) == 1
    except SQLAlchemyError as exc:
        logger.warning("event=db_probe_failed error=%s", type(exc).__name__)
        return False


@app.get(
    "/ready",
    tags=["System"],
    summary="Kiểm tra khả năng truy cập PostgreSQL",
    response_model=ReadyResponse,
    response_description="Truy vấn kiểm tra thành công.",
    responses={503: {"model": NotReadyResponse, "description": "Không thể truy vấn PostgreSQL."}},
)
def readiness(db: DatabaseSession):
    """Kiểm tra kết nối bằng SELECT 1. Endpoint công khai, không dùng suất đặt hàng."""
    if not database_available(db):
        return JSONResponse(status_code=503, content={"status": "not_ready"})
    return {"status": "ready"}


@app.get("/health", tags=["System"], response_model=HealthResponse, summary="Kiem tra trang thai he thong")
def health_check(db: DatabaseSession):
    """Trạng thái backend luôn là healthy. Trường database cho biết kết quả kiểm tra kết nối."""
    return {
        "status": "healthy",
        "database": "connected" if database_available(db) else "disconnected",
    }
