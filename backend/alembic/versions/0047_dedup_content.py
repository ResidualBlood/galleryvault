"""Create the tables behind content-based duplicates and series decisions.

One migration for the whole feature (docs/specs/dedup-series.md §4): later
batches only add code, so they cannot collide on revisions.

* ``gallery_fingerprints`` - per-gallery evidence and the keys candidates are
  looked up by; ``revision`` / ``links_revision`` tell the worker what is stale.
* ``duplicate_links`` - the relation of one pair of gids, replaced on recompute.
* ``duplicate_decisions`` - what the user decided about a pair; never written
  by a recompute.
* ``series_item_removals`` / ``series_tombstones`` - manual series edits a
  rebuild must respect.

Schema only.  Existing ``duplicate_groups`` rows are not read or changed here:
dismissed groups are imported into ``duplicate_decisions`` by the application
(spec §7.3), so ``downgrade()`` is a plain drop of the five tables.

Revision ID: 0047_dedup_content
Revises: 0046_task_runs
Create Date: 2026-12-24
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0047_dedup_content"
down_revision = "0046_task_runs"
branch_labels = None
depends_on = None

_STALE_LINKS = "links_revision IS DISTINCT FROM revision"


def _empty(kind: str) -> sa.TextClause:
    return sa.text(f"'{{}}'::{kind}[]")


def upgrade() -> None:
    op.create_table(
        "gallery_fingerprints",
        sa.Column(
            "gallery_id",
            sa.BigInteger(),
            sa.ForeignKey("galleries.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("algo", sa.SmallInteger(), nullable=False),
        sa.Column("source_sig", sa.String(length=64), nullable=False),
        sa.Column("meta_sig", sa.String(length=32), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "page_keys",
            postgresql.ARRAY(sa.BigInteger()),
            nullable=False,
            server_default=_empty("bigint"),
        ),
        sa.Column("keys_exact", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "size_pairs",
            postgresql.ARRAY(sa.BigInteger()),
            nullable=False,
            server_default=_empty("bigint"),
        ),
        sa.Column(
            "looks", sa.LargeBinary(), nullable=False, server_default=sa.text("'\\x'::bytea")
        ),
        sa.Column("looks_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "band_keys",
            postgresql.ARRAY(sa.Integer()),
            nullable=False,
            server_default=_empty("integer"),
        ),
        sa.Column(
            "title_keys",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=_empty("text"),
        ),
        sa.Column(
            "author_keys",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=_empty("text"),
        ),
        sa.Column(
            "author_skipped",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=_empty("text"),
        ),
        sa.Column("revision", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column("links_revision", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.String(length=32), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    for column in ("page_keys", "size_pairs", "band_keys", "title_keys", "author_keys"):
        op.create_index(
            f"idx_gallery_fingerprints_{column}",
            "gallery_fingerprints",
            [column],
            postgresql_using="gin",
        )
    op.create_index(
        "idx_gallery_fingerprints_stale_links",
        "gallery_fingerprints",
        ["gallery_id"],
        postgresql_where=sa.text(_STALE_LINKS),
    )

    op.create_table(
        "duplicate_links",
        sa.Column("gid_a", sa.BigInteger(), primary_key=True),
        sa.Column("gid_b", sa.BigInteger(), primary_key=True),
        sa.Column("tier", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("redundant_gid", sa.BigInteger(), nullable=True),
        sa.Column("inside_gid", sa.BigInteger(), nullable=True),
        sa.Column("shared", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("a_in_b", sa.REAL(), nullable=False, server_default=sa.text("0")),
        sa.Column("b_in_a", sa.REAL(), nullable=False, server_default=sa.text("0")),
        sa.Column("looks_matched", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("coverage", sa.REAL(), nullable=True),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("gid_a < gid_b", name="ck_duplicate_links_order"),
        sa.CheckConstraint(
            "tier IN ('deletable', 'version', 'review')", name="ck_duplicate_links_tier"
        ),
        sa.CheckConstraint(
            "redundant_gid IS NULL "
            "OR (tier = 'deletable' AND redundant_gid IN (gid_a, gid_b))",
            name="ck_duplicate_links_redundant",
        ),
        sa.CheckConstraint(
            "inside_gid IS NULL OR (tier = 'version' AND inside_gid IN (gid_a, gid_b))",
            name="ck_duplicate_links_inside",
        ),
    )
    op.create_index("idx_duplicate_links_gid_b", "duplicate_links", ["gid_b"])

    op.create_table(
        "duplicate_decisions",
        sa.Column("gid_a", sa.BigInteger(), primary_key=True),
        sa.Column("gid_b", sa.BigInteger(), primary_key=True),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column(
            "source", sa.String(length=16), nullable=False, server_default=sa.text("'user'")
        ),
        sa.Column(
            "decided_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("gid_a < gid_b", name="ck_duplicate_decisions_order"),
        sa.CheckConstraint(
            "verdict IN ('distinct', 'same')", name="ck_duplicate_decisions_verdict"
        ),
        sa.CheckConstraint(
            "source IN ('user', 'migrated')", name="ck_duplicate_decisions_source"
        ),
    )
    op.create_index("idx_duplicate_decisions_gid_b", "duplicate_decisions", ["gid_b"])

    op.create_table(
        "series_item_removals",
        sa.Column(
            "series_id",
            sa.BigInteger(),
            sa.ForeignKey("series.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "gallery_id",
            sa.BigInteger(),
            sa.ForeignKey("galleries.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "removed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_series_item_removals_gallery_id", "series_item_removals", ["gallery_id"]
    )

    op.create_table(
        "series_tombstones",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("match_key", sa.String(length=512), nullable=False),
        sa.Column(
            "member_gallery_ids",
            postgresql.ARRAY(sa.BigInteger()),
            nullable=False,
            server_default=_empty("bigint"),
        ),
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("idx_series_tombstones_match_key", "series_tombstones", ["match_key"])


def downgrade() -> None:
    op.drop_index("idx_series_tombstones_match_key", table_name="series_tombstones")
    op.drop_table("series_tombstones")
    op.drop_index("idx_series_item_removals_gallery_id", table_name="series_item_removals")
    op.drop_table("series_item_removals")
    op.drop_index("idx_duplicate_decisions_gid_b", table_name="duplicate_decisions")
    op.drop_table("duplicate_decisions")
    op.drop_index("idx_duplicate_links_gid_b", table_name="duplicate_links")
    op.drop_table("duplicate_links")
    op.drop_index("idx_gallery_fingerprints_stale_links", table_name="gallery_fingerprints")
    for column in ("author_keys", "title_keys", "band_keys", "size_pairs", "page_keys"):
        op.drop_index(f"idx_gallery_fingerprints_{column}", table_name="gallery_fingerprints")
    op.drop_table("gallery_fingerprints")
