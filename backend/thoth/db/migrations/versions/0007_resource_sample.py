"""resource_sample（CPU・メモリ収集 #18）

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "resource_sample",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("app_id", sa.String(), nullable=False),
        sa.Column("service_id", sa.String(), nullable=False),
        sa.Column("pid", sa.Integer(), nullable=False),
        sa.Column("cpu_percent", sa.Float(), nullable=True),
        sa.Column("rss_bytes", sa.Integer(), nullable=False),
        sa.Column("num_procs", sa.Integer(), nullable=False),
        sa.Column("sampled_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_resource_sample")),
    )
    op.create_index(
        "ix_resource_sample_service",
        "resource_sample",
        ["app_id", "service_id", "sampled_at"],
        unique=False,
    )
    op.create_index("ix_resource_sample_sampled", "resource_sample", ["sampled_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_resource_sample_sampled", table_name="resource_sample")
    op.drop_index("ix_resource_sample_service", table_name="resource_sample")
    op.drop_table("resource_sample")
