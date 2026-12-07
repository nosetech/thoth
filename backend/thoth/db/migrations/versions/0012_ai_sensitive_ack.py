"""ai_analysis に機密情報の検出の確認日時を追加（#83）

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("ai_analysis") as batch:
        batch.add_column(sa.Column("sensitive_acknowledged_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("ai_analysis") as batch:
        batch.drop_column("sensitive_acknowledged_at")
