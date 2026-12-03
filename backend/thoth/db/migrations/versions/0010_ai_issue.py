"""ai_analysis に改善 issue の作成結果を追加（#71）

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("ai_analysis") as batch:
        batch.add_column(sa.Column("issue_url", sa.String(), nullable=True))
        batch.add_column(sa.Column("issue_number", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("issue_created_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("ai_analysis") as batch:
        batch.drop_column("issue_created_at")
        batch.drop_column("issue_number")
        batch.drop_column("issue_url")
