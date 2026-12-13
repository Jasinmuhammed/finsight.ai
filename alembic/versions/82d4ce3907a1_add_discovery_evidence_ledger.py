"""add discovery evidence ledger

Revision ID: 82d4ce3907a1
Revises: 27acb77f4b1d
Create Date: 2026-12-12 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "82d4ce3907a1"
down_revision: Union[str, Sequence[str], None] = "27acb77f4b1d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "discovery_investigations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "name", name="uq_discovery_investigation_user_name"
        ),
    )
    op.create_index(
        op.f("ix_discovery_investigations_user_id"),
        "discovery_investigations",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "discovery_relationships",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("investigation_id", sa.String(length=36), nullable=False),
        sa.Column("source_instrument_id", sa.String(length=36), nullable=False),
        sa.Column("target_instrument_id", sa.String(length=36), nullable=False),
        sa.Column("relation_type", sa.String(length=80), nullable=False),
        sa.Column("polarity", sa.String(length=12), nullable=False),
        sa.Column("source_ref", sa.Text(), nullable=False),
        sa.Column("source_published_at", sa.Date(), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("analyst_strength", sa.Numeric(precision=5, scale=4), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "polarity IN ('SUPPORTS', 'CONTRADICTS')",
            name="ck_discovery_relationship_polarity",
        ),
        sa.CheckConstraint(
            "analyst_strength >= 0 AND analyst_strength <= 1",
            name="ck_discovery_relationship_strength",
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_from IS NULL OR effective_to >= effective_from",
            name="ck_discovery_relationship_effective_dates",
        ),
        sa.ForeignKeyConstraint(
            ["investigation_id"],
            ["discovery_investigations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["source_instrument_id"], ["instruments.id"]),
        sa.ForeignKeyConstraint(["target_instrument_id"], ["instruments.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_discovery_relationships_investigation_id"),
        "discovery_relationships",
        ["investigation_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_discovery_relationships_source_instrument_id"),
        "discovery_relationships",
        ["source_instrument_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_discovery_relationships_target_instrument_id"),
        "discovery_relationships",
        ["target_instrument_id"],
        unique=False,
    )
    op.create_index(
        "ix_discovery_relationship_investigation",
        "discovery_relationships",
        ["investigation_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_discovery_relationship_investigation",
        table_name="discovery_relationships",
    )
    op.drop_index(
        op.f("ix_discovery_relationships_target_instrument_id"),
        table_name="discovery_relationships",
    )
    op.drop_index(
        op.f("ix_discovery_relationships_source_instrument_id"),
        table_name="discovery_relationships",
    )
    op.drop_index(
        op.f("ix_discovery_relationships_investigation_id"),
        table_name="discovery_relationships",
    )
    op.drop_table("discovery_relationships")
    op.drop_index(
        op.f("ix_discovery_investigations_user_id"),
        table_name="discovery_investigations",
    )
    op.drop_table("discovery_investigations")
