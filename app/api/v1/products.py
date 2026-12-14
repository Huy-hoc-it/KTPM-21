from decimal import Decimal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.dependencies import get_product_service, require_admin
from app.api.schemas import (
    AUTH_REQUIRED,
    ProductCreateRequest,
    ProductResponse,
    ProductStockAdjustmentRequest,
    ProductUpdateRequest,
    SaleState,
    error_response,
)
from app.domain.exceptions import ConflictException, NotFoundException, ValidationException
from app.services.product_service import ProductService

# Route cong khai: xem san pham
router = APIRouter(prefix="/products", tags=["Flash Sale"])

# Route quan tri: require_admin (gom ca xac thuc) gan o cap router
admin_router = APIRouter(
    prefix="/products",
    tags=["Flash Sale"],
    dependencies=[Depends(require_admin)],
    responses={401: AUTH_REQUIRED, 403: error_response("Cần quyền ADMIN.")},
)

PRODUCT_NOT_FOUND = error_response("Sản phẩm không tồn tại.")
INVALID_PRODUCT = error_response("Thông tin sản phẩm không hợp lệ.")


@router.get(
    "",
    response_model=list[ProductResponse],
    summary="Danh sach san pham Flash Sale",
    responses={400: error_response("Khoảng giá hoặc trạng thái mở bán không hợp lệ.")},
)
def list_products(
    keyword: str | None = Query(
        default=None, max_length=100, description="Tìm trong tên và mô tả, không phân biệt hoa thường."
    ),
    min_price: Decimal | None = Query(
        default=None, ge=0, description="Giá Flash Sale tối thiểu, gồm cả cận dưới."
    ),
    max_price: Decimal | None = Query(
        default=None, ge=0, description="Giá Flash Sale tối đa, gồm cả cận trên."
    ),
    in_stock_only: bool = Query(default=False, description="Chỉ lấy sản phẩm còn hàng."),
    sale_state: SaleState | None = Query(
        default=None, description="Lọc trạng thái mở bán. INACTIVE trả danh sách rỗng."
    ),
    product_service: ProductService = Depends(get_product_service),
):
    """Lọc các sản phẩm ACTIVE. Giá tối thiểu không được vượt giá tối đa."""
    try:
        products = product_service.list_flash_sale_products(
            keyword=keyword,
            min_price=min_price,
            max_price=max_price,
            in_stock_only=in_stock_only,
            sale_state=sale_state,
        )
    except ValidationException as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return [
        ProductResponse(
            id=p.id,
            name=p.name,
            description=p.description,
            original_price=p.original_price,
            flash_sale_price=p.flash_sale_price,
            stock=p.stock,
            start_time=p.start_time,
            end_time=p.end_time,
            status=p.status,
            sale_state=p.sale_state(),
            created_at=p.created_at,
        )
        for p in products
    ]


@router.get(
    "/{product_id}",
    response_model=ProductResponse,
    summary="Chi tiet san pham Flash Sale",
    responses={404: PRODUCT_NOT_FOUND},
)
def get_product(product_id: UUID, product_service: ProductService = Depends(get_product_service)):
    """Xem thong tin chi tiet va so luong ton kho cua mot san pham."""
    try:
        p = product_service.get_product_detail(product_id)
        return ProductResponse(
            id=p.id,
            name=p.name,
            description=p.description,
            original_price=p.original_price,
            flash_sale_price=p.flash_sale_price,
            stock=p.stock,
            start_time=p.start_time,
            end_time=p.end_time,
            status=p.status,
            sale_state=p.sale_state(),
            created_at=p.created_at,
        )
    except NotFoundException as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@admin_router.post(
    "",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Them san pham Flash Sale",
    responses={400: INVALID_PRODUCT},
)
def create_product(
    payload: ProductCreateRequest,
    product_service: ProductService = Depends(get_product_service),
):
    """Admin them moi mot san pham vao danh sach flash sale."""
    try:
        p = product_service.create_flash_sale_product(
            name=payload.name,
            description=payload.description,
            original_price=payload.original_price,
            flash_sale_price=payload.flash_sale_price,
            stock=payload.stock,
            start_time=payload.start_time,
            end_time=payload.end_time,
        )
        return ProductResponse(
            id=p.id,
            name=p.name,
            description=p.description,
            original_price=p.original_price,
            flash_sale_price=p.flash_sale_price,
            stock=p.stock,
            start_time=p.start_time,
            end_time=p.end_time,
            status=p.status,
            sale_state=p.sale_state(),
            created_at=p.created_at,
        )
    except ValidationException as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@admin_router.delete(
    "/{product_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Xoa san pham Flash Sale",
    responses={404: PRODUCT_NOT_FOUND, 409: error_response("Sản phẩm đã có đơn hàng tham chiếu.")},
)
def delete_product(
    product_id: UUID,
    product_service: ProductService = Depends(get_product_service),
):
    """Admin xoa mot san pham khoi danh sach flash sale."""
    try:
        product_service.delete_flash_sale_product(product_id)
        return
    except NotFoundException as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ConflictException as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@admin_router.patch(
    "/{product_id}",
    response_model=ProductResponse,
    summary="Cap nhat san pham Flash Sale",
    responses={400: INVALID_PRODUCT, 404: PRODUCT_NOT_FOUND},
)
def update_product(
    product_id: UUID,
    payload: ProductUpdateRequest,
    product_service: ProductService = Depends(get_product_service),
):
    """Admin cap nhat mot phan thong tin san pham flash sale."""
    try:
        product = product_service.update_flash_sale_product(
            product_id,
            payload.model_dump(exclude_unset=True),
        )
        return ProductResponse(
            id=product.id,
            name=product.name,
            description=product.description,
            original_price=product.original_price,
            flash_sale_price=product.flash_sale_price,
            stock=product.stock,
            start_time=product.start_time,
            end_time=product.end_time,
            status=product.status,
            sale_state=product.sale_state(),
            created_at=product.created_at,
        )
    except NotFoundException as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValidationException as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@admin_router.post(
    "/{product_id}/stock-adjustments",
    response_model=ProductResponse,
    summary="Dieu chinh ton kho san pham",
    responses={
        400: error_response("Điều chỉnh không hợp lệ hoặc tồn kho sau điều chỉnh ngoài khoảng 0–1.000.000."),
        404: PRODUCT_NOT_FOUND,
    },
)
def adjust_product_stock(
    product_id: UUID,
    payload: ProductStockAdjustmentRequest,
    product_service: ProductService = Depends(get_product_service),
):
    """Admin nhap them hoac xuat bot ton kho bang mot gia tri chenh lech."""
    try:
        product = product_service.adjust_product_stock(product_id, payload.adjustment)
        return ProductResponse(
            id=product.id,
            name=product.name,
            description=product.description,
            original_price=product.original_price,
            flash_sale_price=product.flash_sale_price,
            stock=product.stock,
            start_time=product.start_time,
            end_time=product.end_time,
            status=product.status,
            sale_state=product.sale_state(),
            created_at=product.created_at,
        )
    except NotFoundException as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValidationException as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
