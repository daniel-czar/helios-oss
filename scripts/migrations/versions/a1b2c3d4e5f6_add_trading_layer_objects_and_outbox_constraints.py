# helios/migrations/versions/a1b2c3d4e5f6_add_trading_layer_objects_and_outbox_constraints.py
"""
Adds the foundational persistence objects for the Trading Layer and hardens
the existing predictions_outbox table with critical constraints and performance
indexes as specified in WP-T1 and the cross-package sanity review addendum.

Revision ID: a1b2c3d4e5f6
Revises: None (this is the first use after Alembic introduction, hence none)
Create Date: 2025-08-01 14:30:00.123456
"""
from alembic import op, context
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'a1b2c3d4e5f6'
down_revision = None # this is the first use after Alembic introduction, hence none
branch_labels = None # this is the first use after Alembic introduction, hence none
depends_on = None # this is the first use after Alembic introduction, hence none

def _column_exists(table_name, column_name):
    """Checks if a column exists in a table."""
    bind = op.get_context().bind
    inspector = sa.inspect(bind)
    columns = inspector.get_columns(table_name)
    return any(c['name'] == column_name for c in columns)

def upgrade() -> None:
    """
    Applies all schema changes for the Trading Layer.
    """
    op.create_table('open_positions',
        sa.Column('id', sa.INTEGER(), sa.Identity(start=1, cycle=False), autoincrement=True, nullable=False),
        sa.Column('pool_address', sa.TEXT(), nullable=False),
        sa.Column('token_mint_address', sa.TEXT(), nullable=False),
        sa.Column('tx_sig_entry', sa.TEXT(), nullable=False, unique=True),
        sa.Column('entry_price_usd', sa.NUMERIC(), nullable=False),
        sa.Column('entry_qty', sa.NUMERIC(), nullable=False),
        sa.Column('payout_bucket', sa.SMALLINT(), nullable=True),
        sa.Column('target_multiple', sa.NUMERIC(), nullable=True),
        sa.Column('max_hold_hours', sa.INTEGER(), nullable=False, server_default=sa.text('4')),
        sa.Column('status', sa.VARCHAR(length=8), nullable=False, server_default=sa.text("'OPEN'")),
        sa.Column('opened_ts', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.Column('closed_ts', postgresql.TIMESTAMP(timezone=True), nullable=True),
        # Removed the problematic computed column - we'll calculate expires_at in application code
        sa.PrimaryKeyConstraint('id', name=op.f('pk_open_positions')),
        sa.CheckConstraint("status IN ('OPEN', 'SOLD', 'ERROR')", name=op.f('ck_open_positions_status_domain'))
    )
    op.create_index('idx_open_positions_status_active', 'open_positions', ['status'], unique=False, postgresql_where=sa.text("status = 'OPEN'"))

    op.create_table('executed_trades',
        sa.Column('id', sa.INTEGER(), sa.Identity(start=1, cycle=False), autoincrement=True, nullable=False),
        sa.Column('position_id', sa.INTEGER(), nullable=True),
        sa.Column('pool_address', sa.TEXT(), nullable=False),
        sa.Column('side', sa.TEXT(), nullable=False),
        sa.Column('tx_sig', sa.TEXT(), nullable=False, unique=True),
        sa.Column('qty', sa.NUMERIC(), nullable=True),
        sa.Column('price_usd', sa.NUMERIC(), nullable=True),
        sa.Column('fee_lamports', sa.BIGINT(), nullable=True),
        sa.Column('pnl_usd', sa.NUMERIC(), nullable=True),
        sa.Column('created_ts', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.ForeignKeyConstraint(['position_id'], ['open_positions.id'], name=op.f('fk_executed_trades_position_id_open_positions')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_executed_trades')),
        sa.CheckConstraint("side IN ('BUY', 'SELL')", name=op.f('ck_executed_trades_side_domain'))
    )
    op.create_index('idx_executed_trades_position_id', 'executed_trades', ['position_id'], unique=False)

    op.create_table('trading_bankroll',
        sa.Column('id', sa.SMALLINT(), autoincrement=False, nullable=False),
        sa.Column('balance_usd', sa.NUMERIC(), nullable=False),
        sa.Column('updated_ts', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_trading_bankroll')),
        sa.CheckConstraint('id = 1', name=op.f('ck_trading_bankroll_singleton'))
    )
    op.execute("INSERT INTO trading_bankroll (id, balance_usd) VALUES (1, 100000) ON CONFLICT (id) DO NOTHING;")

    # Check if predictions_outbox table exists before trying to alter it
    bind = op.get_context().bind
    inspector = sa.inspect(bind)
    if 'predictions_outbox' in inspector.get_table_names():
        if not _column_exists('predictions_outbox', 'processed'):
            op.add_column('predictions_outbox', sa.Column('processed', sa.BOOLEAN(), server_default=sa.text('false'), nullable=False))
        
        op.create_index('idx_predictions_outbox_unprocessed', 'predictions_outbox', ['ts_utc'], unique=False, postgresql_where=sa.text('processed = false'))
        op.create_unique_constraint('ux_pool', 'predictions_outbox', ['pool_address'])
        
        # Only create this index if creation_time column exists
        if _column_exists('predictions_outbox', 'creation_time'):
            op.create_index('idx_exit_candidates', 'predictions_outbox', ['creation_time'], unique=False, postgresql_where=sa.text('exit_bucket IS NULL'))


def downgrade() -> None:
    """
    Reverts all schema changes for the Trading Layer.
    """
    # Check if predictions_outbox exists before trying to drop indexes
    bind = op.get_context().bind
    inspector = sa.inspect(bind)
    if 'predictions_outbox' in inspector.get_table_names():
        op.drop_index('idx_exit_candidates', table_name='predictions_outbox')
        op.drop_constraint('ux_pool', 'predictions_outbox', type_='unique')
        op.drop_index('idx_predictions_outbox_unprocessed', table_name='predictions_outbox')
        if _column_exists('predictions_outbox', 'processed'):
            op.drop_column('predictions_outbox', 'processed')

    op.drop_table('trading_bankroll')
    
    op.drop_index('idx_executed_trades_position_id', table_name='executed_trades')
    op.drop_table('executed_trades')
    
    op.drop_index('idx_open_positions_status_active', table_name='open_positions')
    op.drop_table('open_positions')