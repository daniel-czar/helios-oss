"""add_multi_currency_trading_support (FIXED)

Revision ID: 303de0c61002_fixed
Revises: coordinated_20251208
Create Date: 2025-12-09

This migration adds support for multi-currency trading (USDC + SOL) in Project Helios.
Fixed version that properly handles the reservation_status type creation and updates the dependency chain.
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '303de0c61002_fixed'
down_revision: Union[str, None] = 'coordinated_20251208'  # Fixed: point to actual current head
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Phase 0a: Create ENUM type for reservation status with IF NOT EXISTS check
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'reservation_status') THEN
                CREATE TYPE reservation_status AS ENUM ('PENDING', 'COMMITTED', 'ROLLED_BACK');
            END IF;
        END $$;
    """)
    
    # Phase 0a: Create capital_reservations table for Two-Phase Reservation Protocol
    op.create_table(
        'capital_reservations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('prediction_pool_address', sa.String(50), nullable=False),
        sa.Column('amount_usd', sa.Numeric(20, 8), nullable=False),
        sa.Column('status', postgresql.ENUM('PENDING', 'COMMITTED', 'ROLLED_BACK', name='reservation_status', create_type=False), 
                  nullable=False, server_default='PENDING'),
        sa.Column('created_at', sa.TIMESTAMP(timezone=True), server_default=sa.text('NOW()'), nullable=True),
        sa.Column('updated_at', sa.TIMESTAMP(timezone=True), server_default=sa.text('NOW()'), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['prediction_pool_address'], ['predictions_outbox.pool_address'], 
                                ondelete='RESTRICT')
    )
    
    # Create index for calculating pending sum
    op.create_index('idx_reservations_status', 'capital_reservations', ['status'])
    
    # CRITICAL: Only one PENDING reservation per prediction (prevents double-booking)
    op.create_index(
        'idx_reservations_prediction_pending',
        'capital_reservations',
        ['prediction_pool_address'],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'")
    )
    
    # Create trigger for updated_at (if function exists)
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'update_updated_at_column') THEN
                CREATE TRIGGER update_capital_reservations_updated_at
                    BEFORE UPDATE ON capital_reservations
                    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
            END IF;
        END $$;
    """)
    
    # Phase 0b: Create trading_inventory_log table for audit logging
    op.create_table(
        'trading_inventory_log',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('timestamp_utc', sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column('sol_balance_lamports', sa.BigInteger(), nullable=False),
        sa.Column('usdc_balance_lamports', sa.BigInteger(), nullable=False),
        sa.Column('sol_usd_rate', sa.Numeric(18, 8), nullable=True),  # NULL if price unavailable
        sa.Column('idle_inventory_nav_usd', sa.Numeric(24, 8), nullable=True),  # NULL if price unavailable
        sa.Column('status', sa.String(50), nullable=False),  # VALID, PRICE_UNAVAILABLE
        sa.Column('created_at', sa.TIMESTAMP(timezone=True), server_default=sa.text('NOW()'), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    
    # Create index for efficient timestamp queries
    op.create_index('idx_inventory_log_ts', 'trading_inventory_log', ['timestamp_utc'], 
                    postgresql_using='btree', postgresql_ops={'timestamp_utc': 'DESC'})
    
    # Phase 0c: Add pending transaction signature to predictions_outbox for startup reconciliation
    op.add_column('predictions_outbox', 
                  sa.Column('pending_tx_sig', sa.String(88), nullable=True))
    
    # Phase 0d: Alter executed_trades columns for FX tracking
    # First check if column exists before renaming
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM information_schema.columns 
                      WHERE table_name = 'executed_trades' 
                      AND column_name = 'fee_lamports') THEN
                ALTER TABLE executed_trades RENAME COLUMN fee_lamports TO fee_sol_lamports;
            END IF;
        END $$;
    """)
    
    # Add USD equivalent and estimation flag for fee
    op.add_column('executed_trades', 
                  sa.Column('fee_usd', sa.Numeric(18, 8), nullable=True))
    op.add_column('executed_trades', 
                  sa.Column('fee_estimated', sa.Boolean(), nullable=True, server_default='false'))
    
    # Add FX rate used for this transaction (SOL-quoted trades only)
    op.add_column('executed_trades', 
                  sa.Column('fx_rate', sa.Numeric(18, 8), nullable=True))
    op.add_column('executed_trades', 
                  sa.Column('fx_estimated', sa.Boolean(), nullable=True, server_default='false'))


def downgrade() -> None:
    # Remove FX tracking columns from executed_trades
    op.drop_column('executed_trades', 'fx_estimated')
    op.drop_column('executed_trades', 'fx_rate')
    op.drop_column('executed_trades', 'fee_estimated')
    op.drop_column('executed_trades', 'fee_usd')
    
    # Rename column back if it exists
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM information_schema.columns 
                      WHERE table_name = 'executed_trades' 
                      AND column_name = 'fee_sol_lamports') THEN
                ALTER TABLE executed_trades RENAME COLUMN fee_sol_lamports TO fee_lamports;
            END IF;
        END $$;
    """)
    
    # Remove pending_tx_sig from predictions_outbox
    op.drop_column('predictions_outbox', 'pending_tx_sig')
    
    # Drop trading_inventory_log table
    op.drop_index('idx_inventory_log_ts', table_name='trading_inventory_log')
    op.drop_table('trading_inventory_log')
    
    # Drop capital_reservations table
    op.execute("DROP TRIGGER IF EXISTS update_capital_reservations_updated_at ON capital_reservations")
    op.drop_index('idx_reservations_prediction_pending', table_name='capital_reservations')
    op.drop_index('idx_reservations_status', table_name='capital_reservations')
    op.drop_table('capital_reservations')
    
    # Drop ENUM type (with existence check)
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_type WHERE typname = 'reservation_status') THEN
                DROP TYPE reservation_status;
            END IF;
        END $$;
    """)