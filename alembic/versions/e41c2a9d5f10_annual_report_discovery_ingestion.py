"""annual report discovery ingestion

Revision ID: e41c2a9d5f10
Revises: 82d4ce3907a1
Create Date: 2026-12-13 12:00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e41c2a9d5f10"
down_revision: Union[str, Sequence[str], None] = "82d4ce3907a1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("discovery_relationships") as batch_op:
        batch_op.add_column(sa.Column("evidence_quote", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("evidence_page", sa.Integer(), nullable=True))

    op.create_table(
        "annual_reports",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("investigation_id", sa.String(36), nullable=False),
        sa.Column("issuer_instrument_id", sa.String(36), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("fiscal_year", sa.String(16), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("page_text", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["investigation_id"], ["discovery_investigations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["issuer_instrument_id"], ["instruments.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("investigation_id", "sha256", name="uq_annual_report_investigation_hash"),
    )
    op.create_index(op.f("ix_annual_reports_investigation_id"), "annual_reports", ["investigation_id"])
    op.create_table(
        "annual_report_candidates",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("report_id", sa.String(36), nullable=False),
        sa.Column("entity_name", sa.String(255), nullable=False),
        sa.Column("relation_type", sa.String(16), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(12), server_default="UNVERIFIED", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("graph_relationship_id", sa.String(36), nullable=True),
        sa.CheckConstraint("status IN ('UNVERIFIED', 'APPROVED', 'REJECTED')", name="ck_annual_candidate_status"),
        sa.CheckConstraint("page_number > 0", name="ck_annual_candidate_page"),
        sa.ForeignKeyConstraint(["report_id"], ["annual_reports.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["graph_relationship_id"], ["discovery_relationships.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_annual_report_candidates_report_id"), "annual_report_candidates", ["report_id"])
    op.create_index("ix_annual_candidates_report_status", "annual_report_candidates", ["report_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_annual_candidates_report_status", table_name="annual_report_candidates")
    op.drop_index(op.f("ix_annual_report_candidates_report_id"), table_name="annual_report_candidates")
    op.drop_table("annual_report_candidates")
    op.drop_index(op.f("ix_annual_reports_investigation_id"), table_name="annual_reports")
    op.drop_table("annual_reports")
    with op.batch_alter_table("discovery_relationships") as batch_op:
        batch_op.drop_column("evidence_page")
        batch_op.drop_column("evidence_quote")
