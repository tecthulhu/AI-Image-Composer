"""Scene drafts and atomic version numbering

Revision ID: 20261216_0004
Revises: 20261215_0003
Create Date: 2026-12-16 12:00:00

Autosave (PUT /scenes/{id}/spec) now writes scenes.draft_spec_json instead of
creating a version row; versions are created only explicitly. Version numbers
come from scenes.latest_version_number, incremented atomically, so concurrent
saves can no longer collide on the (scene_id, version_number) unique index.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261216_0004"
down_revision: str | None = "20261215_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "scenes",
        sa.Column("draft_spec_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "scenes",
        sa.Column("latest_version_number", sa.Integer(), nullable=False, server_default="0"),
    )
    # Existing scenes keep no draft: reads fall back to their latest version.
    op.execute(
        """
        UPDATE scenes SET latest_version_number = v.max_version
        FROM (
            SELECT scene_id, MAX(version_number) AS max_version
            FROM scene_versions GROUP BY scene_id
        ) AS v
        WHERE scenes.id = v.scene_id
        """
    )


def downgrade() -> None:
    op.drop_column("scenes", "latest_version_number")
    op.drop_column("scenes", "draft_spec_json")
