# File: helios/migrations/script.py.mako
"""increase execution_intents intent_id column size

Revision ID: 3a4d265419d2
Revises: db2bd96a8beb
Create Date: 2025-08-29 03:55:38.736895

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '3a4d265419d2'
down_revision = 'db2bd96a8beb'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Increase intent_id column size from 64 to 100 characters
    # This is needed because intent_id format is: worker_id (32) + pool_address (44) + uuid (8) + underscores (2) = 86 chars
    op.alter_column('execution_intents', 'intent_id', 
                   type_=sa.String(100), 
                   existing_type=sa.String(64))


def downgrade() -> None:
    # Revert back to 64 characters (may cause data truncation if longer values exist)
    op.alter_column('execution_intents', 'intent_id', 
                   type_=sa.String(64), 
                   existing_type=sa.String(100))