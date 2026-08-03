# File: helios/migrations/script.py.mako
"""
Consolidate all TIMESTAMP columns to TIMESTAMPTZ and fix out-of-sync CHECK constraints.
- Fixes HELIOS-082: Inconsistent timestamp types.
- Fixes HELIOS-083: Out-of-sync CHECK constraint on open_positions.status.

Revision ID: 8039d3c3cdc0
Revises: add_calibration_artifacts
Create Date: 2025-08-16 00:30:40.082415

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = '8039d3c3cdc0'
# This MUST point to the previous migration's revision ID to maintain the chain.
down_revision = 'add_calibration_artifacts'
branch_labels = None
depends_on = None

# List of (table, column) tuples to convert to TIMESTAMPTZ for HELIOS-082
COLUMNS_TO_CONVERT = [
    ('tokens', 'created_at'),
    ('tokens', 'updated_at'),
    ('pools', 'status_changed_at'),
    ('pools', 'created_at'),
    ('pools', 'updated_at'),
    ('token_timeseries', 'timestamp'),
    ('token_timeseries', 'created_at'),
    ('pool_timeseries', 'timestamp'),
    ('pool_timeseries', 'created_at'),
    ('pipeline_state', 'updated_at'),
    ('token_static_cache', 'last_verified'),
    ('token_authority_events', 'event_timestamp'),
    ('token_authority_events', 'created_at'),
]

OLD_STATUS_CONSTRAINT_NAME = "ck_open_positions_status_domain"
NEW_STATUSES = ('OPEN', 'PENDING_EXIT', 'SOLD', 'ERROR', 'FAILED')


def upgrade() -> None:
    print("--- Applying HELIOS-082: Standardizing all TIMESTAMP columns to TIMESTAMPTZ ---")
    for table, column in COLUMNS_TO_CONVERT:
        print(f"Converting {table}.{column}...")
        # The USING clause is critical to correctly interpret existing naive timestamps as UTC
        op.execute(f"ALTER TABLE public.{table} ALTER COLUMN {column} TYPE TIMESTAMPTZ USING {column} AT TIME ZONE 'UTC'")

    print("\n--- Applying HELIOS-083: Updating CHECK constraint for open_positions.status ---")
    # Drop the old constraint
    op.drop_constraint(OLD_STATUS_CONSTRAINT_NAME, 'open_positions', type_='check')
    # Create the new, correct constraint
    op.create_check_constraint(
        OLD_STATUS_CONSTRAINT_NAME, # Can reuse the name
        'open_positions',
        sa.column('status').in_(NEW_STATUSES)
    )
    print("Constraint updated successfully.")


def downgrade() -> None:
    print("--- Reverting HELIOS-083: Restoring old CHECK constraint for open_positions.status ---")
    op.drop_constraint(OLD_STATUS_CONSTRAINT_NAME, 'open_positions', type_='check')
    op.create_check_constraint(
        OLD_STATUS_CONSTRAINT_NAME,
        'open_positions',
        sa.column('status').in_(['OPEN', 'SOLD', 'ERROR'])
    )

    print("\n--- Reverting HELIOS-082: Converting TIMESTAMPTZ columns back to TIMESTAMP ---")
    for table, column in COLUMNS_TO_CONVERT:
        print(f"Reverting {table}.{column}...")
        # This conversion will lose timezone information but is the correct rollback path
        op.execute(f"ALTER TABLE public.{table} ALTER COLUMN {column} TYPE TIMESTAMP WITHOUT TIME ZONE")