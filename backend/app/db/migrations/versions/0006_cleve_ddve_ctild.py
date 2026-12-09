"""CLEVE claim verification extensions, DDVE deletion jobs, and CTILD isolation events.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-09 00:25:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("answer_evidence_lineage", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("document_version", sa.Integer(), server_default="1", nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "evidence_trust_status",
                sa.String(length=24),
                server_default="VERIFIED",
                nullable=False,
            )
        )

    with op.batch_alter_table("answer_claims", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "cleve_status",
                sa.String(length=32),
                server_default="SUPPORTED",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "verification_score",
                sa.Float(),
                server_default="1.0",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("verification_explanation", sa.Text(), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "evidence_trust_status",
                sa.String(length=24),
                server_default="VERIFIED",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "regeneration_attempts", sa.Integer(), server_default="0", nullable=False
            )
        )
        batch_op.add_column(sa.Column("validated_text", sa.Text(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_answer_claims_cleve_status"),
            ["cleve_status"],
            unique=False,
        )

    op.create_table(
        "deletion_jobs",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("source_document_id", sa.String(length=64), nullable=False),
        sa.Column("document_name", sa.String(length=400), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("target_summary", sa.JSON(), nullable=False),
        sa.Column("component_states", sa.JSON(), nullable=False),
        sa.Column("verification_report", sa.JSON(), nullable=False),
        sa.Column("report_sha256", sa.String(length=64), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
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
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("deletion_jobs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_deletion_jobs_document_id"), ["document_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_deletion_jobs_status"), ["status"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_deletion_jobs_tenant_id"), ["tenant_id"], unique=False
        )
        batch_op.create_index(
            "ix_deletion_jobs_tenant_source_doc",
            ["tenant_id", "source_document_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_deletion_jobs_tenant_status_created",
            ["tenant_id", "status", "created_at"],
            unique=False,
        )

    op.create_table(
        "tenant_isolation_events",
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("target_tenant_id", sa.Uuid(), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("user_email", sa.String(length=320), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("resource_type", sa.String(length=32), nullable=True),
        sa.Column("resource_id", sa.String(length=64), nullable=True),
        sa.Column("endpoint", sa.String(length=255), nullable=True),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("blocked", sa.Boolean(), nullable=False),
        sa.Column("alert_triggered", sa.Boolean(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("tenant_isolation_events", schema=None) as batch_op:
        batch_op.create_index(
            "ix_isolation_events_tenant_created",
            ["tenant_id", "created_at"],
            unique=False,
        )
        batch_op.create_index(
            "ix_isolation_events_user_created",
            ["user_id", "created_at"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tenant_isolation_events_event_type"),
            ["event_type"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tenant_isolation_events_severity"),
            ["severity"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tenant_isolation_events_target_tenant_id"),
            ["target_tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tenant_isolation_events_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tenant_isolation_events_user_id"),
            ["user_id"],
            unique=False,
        )


def downgrade() -> None:
    op.drop_table("tenant_isolation_events")
    op.drop_table("deletion_jobs")

    with op.batch_alter_table("answer_claims", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_answer_claims_cleve_status"))
        batch_op.drop_column("validated_text")
        batch_op.drop_column("regeneration_attempts")
        batch_op.drop_column("evidence_trust_status")
        batch_op.drop_column("verification_explanation")
        batch_op.drop_column("verification_score")
        batch_op.drop_column("cleve_status")

    with op.batch_alter_table("answer_evidence_lineage", schema=None) as batch_op:
        batch_op.drop_column("evidence_trust_status")
        batch_op.drop_column("document_version")
