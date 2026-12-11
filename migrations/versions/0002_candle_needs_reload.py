"""candle_sync.needs_reload: nến bị điều chỉnh giá phát hiện khi ingest, lượt sau phải tải lại 250 phiên.

Revision ID: 0002
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE candle_sync ADD COLUMN needs_reload BOOLEAN NOT NULL DEFAULT FALSE")


def downgrade() -> None:
    op.execute("ALTER TABLE candle_sync DROP COLUMN needs_reload")
