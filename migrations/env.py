"""Alembic environment. Reads DATABASE_URL; run with `alembic upgrade head`."""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.db import normalize_url
from app.models import Base

config = context.config
if config.config_file_name is not None:
    # Keep loggers created before migrations ran (e.g. app.* when the test suite migrates
    # in-process); the default would silently disable them.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=normalize_url(os.environ["DATABASE_URL"]),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(normalize_url(os.environ["DATABASE_URL"]), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            # Serialize concurrent runs (e.g. two migration Jobs) on the same database.
            connection.exec_driver_sql("SELECT pg_advisory_xact_lock(1779)")
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
