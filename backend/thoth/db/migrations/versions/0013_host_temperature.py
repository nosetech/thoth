"""PC の温度の収集結果と 5 分集約（#95）

Revision ID: 0013
Revises: 0012
Create Date: 2027-01-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "host_temperature_sample",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("sensor", sa.String(), nullable=False),
        sa.Column("celsius", sa.Float(), nullable=False),
        sa.Column("sampled_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_host_temperature_sample"),
    )
    op.create_index("ix_host_temperature_sample_sampled", "host_temperature_sample", ["sampled_at"])
    op.create_table(
        "host_temperature_rollup",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("sensor", sa.String(), nullable=False),
        sa.Column("bucket_start", sa.DateTime(), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.Column("celsius_avg", sa.Float(), nullable=False),
        sa.Column("celsius_min", sa.Float(), nullable=False),
        sa.Column("celsius_max", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_host_temperature_rollup"),
    )
    op.create_index(
        "ix_host_temperature_rollup_sensor",
        "host_temperature_rollup",
        ["sensor", "bucket_start"],
        unique=True,
    )
    op.create_index(
        "ix_host_temperature_rollup_bucket", "host_temperature_rollup", ["bucket_start"]
    )


def downgrade() -> None:
    op.drop_table("host_temperature_rollup")
    op.drop_table("host_temperature_sample")
