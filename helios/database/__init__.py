# helios/database/__init__.py
"""Database layer for Project Helios with modular data access patterns."""

# DatabaseHandler is deprecated - import it directly if needed for tests
from helios.database.core import DbCore
from helios.database.pipeline import PipelineDataAccess
from helios.database.prediction import PredictionDataAccess
from helios.database.trading import TradingDataAccess
from helios.database.exceptions import DatabaseError, DBConnectionError, QueryError

__all__ = [
    # 'DatabaseHandler' removed - deprecated, import directly if needed
    "DbCore",  # Core connection management
    "PipelineDataAccess",
    "PredictionDataAccess",
    "TradingDataAccess",
    "DatabaseError",
    "DBConnectionError",
    "QueryError",
]
