import sqlalchemy as sa

from alembic import op

revision = "0047_update_confirmed_at"
down_revision = "0046_task_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "gallery_updates", sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("gallery_updates", "confirmed_at")
