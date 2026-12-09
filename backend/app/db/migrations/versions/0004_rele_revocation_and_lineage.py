"""RELE revocation permissions, transactional outbox, and evidence lineage.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-08 00:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("document_permissions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tenant_id", sa.Uuid(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "permission_level",
                sa.String(length=16),
                server_default="READ",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "status",
                sa.String(length=16),
                server_default="ACTIVE",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "granted_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("(CURRENT_TIMESTAMP)"),
                nullable=False,
            )
        )
        batch_op.add_column(sa.Column("granted_by", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("revoked_by", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("revocation_reason", sa.Text(), nullable=True))
        batch_op.create_foreign_key(
            "fk_document_permissions_tenant_id",
            "tenants",
            ["tenant_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_foreign_key(
            "fk_document_permissions_granted_by",
            "users",
            ["granted_by"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_document_permissions_revoked_by",
            "users",
            ["revoked_by"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            batch_op.f("ix_document_permissions_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_document_permissions_status"),
            ["status"],
            unique=False,
        )
        batch_op.create_index(
            "ix_document_permissions_doc_user_status",
            ["document_id", "user_id", "status"],
            unique=False,
        )
        batch_op.create_index(
            "ix_document_permissions_tenant_doc_user_status",
            ["tenant_id", "document_id", "user_id", "status"],
            unique=False,
        )

    op.execute(
        "UPDATE document_permissions SET tenant_id = ("
        "SELECT tenant_id FROM documents WHERE documents.id = document_permissions.document_id"
        ") WHERE tenant_id IS NULL"
    )

    op.create_table(
        "revocation_events",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("affected_user_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["affected_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("revocation_events", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_revocation_events_affected_user_id"),
            ["affected_user_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_revocation_events_document_id"),
            ["document_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_revocation_events_status"),
            ["status"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_revocation_events_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_revocation_events_tenant_status_created",
            ["tenant_id", "status", "created_at"],
            unique=False,
        )
        batch_op.create_index(
            "ix_revocation_events_doc_user_created",
            ["document_id", "affected_user_id", "created_at"],
            unique=False,
        )

    op.create_table(
        "answer_evidence_lineage",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("source_document_id", sa.String(length=64), nullable=False),
        sa.Column("chunk_id", sa.String(length=64), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("citation_index", sa.Integer(), nullable=True),
        sa.Column("relevance_score", sa.Float(), nullable=False),
        sa.Column("evidence_status", sa.String(length=24), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("answer_evidence_lineage", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_answer_evidence_lineage_chunk_id"),
            ["chunk_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_answer_evidence_lineage_conversation_id"),
            ["conversation_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_answer_evidence_lineage_message_id"),
            ["message_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_answer_evidence_lineage_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_lineage_tenant_doc",
            ["tenant_id", "document_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_lineage_tenant_message_doc",
            ["tenant_id", "message_id", "document_id"],
            unique=False,
        )

    op.create_table(
        "answer_claims",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("claim_index", sa.Integer(), nullable=False),
        sa.Column("claim_text", sa.Text(), nullable=False),
        sa.Column("verification_status", sa.String(length=32), nullable=False),
        sa.Column("revalidated_text", sa.Text(), nullable=True),
        sa.Column("last_revalidated_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("answer_claims", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_answer_claims_conversation_id"),
            ["conversation_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_answer_claims_message_id"),
            ["message_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_answer_claims_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_answer_claims_verification_status"),
            ["verification_status"],
            unique=False,
        )
        batch_op.create_index(
            "ix_answer_claims_tenant_message",
            ["tenant_id", "message_id", "claim_index"],
            unique=False,
        )

    op.create_table(
        "claim_evidence_links",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.Column("lineage_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("chunk_id", sa.String(length=64), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["claim_id"], ["answer_claims.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["lineage_id"], ["answer_evidence_lineage.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("claim_evidence_links", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_claim_evidence_links_tenant_id"),
            ["tenant_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_claim_evidence_claim",
            ["claim_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_claim_evidence_doc",
            ["tenant_id", "document_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("claim_evidence_links", schema=None) as batch_op:
        batch_op.drop_index("ix_claim_evidence_doc")
        batch_op.drop_index("ix_claim_evidence_claim")
        batch_op.drop_index(batch_op.f("ix_claim_evidence_links_tenant_id"))
    op.drop_table("claim_evidence_links")

    with op.batch_alter_table("answer_claims", schema=None) as batch_op:
        batch_op.drop_index("ix_answer_claims_tenant_message")
        batch_op.drop_index(batch_op.f("ix_answer_claims_verification_status"))
        batch_op.drop_index(batch_op.f("ix_answer_claims_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_answer_claims_message_id"))
        batch_op.drop_index(batch_op.f("ix_answer_claims_conversation_id"))
    op.drop_table("answer_claims")

    with op.batch_alter_table("answer_evidence_lineage", schema=None) as batch_op:
        batch_op.drop_index("ix_lineage_tenant_message_doc")
        batch_op.drop_index("ix_lineage_tenant_doc")
        batch_op.drop_index(batch_op.f("ix_answer_evidence_lineage_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_answer_evidence_lineage_message_id"))
        batch_op.drop_index(batch_op.f("ix_answer_evidence_lineage_conversation_id"))
        batch_op.drop_index(batch_op.f("ix_answer_evidence_lineage_chunk_id"))
    op.drop_table("answer_evidence_lineage")

    with op.batch_alter_table("revocation_events", schema=None) as batch_op:
        batch_op.drop_index("ix_revocation_events_doc_user_created")
        batch_op.drop_index("ix_revocation_events_tenant_status_created")
        batch_op.drop_index(batch_op.f("ix_revocation_events_tenant_id"))
        batch_op.drop_index(batch_op.f("ix_revocation_events_status"))
        batch_op.drop_index(batch_op.f("ix_revocation_events_document_id"))
        batch_op.drop_index(batch_op.f("ix_revocation_events_affected_user_id"))
    op.drop_table("revocation_events")

    with op.batch_alter_table("document_permissions", schema=None) as batch_op:
        batch_op.drop_index("ix_document_permissions_tenant_doc_user_status")
        batch_op.drop_index("ix_document_permissions_doc_user_status")
        batch_op.drop_index(batch_op.f("ix_document_permissions_status"))
        batch_op.drop_index(batch_op.f("ix_document_permissions_tenant_id"))
        batch_op.drop_constraint("fk_document_permissions_revoked_by", type_="foreignkey")
        batch_op.drop_constraint("fk_document_permissions_granted_by", type_="foreignkey")
        batch_op.drop_constraint("fk_document_permissions_tenant_id", type_="foreignkey")
        batch_op.drop_column("revocation_reason")
        batch_op.drop_column("revoked_by")
        batch_op.drop_column("revoked_at")
        batch_op.drop_column("granted_by")
        batch_op.drop_column("granted_at")
        batch_op.drop_column("status")
        batch_op.drop_column("permission_level")
        batch_op.drop_column("tenant_id")
