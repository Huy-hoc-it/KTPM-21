from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID
from pydantic import AfterValidator, BaseModel, Field, field_validator, model_validator

from app.core.datetime_utils import to_utc


class HTTPError(BaseModel):
    detail: str


def error_response(description: str) -> dict:
    return {"model": HTTPError, "description": description}


AUTH_REQUIRED = error_response("Thiếu hoặc sai thông tin xác thực.")


class HealthResponse(BaseModel):
    status: Literal["healthy"]
    database: Literal["connected", "disconnected"]


class ReadyResponse(BaseModel):
    status: Literal["ready"]


class NotReadyResponse(BaseModel):
    status: Literal["not_ready"]


# Schemas cho xac thuc va nguoi dung
class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class LogoutResponse(BaseModel):
    message: str


class UserResponse(BaseModel):
    id: UUID
    username: str
    full_name: str | None = None
    role: str
    created_at: datetime


# Schemas cho san pham
SaleTime = Annotated[datetime, AfterValidator(to_utc)]
ProductStatus = Annotated[str, Field(json_schema_extra={"enum": ["ACTIVE", "INACTIVE"]})]
SaleState = Annotated[
    str, Field(json_schema_extra={"enum": ["INACTIVE", "UPCOMING", "ENDED", "SOLD_OUT", "AVAILABLE"]})
]
PRICE_DESCRIPTION = "Giá dương, tối đa 9999999999.99 và có tối đa hai chữ số thập phân."


class ProductCreateRequest(BaseModel):
    """Sản phẩm mới ở trạng thái ACTIVE. Giá Flash Sale phải thấp hơn giá gốc.
    Nếu có đủ hai mốc thời gian, giờ kết thúc phải sau giờ bắt đầu.
    """

    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = None
    original_price: Decimal = Field(..., gt=0, max_digits=12, decimal_places=2, description=PRICE_DESCRIPTION)
    flash_sale_price: Decimal = Field(
        ..., gt=0, max_digits=12, decimal_places=2, description=PRICE_DESCRIPTION
    )
    stock: int = Field(..., ge=0)
    start_time: SaleTime | None = None
    end_time: SaleTime | None = None

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        normalized_name = " ".join(value.split())
        if not normalized_name:
            raise ValueError("Ten san pham khong duoc de trong")
        return normalized_name

    @field_validator("description", mode="before")
    @classmethod
    def normalize_description(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        normalized_description = value.strip()
        return normalized_description or None

    @model_validator(mode="after")
    def validate_price_relationship(self):
        if self.flash_sale_price >= self.original_price:
            raise ValueError("Gia flash sale phai thap hon gia goc")
        if self.start_time and self.end_time and self.start_time >= self.end_time:
            raise ValueError("Thoi gian ket thuc phai sau thoi gian bat dau")
        return self


class ProductUpdateRequest(BaseModel):
    """Gửi ít nhất một trường. Giá và thời gian sau khi sửa phải hợp lệ như khi tạo.
    Dùng stock-adjustments để điều chỉnh tồn kho.
    """

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    original_price: Decimal | None = Field(
        None, gt=0, max_digits=12, decimal_places=2, description=PRICE_DESCRIPTION
    )
    flash_sale_price: Decimal | None = Field(
        None, gt=0, max_digits=12, decimal_places=2, description=PRICE_DESCRIPTION
    )
    start_time: SaleTime | None = None
    end_time: SaleTime | None = None
    status: ProductStatus | None = None

    @field_validator("name", mode="before")
    @classmethod
    def normalize_optional_name(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return " ".join(value.split())

    @field_validator("description", mode="before")
    @classmethod
    def normalize_optional_description(cls, value: object) -> object:
        if value is None or not isinstance(value, str):
            return value
        return value.strip() or None

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized_status = value.upper()
        if normalized_status not in {"ACTIVE", "INACTIVE"}:
            raise ValueError("Trang thai san pham khong hop le")
        return normalized_status


class ProductStockAdjustmentRequest(BaseModel):
    """Số dương để nhập kho, số âm để xuất kho. Giá trị 0 không hợp lệ."""

    adjustment: int = Field(..., ge=-1_000_000, le=1_000_000, json_schema_extra={"not": {"const": 0}})

    @field_validator("adjustment")
    @classmethod
    def validate_non_zero_adjustment(cls, value: int) -> int:
        if value == 0:
            raise ValueError("So luong dieu chinh phai khac 0")
        return value


class ProductResponse(BaseModel):
    id: UUID
    name: str
    description: str | None = None
    original_price: Decimal
    flash_sale_price: Decimal
    stock: int
    start_time: datetime | None = None
    end_time: datetime | None = None
    status: ProductStatus
    sale_state: SaleState
    created_at: datetime


# Schemas cho don hang
OrderStatus = Annotated[
    str, Field(json_schema_extra={"enum": ["PENDING", "CONFIRMED", "COMPLETED", "CANCELLED"]})
]


class OrderCreateRequest(BaseModel):
    product_id: UUID
    # Keep the upper bound in the service so quantities over 20 still return HTTP 400.
    quantity: int = Field(
        ..., gt=0, json_schema_extra={"maximum": 20}, description="Mỗi đơn mua từ 1 đến 20 sản phẩm."
    )


class IdempotencyConflictResponse(BaseModel):
    detail: Literal["IDEMPOTENCY_KEY_REUSED"]


class OrderUnavailableResponse(BaseModel):
    detail: Literal["ORDER_CAPACITY_EXCEEDED", "DB_TEMPORARILY_UNAVAILABLE"]


class OrderResponse(BaseModel):
    id: UUID
    user_id: UUID
    product_id: UUID
    quantity: int
    unit_price: Decimal
    total_price: Decimal
    status: OrderStatus
    created_at: datetime


class OrderSummaryResponse(BaseModel):
    total_orders: int
    pending_orders: int
    completed_orders: int
    cancelled_orders: int
    total_spent: Decimal
