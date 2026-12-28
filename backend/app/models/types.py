"""Column types that bridge the ORM and the migrated schema."""

import uuid

from sqlalchemy import String, Uuid
from sqlalchemy.types import TypeDecorator


class StringUUID(TypeDecorator):
    """A UUID in Python, stored on PostgreSQL as the VARCHAR(36) the migrations created.

    Identity, search, assistant and command tables have text ids (migration 029 and
    later). Converting them to native UUID belongs to the approved tenant
    normalization stage; until then the models must describe the columns as they are.
    Other databases keep the ``Uuid`` behaviour they had.
    """

    impl = Uuid
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(String(36) if dialect.name == "postgresql" else Uuid())

    def process_bind_param(self, value, dialect):
        if value is None or dialect.name != "postgresql":
            return value
        return str(value)

    def process_result_value(self, value, dialect):
        if value is None or dialect.name != "postgresql":
            return value
        try:
            return uuid.UUID(value)
        except ValueError:  # a text id that was never a UUID is returned unchanged
            return value
