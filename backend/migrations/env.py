from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, inspect, pool
from sqlalchemy.schema import CreateSchema

from backend.db import Base, get_database_connect_args, get_database_schema, get_database_url
from backend import dictionary_models, role_models, review_memory  # Register domain metadata for schema comparison.


config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

config.set_main_option("sqlalchemy.url", get_database_url().replace("%", "%%"))
target_metadata = Base.metadata
database_schema = get_database_schema()


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        version_table_schema=database_schema,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    database_url = get_database_url()
    connectable = create_engine(
        database_url,
        poolclass=pool.NullPool,
        connect_args=get_database_connect_args(database_url),
    )
    with connectable.connect() as connection:
        if database_schema:
            if not inspect(connection).has_schema(database_schema):
                connection.execute(CreateSchema(database_schema, if_not_exists=True))
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            version_table_schema=database_schema,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
