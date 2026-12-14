import uuid
from datetime import datetime
from sqlalchemy import CheckConstraint, Column, String, Text, Numeric, Integer, DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.core.database import Base


class UserModel(Base):
    __tablename__ = "users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username = Column(String(50), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    full_name = Column(String(100), nullable=True)
    role = Column(String(20), nullable=False, default="CUSTOMER")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    orders = relationship("OrderModel", back_populates="user")


class ProductModel(Base):
    __tablename__ = "products"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    original_price = Column(Numeric(12, 2), nullable=False)
    flash_sale_price = Column(Numeric(12, 2), nullable=False)
    stock = Column(Integer, nullable=False, default=0)
    start_time = Column(DateTime, nullable=True)
    end_time = Column(DateTime, nullable=True)
    status = Column(String(20), nullable=False, default="ACTIVE")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    orders = relationship("OrderModel", back_populates="product")


class OrderModel(Base):
    __tablename__ = "orders"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
    product_id = Column(UUID(as_uuid=True), ForeignKey("products.id"), nullable=False, index=True)
    quantity = Column(Integer, nullable=False, default=1)
    unit_price = Column(Numeric(12, 2), nullable=False)
    total_price = Column(Numeric(12, 2), nullable=False)
    status = Column(String(20), nullable=False, default="PENDING")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    user = relationship("UserModel", back_populates="orders")
    product = relationship("ProductModel", back_populates="orders")


class OrderIdempotencyModel(Base):
    __tablename__ = "order_idempotency"
    __table_args__ = (
        CheckConstraint(
            "(order_id IS NULL) = (response_body IS NULL)", name="ck_order_idempotency_result"
        ),
    )

    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True)
    idempotency_key = Column(String(128, collation="C"), primary_key=True)
    request_fingerprint = Column(String(64), nullable=False)
    # Both fields stay NULL while the creating transaction owns the key.
    order_id = Column(UUID(as_uuid=True), ForeignKey("orders.id"))
    response_body = Column(JSONB)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
