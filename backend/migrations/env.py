from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import Settings
from app.auth.repository import (
    ClaimAccessRow,
    IdentityUserRow,
    RevokedAccessTokenRow,
)
from app.persistence import PersistenceBase


_identity_models = (
    IdentityUserRow,
    ClaimAccessRow,
    RevokedAccessTokenRow,
)
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

configured_url = config.get_main_option("sqlalchemy.url")
if configured_url and configured_url != "postgresql+psycopg://":
    database_url = configured_url
else:
    database_url = Settings(environment="development").database_url
    if database_url is None:
        raise RuntimeError(
            "CLAIMGRAPH_DATABASE_URL must be configured for migrations"
        )
    config.set_main_option(
        "sqlalchemy.url",
        database_url.get_secret_value().replace("%", "%%"),
    )
target_metadata = PersistenceBase.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
