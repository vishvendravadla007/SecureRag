"""KBPDE document provenance, security assessments, signals, and conflicts.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-08 23:55:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("documents", schema=None) as batch_op:
        batch_op.add_column(sa.Column("content_sha256", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("version_number", sa.Integer(), server_default="1", nullable=False)
        )
        batch_op.add_column(
            sa.Column("trust_score", sa.Integer(), server_default="100", nullable=False)
        )
        batch_op.add_column(
            sa.Column("risk_score", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "security_status",
                sa.String(length=24),
                server_default="VERIFIED",
                nullable=False,
            )
        )
        batch_op.create_index(
            batch_op.f("ix_documents_security_status"),
            ["security_status"],
            unique=False,
        )
        batch_op.create_index(
            "ix_documents_tenant_sha256",
            ["tenant_id", "content_sha256"],
            unique=False,
        )
        batch_op.create_index(
            "ix_documents_tenant_sec_status",
            ["tenant_id", "security_status"],
            unique=False,
        )

    op.create_table(
        "document_provenance",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("uploader_id", sa.Uuid(), nullable=True),
        sa.Column("upload_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("file_name", sa.String(length=400), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("source_metadata", sa.JSON(), nullable=False),
        sa.Column("integrity_status", sa.String(length=32), nullable=False),
        sa.Column("duplicate_of_document_id", sa.Uuid(), nullable=True),
        sa.Column("hash_changed_from_previous", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["duplicate_of_document_id"], ["documents.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploader_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("document_provenance", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_document_provenance_document_id"),
            ["document_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_document_provenance_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_doc_provenance_tenant_doc_ver",
            ["tenant_id", "document_id", "version_number"],
            unique=False,
        )
        batch_op.create_index(
            "ix_doc_provenance_tenant_hash",
            ["tenant_id", "file_hash"],
            unique=False,
        )

    op.create_table(
        "kb_security_assessments",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("provenance_id", sa.Uuid(), nullable=True),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("trust_score", sa.Integer(), nullable=False),
        sa.Column("risk_score", sa.Integer(), nullable=False),
        sa.Column("risk_level", sa.String(length=16), nullable=False),
        sa.Column("verification_status", sa.String(length=24), nullable=False),
        sa.Column("policy_action", sa.String(length=16), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("signals_summary", sa.JSON(), nullable=False),
        sa.Column("chunk_risks", sa.JSON(), nullable=False),
        sa.Column("analysis_status", sa.String(length=16), nullable=False),
        sa.Column("analysis_error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["provenance_id"], ["document_provenance.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("kb_security_assessments", schema=None) as batch_op:
        batch_op.create_index(
            "ix_kb_assessments_doc_ver",
            ["document_id", "version_number"],
            unique=False,
        )
        batch_op.create_index(
            "ix_kb_assessments_tenant_risk",
            ["tenant_id", "risk_score"],
            unique=False,
        )
        batch_op.create_index(
            "ix_kb_assessments_tenant_status",
            ["tenant_id", "verification_status"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_kb_security_assessments_document_id"),
            ["document_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_kb_security_assessments_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_kb_security_assessments_verification_status"),
            ["verification_status"],
            unique=False,
        )

    op.create_table(
        "kb_poisoning_signals",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("assessment_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_id", sa.String(length=64), nullable=True),
        sa.Column("signal_type", sa.String(length=48), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("score_contribution", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=240), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("related_document_id", sa.Uuid(), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["assessment_id"], ["kb_security_assessments.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["related_document_id"], ["documents.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("kb_poisoning_signals", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_kb_poisoning_signals_assessment_id"),
            ["assessment_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_kb_poisoning_signals_document_id"),
            ["document_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_kb_poisoning_signals_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_kb_signals_tenant_doc",
            ["tenant_id", "document_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_kb_signals_tenant_type",
            ["tenant_id", "signal_type"],
            unique=False,
        )

    op.create_table(
        "kb_conflicts",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("topic_key", sa.String(length=180), nullable=False),
        sa.Column("claim_topic", sa.String(length=300), nullable=False),
        sa.Column("doc_a_id", sa.Uuid(), nullable=True),
        sa.Column("doc_b_id", sa.Uuid(), nullable=True),
        sa.Column("chunk_a_id", sa.String(length=64), nullable=True),
        sa.Column("chunk_b_id", sa.String(length=64), nullable=True),
        sa.Column("statement_a", sa.Text(), nullable=False),
        sa.Column("statement_b", sa.Text(), nullable=False),
        sa.Column("value_a", sa.String(length=120), nullable=True),
        sa.Column("value_b", sa.String(length=120), nullable=True),
        sa.Column("context_metadata", sa.JSON(), nullable=False),
        sa.Column("is_legitimate_scoped_difference", sa.Boolean(), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("review_status", sa.String(length=24), nullable=False),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("resolved_by", sa.Uuid(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["doc_a_id"], ["documents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["doc_b_id"], ["documents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["resolved_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("kb_conflicts", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_kb_conflicts_review_status"),
            ["review_status"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_kb_conflicts_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_kb_conflicts_tenant_status",
            ["tenant_id", "review_status"],
            unique=False,
        )
        batch_op.create_index(
            "ix_kb_conflicts_tenant_topic",
            ["tenant_id", "topic_key"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("kb_conflicts", schema=None) as batch_op:
        batch_op.drop_index("ix_kb_conflicts_tenant_topic")
        batch_op.drop_index("ix_kb_conflicts_tenant_status")
        batch_op.drop_index(batch_op.f("ix_kb_conflicts_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_kb_conflicts_review_status"))
    op.drop_table("kb_conflicts")

    with op.batch_alter_table("kb_poisoning_signals", schema=None) as batch_op:
        batch_op.drop_index("ix_kb_signals_tenant_type")
        batch_op.drop_index("ix_kb_signals_tenant_doc")
        batch_op.drop_index(batch_op.f("ix_kb_poisoning_signals_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_kb_poisoning_signals_document_id"))
        batch_op.drop_index(batch_op.f("ix_kb_poisoning_signals_assessment_id"))
    op.drop_table("kb_poisoning_signals")

    with op.batch_alter_table("kb_security_assessments", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_kb_security_assessments_verification_status"))
        batch_op.drop_index(batch_op.f("ix_kb_security_assessments_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_kb_security_assessments_document_id"))
        batch_op.drop_index("ix_kb_assessments_tenant_status")
        batch_op.drop_index("ix_kb_assessments_tenant_risk")
        batch_op.drop_index("ix_kb_assessments_doc_ver")
    op.drop_table("kb_security_assessments")

    with op.batch_alter_table("document_provenance", schema=None) as batch_op:
        batch_op.drop_index("ix_doc_provenance_tenant_hash")
        batch_op.drop_index("ix_doc_provenance_tenant_doc_ver")
        batch_op.drop_index(batch_op.f("ix_document_provenance_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_document_provenance_document_id"))
    op.drop_table("document_provenance")

    with op.batch_alter_table("documents", schema=None) as batch_op:
        batch_op.drop_index("ix_documents_tenant_sec_status")
        batch_op.drop_index("ix_documents_tenant_sha256")
        batch_op.drop_index(batch_op.f("ix_documents_security_status"))
        batch_op.drop_column("security_status")
        batch_op.drop_column("risk_score")
        batch_op.drop_column("trust_score")
        batch_op.drop_column("version_number")
        batch_op.drop_column("content_sha256")
