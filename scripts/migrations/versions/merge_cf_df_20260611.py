"""Merge creator-funding and decision-funnel Alembic heads.

This resolves the multiple-head state introduced when creator-funding risk
and decision-funnel queue/retry migrations both branched from the scam-gate
schema foundation.

Revision ID: merge_cf_df_20260611
Revises: creator_funding_risk_20260510, decision_funnel_queue_retry_20260510
Create Date: 2026-06-11
"""

from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = "merge_cf_df_20260611"
down_revision: Union[str, Sequence[str], None] = (
    "creator_funding_risk_20260510",
    "decision_funnel_queue_retry_20260510",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Merge schema branches without changing database objects."""


def downgrade() -> None:
    """Leave merge downgrade as a no-op."""
