"""Job queue reliability: attempts, leases, backoff, dependencies

Revision ID: 20261215_0003
Revises: 20260303_0002
Create Date: 2026-12-15 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261215_0003"
down_revision: str | None = "20260303_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column(
        "jobs", sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3")
    )
    op.add_column("jobs", sa.Column("worker_id", sa.String(length=128), nullable=True))
    op.add_column("jobs", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("jobs", sa.Column("available_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "jobs",
        sa.Column(
            "depends_on_job_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.create_index("ix_jobs_status_lease_expires_at", "jobs", ["status", "lease_expires_at"])

    # Jobs left RUNNING by pre-lease workers can never finish: expire their lease
    # now so the reaper re-queues (or fails) them on the next worker poll.
    op.execute("UPDATE jobs SET lease_expires_at = now(), attempts = 1 WHERE status = 'RUNNING'")


def downgrade() -> None:
    op.drop_index("ix_jobs_status_lease_expires_at", table_name="jobs")
    op.drop_column("jobs", "depends_on_job_ids")
    op.drop_column("jobs", "available_at")
    op.drop_column("jobs", "lease_expires_at")
    op.drop_column("jobs", "worker_id")
    op.drop_column("jobs", "max_attempts")
    op.drop_column("jobs", "attempts")
