from uuid import UUID
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status

from app.api.dependencies import get_order_service, get_current_user
from app.api.order_capacity import order_write_guard
from app.api.schemas import (
    AUTH_REQUIRED,
    IdempotencyConflictResponse,
    OrderCreateRequest,
    OrderResponse,
    OrderStatus,
    OrderSummaryResponse,
    OrderUnavailableResponse,
    error_response,
)
from app.domain.exceptions import (
    ConflictException,
    NotFoundException,
    ValidationException,
    OutOfStockException,
    ForbiddenException,
)
from app.services.order_service import OrderService

# Toan bo router yeu cau xac thuc: get_current_user chay mot lan o cap router
# va gan nguoi dung vao request.state.user.
router = APIRouter(
    prefix="/orders",
    tags=["Orders"],
    dependencies=[Depends(get_current_user)],
    responses={401: AUTH_REQUIRED},
)

ORDER_ACCESS_ERRORS = {
    403: error_response("Người dùng không phải chủ đơn."),
    404: error_response("Đơn hàng không tồn tại."),
}

ORDER_UNAVAILABLE = {
    "model": OrderUnavailableResponse,
    "description": "Hết suất xử lý hoặc PostgreSQL tạm thời không sẵn sàng. Chờ ít nhất một giây trước khi thử lại.",
    "headers": {
        "Retry-After": {
            "description": "Thời gian chờ tối thiểu tính bằng giây.",
            "required": True,
            "schema": {"type": "string", "const": "1"},
            "example": "1",
        }
    },
    "content": {
        "application/json": {
            "examples": {
                "capacity": {
                    "summary": "Đã hết suất, yêu cầu chưa truy cập DB.",
                    "value": {"detail": "ORDER_CAPACITY_EXCEEDED"},
                },
                "database": {
                    "summary": "Lỗi kết nối hoặc hết thời gian chờ DB.",
                    "value": {"detail": "DB_TEMPORARILY_UNAVAILABLE"},
                },
            }
        }
    },
}


# The guard must be entered first so the DB dependency exits before the slot is returned.
write_router = APIRouter(
    prefix="/orders",
    tags=["Orders"],
    dependencies=[Depends(order_write_guard, scope="function"), Depends(get_current_user)],
    responses={401: AUTH_REQUIRED, 503: ORDER_UNAVAILABLE},
)


@write_router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Đặt mua sản phẩm Flash Sale",
    response_description="Đơn vừa tạo hoặc phản hồi gốc của lần đặt thành công đầu tiên.",
    responses={
        400: error_response("Không thể mua sản phẩm hoặc vượt giới hạn 20 món."),
        409: {
            "model": IdempotencyConflictResponse,
            "description": "Người dùng đã dùng khóa này với sản phẩm hoặc số lượng khác.",
            "content": {"application/json": {"example": {"detail": "IDEMPOTENCY_KEY_REUSED"}}},
        },
    },
)
def create_order(
    request: Request,
    payload: OrderCreateRequest,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Khóa tùy chọn cho từng người dùng, phân biệt chữ hoa và chữ thường. "
            "Tạo khóa trước lần gửi đầu và giữ nguyên khóa khi thử lại cùng yêu cầu."
        ),
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
    ),
    order_service: OrderService = Depends(get_order_service),
):
    """Cùng người dùng, khóa, sản phẩm và số lượng sẽ nhận lại phản hồi 201 ban đầu,
    kể cả sau khi hủy đơn. Khóa sai định dạng trả 422. Khi giao dịch bị rollback,
    khóa được giải phóng. Nếu bỏ qua header, mỗi lần gửi là một lần đặt riêng.
    Khi nhận 503, đợi theo Retry-After và gửi lại cùng khóa và nội dung.
    """
    try:
        order = order_service.create_order(
            user_id=request.state.user.id,
            product_id=payload.product_id,
            quantity=payload.quantity,
            idempotency_key=idempotency_key,
        )
        return OrderResponse(
            id=order.id,
            user_id=order.user_id,
            product_id=order.product_id,
            quantity=order.quantity,
            unit_price=order.unit_price,
            total_price=order.total_price,
            status=order.status,
            created_at=order.created_at,
        )
    except ConflictException as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (OutOfStockException, NotFoundException, ValidationException) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get(
    "",
    response_model=list[OrderResponse],
    summary="Danh sach don hang",
    responses={400: error_response("Trạng thái lọc hoặc thông tin phân trang không hợp lệ.")},
)
def list_orders(
    request: Request,
    order_status: OrderStatus | None = Query(
        default=None, alias="status", description="Lọc trạng thái, không phân biệt hoa thường."
    ),
    offset: int = Query(default=0, ge=0, description="Số đơn hàng bỏ qua."),
    limit: int = Query(default=20, ge=1, le=100, description="Số đơn tối đa trả về."),
    order_service: OrderService = Depends(get_order_service),
):
    """Liệt kê đơn của người dùng đang đăng nhập, mới nhất trước."""
    try:
        orders = order_service.list_user_orders(
            request.state.user.id,
            order_status=order_status,
            offset=offset,
            limit=limit,
        )
    except ValidationException as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return [
        OrderResponse(
            id=o.id,
            user_id=o.user_id,
            product_id=o.product_id,
            quantity=o.quantity,
            unit_price=o.unit_price,
            total_price=o.total_price,
            status=o.status,
            created_at=o.created_at,
        )
        for o in orders
    ]


@router.get("/summary", response_model=OrderSummaryResponse, summary="Thong ke don hang")
def get_order_summary(
    request: Request,
    order_service: OrderService = Depends(get_order_service),
):
    """Tổng chi tiêu của người dùng gồm mọi đơn chưa hủy, kể cả đơn PENDING."""
    return OrderSummaryResponse(**order_service.get_user_order_summary(request.state.user.id))


@router.get(
    "/{order_id}", response_model=OrderResponse, summary="Chi tiet don hang", responses=ORDER_ACCESS_ERRORS
)
def get_order(
    request: Request,
    order_id: UUID,
    order_service: OrderService = Depends(get_order_service),
):
    """Chỉ chủ đơn được xem chi tiết đơn hàng."""
    try:
        order = order_service.get_order_detail(order_id, request.state.user.id)
        return OrderResponse(
            id=order.id,
            user_id=order.user_id,
            product_id=order.product_id,
            quantity=order.quantity,
            unit_price=order.unit_price,
            total_price=order.total_price,
            status=order.status,
            created_at=order.created_at,
        )
    except NotFoundException as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ForbiddenException as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))


@write_router.post(
    "/{order_id}/cancel",
    response_model=OrderResponse,
    summary="Hủy đơn hàng",
    response_description="Đơn ở trạng thái CANCELLED, kể cả khi chủ đơn yêu cầu hủy lại.",
    responses={
        400: error_response("Trạng thái đơn không cho phép hủy hoặc không thể hoàn kho."),
        **ORDER_ACCESS_ERRORS,
    },
)
def cancel_order(
    request: Request,
    order_id: UUID,
    order_service: OrderService = Depends(get_order_service),
):
    """Chỉ chủ đơn được hủy. Đơn PENDING chuyển sang CANCELLED và hoàn kho một lần.
    Các lượt hủy lặp hoặc đồng thời đều trả 200. Không cần Idempotency-Key.
    Khi nhận 503, đợi theo Retry-After rồi thử lại trên cùng mã đơn.
    """
    try:
        order = order_service.cancel_order(order_id, request.state.user.id)
        return OrderResponse(
            id=order.id,
            user_id=order.user_id,
            product_id=order.product_id,
            quantity=order.quantity,
            unit_price=order.unit_price,
            total_price=order.total_price,
            status=order.status,
            created_at=order.created_at,
        )
    except NotFoundException as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ForbiddenException as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValidationException as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
