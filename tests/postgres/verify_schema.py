"""Fail when the migrated database lacks a table or column the ORM expects."""

import os
import sys

from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import postgresql

import app.models  # noqa: F401
from app.models.base import Base

inspector = inspect(create_engine(os.environ["DATABASE_URL"]))
tables = set(inspector.get_table_names())
problems = []
for table in Base.metadata.sorted_tables:
    if table.name not in tables:
        problems.append(f"missing table {table.name}")
        continue
    columns = {column["name"] for column in inspector.get_columns(table.name)}
    problems += [
        f"missing column {table.name}.{column.name}"
        for column in table.columns
        if column.name not in columns
    ]

dialect = postgresql.dialect()
mismatched = [
    f"{table.name}.{key.parent.name} cannot reference {key.column.table.name}.{key.column.name}"
    for table in Base.metadata.sorted_tables
    for key in table.foreign_keys
    if key.parent.type.compile(dialect).split("(")[0]
    != key.column.type.compile(dialect).split("(")[0]
]
missing_tables = sum(problem.startswith("missing table") for problem in problems)
missing_columns = len(problems) - missing_tables
if mismatched:
    print(f"::error title=Model foreign keys::{len(mismatched)} type mismatch(es): "
          + "; ".join(mismatched[:8]))
problems += mismatched

print(f"ORM tables: {len(Base.metadata.tables)}; database tables: {len(tables)}")
print(f"missing tables: {missing_tables}; missing columns: {missing_columns}")
for problem in problems[:200]:
    print(problem)
if problems:
    print(f"::error title=Schema drift::{missing_tables} missing table(s), {missing_columns} "
          "missing column(s): " + "; ".join(problems[:15]))
    sys.exit(1)
print("::notice title=Schema::every ORM table and column exists after migration")
