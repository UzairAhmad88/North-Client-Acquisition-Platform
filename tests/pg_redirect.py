"""Run tests that build their own SQLite engines against PostgreSQL instead.

Opt-in: imported by ``conftest.py`` only when ``UZAII_PG_REDIRECT_URL`` names a
disposable loopback database. Without it, most of the suite would stay on SQLite
even when ``DATABASE_URL`` points at PostgreSQL.

Every ``:memory:`` engine gets its own schema; engines opened on the same SQLite
file share one. PostgreSQL behaviour is otherwise untouched: foreign keys, column
lengths, types and row locks all apply.
"""

from __future__ import annotations

import itertools
import os

import sqlalchemy
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.schema import ForeignKeyConstraint

_URL = os.environ["UZAII_PG_REDIRECT_URL"]
_real_create_engine = sqlalchemy.create_engine
_admin = _real_create_engine(_URL, isolation_level="AUTOCOMMIT", pool_size=1)
_schemas: dict[str, str] = {}
_numbers = itertools.count()


def _schema_for(url: str) -> str:
    shared = None if url in ("sqlite://", "sqlite:///:memory:") else url
    if shared in _schemas:
        return _schemas[shared]
    schema = f"t_{os.getpid()}_{next(_numbers)}"
    with _admin.connect() as connection:
        connection.execute(sqlalchemy.text(f'CREATE SCHEMA "{schema}"'))
    if shared:
        _schemas[shared] = schema
    return schema


def create_engine(url, *args, **kwargs):
    if not str(url).startswith("sqlite"):
        return _real_create_engine(url, *args, **kwargs)
    kwargs.pop("connect_args", None)
    kwargs.pop("poolclass", None)
    # One idle connection per engine: the suite creates many engines.
    kwargs.update(pool_size=1, max_overflow=30, pool_timeout=20)
    options = f"-csearch_path={_schema_for(str(url))} -clock_timeout=20s"
    return _real_create_engine(_URL, *args, connect_args={"options": options}, **kwargs)


sqlalchemy.create_engine = create_engine


def _family(column) -> str:
    return column.type.compile(postgresql.dialect()).split("(")[0]


@compiles(ForeignKeyConstraint, "postgresql")
def _skip_impossible_foreign_keys(constraint, compiler, **kwargs):
    """Leave out foreign keys that PostgreSQL cannot create (column types differ).

    These are model defects: ``verify_schema.py`` reports every one and fails the
    job. Without this, ``create_all`` stops at the first and no test can run.
    """
    if any(_family(e.parent) != _family(e.column) for e in constraint.elements):
        return None
    return compiler.visit_foreign_key_constraint(constraint, **kwargs)
