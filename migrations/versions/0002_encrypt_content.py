"""Encrypt user content and add password reset links.

Existing rows are encrypted in place, inside the migration's transaction.
"""
import sqlalchemy as sa
from alembic import op

from app.crypto import seal, seal_text
from app.security import keyed_digest

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TEXT = [
    ("sources", "title"),
    ("sources", "sender"),
    ("sources", "text"),
    ("sources", "summary"),
    ("sources", "keywords"),
    ("sources", "priority_reasons"),
    ("sources", "notes"),
    ("documents", "filename"),
    ("conversations", "participants"),
    ("messages", "sender"),
    ("messages", "recipients"),
    ("messages", "subject"),
    ("messages", "body"),
    ("extracted_info", "label"),
    ("extracted_info", "value"),
    ("extracted_info", "note"),
    ("extracted_info", "excerpt"),
    ("extracted_info", "sender"),
    ("action_items", "title"),
    ("action_items", "description"),
    ("action_items", "note"),
    ("action_items", "priority_reasons"),
    ("action_items", "excerpt"),
    ("notifications", "title"),
    ("notifications", "body"),
    ("chunks", "text"),
    ("digests", "content"),
]
BYTES = [
    ("documents", "content"),
    ("chunks", "embedding"),
]
# These were VARCHAR or JSON and must be able to hold longer ciphertext. SQLite does not enforce either.
WIDEN = [
    ("sources", "title"),
    ("sources", "sender"),
    ("sources", "keywords"),
    ("sources", "priority_reasons"),
    ("sources", "notes"),
    ("documents", "filename"),
    ("conversations", "participants"),
    ("messages", "sender"),
    ("messages", "subject"),
    ("extracted_info", "label"),
    ("extracted_info", "note"),
    ("extracted_info", "sender"),
    ("action_items", "title"),
    ("action_items", "note"),
    ("action_items", "priority_reasons"),
    ("notifications", "title"),
    ("digests", "content"),
]


def upgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        "password_resets",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(32), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_password_resets_user_id", "password_resets", ["user_id"])
    if bind.dialect.name == "postgresql":
        for table, column in WIDEN:
            op.execute(f'ALTER TABLE {table} ALTER COLUMN "{column}" TYPE TEXT USING "{column}"::text')
    for columns, lock in ((TEXT, seal_text), (BYTES, seal)):
        for table, column in columns:
            ids = [r[0] for r in bind.execute(sa.text(f'SELECT id FROM {table} WHERE "{column}" IS NOT NULL'))]  # noqa: S608
            for row_id in ids:  # one at a time: originals can be large
                value = bind.execute(sa.text(f'SELECT "{column}" FROM {table} WHERE id = :id'), {"id": row_id}).scalar_one()  # noqa: S608
                value = value if isinstance(value, str) else bytes(value)
                bind.execute(sa.text(f'UPDATE {table} SET "{column}" = :v WHERE id = :id'),  # noqa: S608
                             {"v": lock(value, f"{table}.{column}"), "id": row_id})
    # A plain hash of a document would let someone check whether a known file is stored.
    for row_id, a, b in bind.execute(sa.text("SELECT id, sha256, text_sha256 FROM sources")).all():
        bind.execute(sa.text("UPDATE sources SET sha256 = :a, text_sha256 = :b WHERE id = :id"),
                     {"a": keyed_digest(a), "b": b and keyed_digest(b), "id": row_id})


def downgrade() -> None:
    raise NotImplementedError("Restore a backup to go back to unencrypted content.")
