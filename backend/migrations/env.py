from logging.config import fileConfig

from alembic import context
import sqlalchemy as sa
from sqlalchemy import Connection, engine_from_config, inspect, pool, text

import app.models.system_log  # noqa: F401
import app.models.user  # noqa: F401
from app.core.config import settings
from app.core.database import normalize_database_url
from app.models.base import Base

ALEMBIC_VERSION_NUM_LENGTH = 128
ALEMBIC_VERSION_TABLE = "alembic_version"

config = context.config

if config.config_file_name:
    fileConfig(config.config_file_name)

normalized_url = normalize_database_url(settings.database_url)
# Escape '%' for ConfigParser interpolation safety (e.g., percent-encoded passwords)
config.set_main_option("sqlalchemy.url", normalized_url.replace("%", "%%"))

target_metadata = Base.metadata


def ensure_alembic_version_table(
    connection: Connection,
    version_table: str = ALEMBIC_VERSION_TABLE,
    min_length: int = ALEMBIC_VERSION_NUM_LENGTH,
) -> bool:
    """Ensure alembic_version exists with version_num wide enough for long revision IDs.

    Returns True if a table was created or widened, False if already sufficient.
    - Fresh DB: creates ``version_table`` with ``VARCHAR(min_length)``.
    - Existing PostgreSQL DB with narrower column (e.g., default ``VARCHAR(32)``):
      widens ``version_num`` in place via metadata-only ``ALTER COLUMN ... TYPE``.
    - SQLite: creates table with declared ``VARCHAR(min_length)``; skips ALTER since
      SQLite does not enforce VARCHAR length limits.
    """
    inspector = inspect(connection)
    dialect_name = connection.dialect.name
    preparer = connection.dialect.identifier_preparer
    quoted_table = preparer.quote(version_table)

    if not inspector.has_table(version_table):
        metadata = sa.MetaData()
        sa.Table(
            version_table,
            metadata,
            sa.Column(
                "version_num",
                sa.String(length=min_length),
                nullable=False,
            ),
            sa.PrimaryKeyConstraint("version_num", name=f"{version_table}_pkc"),
        )
        metadata.create_all(connection, checkfirst=True)
        return True

    columns = {col["name"]: col for col in inspector.get_columns(version_table)}
    ver_col = columns.get("version_num")
    if ver_col is None:
        return False

    current_length = getattr(ver_col.get("type"), "length", None)
    if current_length is not None and current_length < min_length:
        if dialect_name == "postgresql":
            connection.execute(
                text(
                    f"ALTER TABLE {quoted_table} "
                    f"ALTER COLUMN version_num TYPE VARCHAR({int(min_length)})"
                )
            )
            return True
        if dialect_name in ("mysql", "mariadb"):
            connection.execute(
                text(
                    f"ALTER TABLE {quoted_table} "
                    f"MODIFY COLUMN version_num VARCHAR({int(min_length)}) NOT NULL"
                )
            )
            return True

    return False


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table=ALEMBIC_VERSION_TABLE,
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
        ensure_alembic_version_table(connection, version_table=ALEMBIC_VERSION_TABLE)
        if connection.in_transaction():
            connection.commit()

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table=ALEMBIC_VERSION_TABLE,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
