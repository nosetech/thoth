"""resource_rollup（CPU・メモリの間引き #19）

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "resource_rollup",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("app_id", sa.String(), nullable=False),
        sa.Column("service_id", sa.String(), nullable=False),
        sa.Column("bucket_start", sa.DateTime(), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.Column("cpu_samples", sa.Integer(), nullable=False),
        sa.Column("cpu_avg", sa.Float(), nullable=True),
        sa.Column("cpu_min", sa.Float(), nullable=True),
        sa.Column("cpu_max", sa.Float(), nullable=True),
        sa.Column("rss_avg", sa.Float(), nullable=False),
        sa.Column("rss_min", sa.Integer(), nullable=False),
        sa.Column("rss_max", sa.Integer(), nullable=False),
        sa.Column("procs_max", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_resource_rollup")),
    )
    op.create_index(
        "ix_resource_rollup_service",
        "resource_rollup",
        ["app_id", "service_id", "bucket_start"],
        unique=True,
    )
    op.create_index("ix_resource_rollup_bucket", "resource_rollup", ["bucket_start"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_resource_rollup_bucket", table_name="resource_rollup")
    op.drop_index("ix_resource_rollup_service", table_name="resource_rollup")
    op.drop_table("resource_rollup")
