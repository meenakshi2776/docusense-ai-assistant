from alembic import context

from app import models  # noqa: F401  (registers the tables)
from app.config import get_settings
from app.db import Base, make_engine


def render_item(type_, obj, autogen_context):
    if type_ == "type" and type(obj).__name__ == "UTCDateTime":
        return "sa.DateTime(timezone=True)"
    if type_ == "type" and type(obj).__name__ in ("EncryptedText", "EncryptedJSON"):
        return "sa.Text()"
    if type_ == "type" and type(obj).__name__ == "EncryptedBytes":
        return "sa.LargeBinary()"
    return False


engine = make_engine(get_settings().database_url)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, render_item=render_item,
                      render_as_batch=connection.dialect.name == "sqlite")
    with context.begin_transaction():
        context.run_migrations()
