"""Composite indexes on the hot lookup paths.

Revision ID: 0002
Revises: 0001

The initial schema shipped with primary keys and unique constraints only. Once
the jobs table had real volume, three queries dominated and each was doing a
sequential scan followed by an in-memory sort:

  1. worker queue poll     WHERE status = 'pending' ORDER BY created_at
  2. per-object history    WHERE hubspot_object_id = ? ORDER BY created_at DESC
  3. per-job audit trail   WHERE job_id = ? ORDER BY ts

Each index below is built for exactly one of them: the leading column matches
the equality predicate, the trailing column matches the sort, so the planner
gets both the filter and the ordering from one index and never sorts.

The queue index is partial. Pending rows are a small, roughly constant slice
while the table grows without bound, so restricting the index to that slice
keeps it proportional to the backlog rather than to the history - and lets the
planner use an index-only path for the poll.

Indexes are created CONCURRENTLY so that applying this against a live table
does not take a write lock. That requires each statement to run outside a
transaction, hence the autocommit block.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # CREATE INDEX CONCURRENTLY cannot run inside a transaction block.
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_jobs_pending_created",
            "ingestion_jobs",
            ["created_at"],
            postgresql_where="status = 'pending'",
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_jobs_object_created",
            "ingestion_jobs",
            ["hubspot_object_id", "created_at"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_jobs_status_created",
            "ingestion_jobs",
            ["status", "created_at"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_log_job_ts",
            "job_log_entries",
            ["job_id", "ts"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_webhook_events_object_occurred",
            "webhook_events",
            ["hubspot_object_id", "occurred_at"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_contacts_email", "contact_records", ["email"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_contacts_portal_updated",
            "contact_records",
            ["portal_id", "updated_at"],
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, table in [
            ("ix_contacts_portal_updated", "contact_records"),
            ("ix_contacts_email", "contact_records"),
            ("ix_webhook_events_object_occurred", "webhook_events"),
            ("ix_log_job_ts", "job_log_entries"),
            ("ix_jobs_status_created", "ingestion_jobs"),
            ("ix_jobs_object_created", "ingestion_jobs"),
            ("ix_jobs_pending_created", "ingestion_jobs"),
        ]:
            op.drop_index(name, table_name=table, postgresql_concurrently=True)
