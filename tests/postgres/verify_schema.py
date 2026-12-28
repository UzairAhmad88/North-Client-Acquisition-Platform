"""Fail when the migrated database lacks a table or column the ORM expects."""

import os
import sys

from sqlalchemy import create_engine, inspect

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

print(f"ORM tables: {len(Base.metadata.tables)}; database tables: {len(tables)}")
for problem in problems[:200]:
    print(problem)
if problems:
    print(f"::error title=Schema drift::{len(problems)} problem(s): " + "; ".join(problems[:15]))
    sys.exit(1)
print("::notice title=Schema::every ORM table and column exists after migration")
