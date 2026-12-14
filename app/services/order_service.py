import uuid
from decimal import Decimal
from hashlib import sha256
from typing import NoReturn
from uuid import UUID

from app.core.datetime_utils import utc_now
from app.domain.models import Order
from app.domain.repositories import OrderRepository, ProductRepository
from app.domain.unit_of_work import UnitOfWorkFactory
from app.domain.exceptions import (
    NotFoundException,
    ValidationException,
    OutOfStockException,
    ForbiddenException,
)


def order_request_fingerprint(product_id: UUID, quantity: int) -> str:
    return sha256(f"{product_id}:{quantity}".encode()).hexdigest()


class OrderService:
    MAX_QUANTITY_PER_ORDER = 20
    MONEY_QUANTUM = Decimal("0.01")

    def __init__(self, order_repo: OrderRepository, unit_of_work: UnitOfWorkFactory):
        self.order_repo = order_repo
        self.unit_of_work = unit_of_work

    def create_order(
        self,
        user_id: UUID,
        product_id: UUID,
        quantity: int,
        *,
        idempotency_key: str | None = None,
    ) -> Order:
        if not isinstance(quantity, int) or isinstance(quantity, bool):
            raise ValidationException("So luong dat mua phai la so nguyen")
        if quantity <= 0:
            raise ValidationException("So luong dat mua phai lon hon 0")
        if quantity > self.MAX_QUANTITY_PER_ORDER:
            raise ValidationException(
                f"Moi don hang chi duoc mua toi da {self.MAX_QUANTITY_PER_ORDER} san pham"
            )

        with self.unit_of_work() as work:
            if idempotency_key is not None:
                fingerprint = order_request_fingerprint(product_id, quantity)
                original = work.idempotency_repo.claim(user_id, idempotency_key, fingerprint)
                if original is not None:
                    return original

            product = work.product_repo.reserve_stock(product_id, quantity)
            if not product:
                self._raise_reservation_error(work.product_repo, product_id)

            unit_price = product.flash_sale_price
            total_price = (unit_price * Decimal(quantity)).quantize(self.MONEY_QUANTUM)
            order = Order(
                id=uuid.uuid4(),
                user_id=user_id,
                product_id=product_id,
                quantity=quantity,
                unit_price=unit_price,
                total_price=total_price,
                status="PENDING",
                created_at=utc_now(),
            )
            created = work.order_repo.create(order)
            if idempotency_key is not None:
                work.idempotency_repo.save_response(idempotency_key, created)
            return created

    @staticmethod
    def _raise_reservation_error(product_repo: ProductRepository, product_id: UUID) -> NoReturn:
        product = product_repo.get_by_id(product_id)
        if not product or product.status != "ACTIVE":
            raise NotFoundException("San pham khong ton tai hoac da ngung ban")

        sale_state = product.sale_state()
        if sale_state == "UPCOMING":
            raise ValidationException("Chuong trinh flash sale chua bat dau")
        if sale_state == "ENDED":
            raise ValidationException("Chuong trinh flash sale da ket thuc")
        if sale_state == "SOLD_OUT":
            raise OutOfStockException("San pham da het hang")

        raise OutOfStockException("San pham khong du so luong ton kho")

    def list_user_orders(
        self,
        user_id: UUID,
        order_status: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> list[Order]:
        allowed_statuses = {"PENDING", "CONFIRMED", "COMPLETED", "CANCELLED"}
        normalized_status = order_status.upper() if order_status else None
        if normalized_status and normalized_status not in allowed_statuses:
            raise ValidationException("Trang thai don hang khong hop le")
        if offset < 0:
            raise ValidationException("Vi tri bat dau khong the am")
        if limit < 1 or limit > 100:
            raise ValidationException("So don hang moi trang phai tu 1 den 100")
        return self.order_repo.list_by_user_id(
            user_id,
            status=normalized_status,
            offset=offset,
            limit=limit,
        )

    def get_user_order_summary(self, user_id: UUID) -> dict[str, int | Decimal]:
        orders = self.order_repo.list_by_user_id(user_id)
        active_orders = [order for order in orders if order.status != "CANCELLED"]
        return {
            "total_orders": len(orders),
            "pending_orders": sum(order.status == "PENDING" for order in orders),
            "completed_orders": sum(order.status == "COMPLETED" for order in orders),
            "cancelled_orders": sum(order.status == "CANCELLED" for order in orders),
            "total_spent": sum(
                (order.total_price for order in active_orders),
                start=Decimal("0.00"),
            ),
        }

    def get_order_detail(self, order_id: UUID, user_id: UUID) -> Order:
        order = self.order_repo.get_by_id(order_id)
        if not order:
            raise NotFoundException("Don hang khong ton tai")
        if order.user_id != user_id:
            raise ForbiddenException("Khong co quyen truy cap don hang nay")
        return order

    def cancel_order(self, order_id: UUID, user_id: UUID) -> Order:
        with self.unit_of_work() as work:
            cancelled = work.order_repo.cancel_pending(order_id, user_id)
            if not cancelled:
                order = work.order_repo.get_by_id(order_id)
                if not order:
                    raise NotFoundException("Don hang khong ton tai")
                if order.user_id != user_id:
                    raise ForbiddenException("Khong co quyen huy don hang nay")
                if order.status == "CANCELLED":
                    return order
                raise ValidationException("Chi co the huy don hang dang cho xu ly")

            product = work.product_repo.release_stock(cancelled.product_id, cancelled.quantity)
            if not product:
                raise ValidationException("Khong the hoan lai ton kho cho don hang")
            return cancelled
