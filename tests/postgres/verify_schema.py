"""Compare the migrated database with the ORM, gating on what V1 routes can reach.

Fails when a V1-reachable table is missing, lacks a column, declares a UUID where
the database has text, or has a foreign key whose column types differ. Everything
else is counted and reported as a warning, not fixed here.
"""

import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import postgresql

import app.models  # noqa: F401
from app.models.base import Base

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v1_scope import v1_tables  # noqa: E402

dialect = postgresql.dialect()


def family(column_type) -> str:
    return column_type.compile(dialect).split("(")[0]


inspector = inspect(create_engine(os.environ["DATABASE_URL"]))
tables = set(inspector.get_table_names())
scope = v1_tables()
found = {True: [], False: []}  # keyed by "V1 can reach it"
for table in Base.metadata.sorted_tables:
    bucket = found[table.name in scope]
    if table.name not in tables:
        bucket.append(("missing table", table.name))
        continue
    columns = {column["name"]: column["type"] for column in inspector.get_columns(table.name)}
    for column in table.columns:
        name = f"{table.name}.{column.name}"
        if column.name not in columns:
            bucket.append(("missing column", name))
        elif family(column.type) == "UUID" and family(columns[column.name]) != "UUID":
            bucket.append(("UUID declared for a text column", name))
    for key in table.foreign_keys:
        if family(key.parent.type) != family(key.column.type):
            bucket.append(("impossible foreign key", f"{table.name}.{key.parent.name}"))

print(f"ORM tables: {len(Base.metadata.tables)}; database tables: {len(tables)}")
print(f"tables reachable from V1 routes: {len(scope)}")
for is_v1, label in ((True, "V1"), (False, "outside V1")):
    kinds: dict = {}
    for kind, name in found[is_v1]:
        kinds.setdefault(kind, []).append(name)
    summary = ", ".join(f"{len(v)} x {k}" for k, v in sorted(kinds.items())) or "no differences"
    print(f"{label}: {summary}")
    for kind, names in sorted(kinds.items()):
        for name in names if is_v1 else names[:20]:
            print(f"  {label} {kind}: {name}")
    if is_v1 and found[True]:
        first = "; ".join(f"{k} {n}" for k, n in found[True][:12])
        print(f"::error title=V1 schema::{summary}: {first}")
    elif is_v1:
        print(f"::notice title=V1 schema::{len(scope)} V1-reachable tables match the database")
    else:
        print(f"::warning title=Schema outside V1::{summary}")
sys.exit(1 if found[True] else 0)
