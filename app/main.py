from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db, migrate_database
from app.api.schemas import HealthResponse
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


@app.get("/health", tags=["System"], response_model=HealthResponse, summary="Kiem tra trang thai he thong")
def health_check(db: Session = Depends(get_db)):
    """Trạng thái backend luôn là healthy. Trường database cho biết kết quả kiểm tra kết nối."""
    try:
        db.execute(text("SELECT 1"))
        db_status = "connected"
    except Exception:
        db_status = "disconnected"

    return {
        "status": "healthy",
        "database": db_status,
    }
