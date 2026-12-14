from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "Flash Sale Ordering System"
    API_V1_STR: str = "/api/v1"

    DATABASE_URL: str = "postgresql://postgres:postgres@localhost:5432/flash_sale_db"
    ORDER_MAX_IN_FLIGHT: int = Field(
        default=16, gt=0, validation_alias=AliasChoices("ORDER_MAX_IN_FLIGHT", "ORDER_MAX_CONCURRENCY")
    )
    DB_POOL_SIZE: int = Field(default=10, gt=0)
    DB_MAX_OVERFLOW: int = Field(default=20, ge=0)
    DB_POOL_TIMEOUT_SECONDS: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    DB_CONNECT_TIMEOUT_SECONDS: int = Field(default=2, ge=2)
    DB_LOCK_TIMEOUT_MS: int = Field(default=1000, gt=0)
    DB_STATEMENT_TIMEOUT_MS: int = Field(default=3000, gt=0)

    SECRET_KEY: str = "supersecretkeyflashsale2026changethisinproduction"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = Settings()
