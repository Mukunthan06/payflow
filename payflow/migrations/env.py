from alembic import context
from sqlalchemy import create_engine, pool

from app.db import url
from app.models import Base

sync_url = url.set(drivername="postgresql+psycopg")


def migrate(**options):
    context.configure(target_metadata=Base.metadata, **options)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    migrate(url=sync_url, literal_binds=True)
else:
    with create_engine(sync_url, poolclass=pool.NullPool).connect() as connection:
        migrate(connection=connection)
