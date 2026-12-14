"""Run migrations against the same DATABASE_URL as the application."""

from alembic import context

from app.core.database import engine
from app.infrastructure.models import Base


with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
