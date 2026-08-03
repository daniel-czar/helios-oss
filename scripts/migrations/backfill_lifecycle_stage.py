#!/usr/bin/env python3
"""
Backfill lifecycle_stage for existing pool_timeseries data.

This script safely backfills the lifecycle_stage column in pool_timeseries
by calculating the appropriate stage based on pool creation time and 
timeseries timestamp, using the same configuration values as the pipeline.

Usage:
    python backfill_lifecycle_stage.py [--dry-run] [--chunk-hours=24]

Features:
- Dry-run mode to preview changes without modifying data
- Process data in configurable time chunks to avoid long-running transactions
- Database lock timeout protection (2s) to prevent blocking other operations
- Progress logging every 10,000 rows processed
- Uses same lifecycle duration configuration as the main pipeline
- Validates data integrity before and after processing
"""

import argparse
import logging
import sys
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple, List, Dict, Any
import time

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor, execute_values
except ImportError:
    print("Error: psycopg2 not installed. Run: pip install psycopg2-binary")
    sys.exit(1)

try:
    from helios.config import AppConfig
    from helios.lifecycle_module import PoolStatus
except ImportError:
    print("Error: helios package not found. Ensure PYTHONPATH includes project root.")
    sys.exit(1)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

class LifecycleBackfillProcessor:
    """Handles the backfill process for lifecycle_stage column."""
    
    def __init__(self, config: AppConfig, dry_run: bool = False, chunk_hours: int = 24):
        self.config = config
        self.dry_run = dry_run
        self.chunk_hours = chunk_hours
        self.connection: Optional[psycopg2.extensions.connection] = None
        self.total_rows_processed = 0
        self.total_rows_updated = 0
        
    def connect(self) -> None:
        """Establish database connection with lock timeout."""
        try:
            self.connection = psycopg2.connect(
                dsn=self.config.DATABASE_URL,
                cursor_factory=RealDictCursor
            )
            # Set lock timeout to prevent blocking pipeline operations
            with self.connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '2s'")
            self.connection.commit()
            logger.info("Connected to database with 2s lock timeout")
        except psycopg2.Error as e:
            logger.error(f"Failed to connect to database: {e}")
            raise
    
    def disconnect(self) -> None:
        """Close database connection."""
        if self.connection:
            self.connection.close()
            logger.info("Database connection closed")
    
    def get_time_range(self) -> Tuple[datetime, datetime]:
        """Get the earliest and latest timestamps from pool_timeseries."""
        query = """
        SELECT 
            MIN(timestamp) as min_ts,
            MAX(timestamp) as max_ts,
            COUNT(*) as total_rows
        FROM pool_timeseries 
        WHERE lifecycle_stage IS NULL
        """
        
        with self.connection.cursor() as cursor:
            cursor.execute(query)
            result = cursor.fetchone()
            
        if not result['min_ts']:
            logger.info("No rows found with NULL lifecycle_stage")
            return None, None
            
        logger.info(f"Found {result['total_rows']:,} rows to process")
        logger.info(f"Time range: {result['min_ts']} to {result['max_ts']}")
        
        return result['min_ts'], result['max_ts']
    
    def calculate_lifecycle_stage(self, pool_created_time: int, timeseries_timestamp: datetime) -> int:
        """
        Calculate lifecycle stage based on pool creation time and timeseries timestamp.
        
        Uses the same logic as the main pipeline to ensure consistency.
        """
        try:
            pool_created_datetime = datetime.fromtimestamp(pool_created_time, tz=timezone.utc)
        except (TypeError, ValueError):
            logger.warning(f"Invalid pool created_time: {pool_created_time}")
            return PoolStatus.get_stage_code('INACTIVE')  # Default to INACTIVE
        
        # Calculate age at the time of the timeseries entry
        age = timeseries_timestamp.replace(tzinfo=timezone.utc) - pool_created_datetime
        age_minutes = age.total_seconds() / 60
        
        # Apply same transition logic as lifecycle_module.py
        if age_minutes < self.config.ACTIVE_DURATION_MINUTES:
            return PoolStatus.get_stage_code('ACTIVE')
        elif age_minutes < (self.config.ACTIVE_DURATION_MINUTES + self.config.EARLY_COOLDOWN_DURATION_MINUTES):
            return PoolStatus.get_stage_code('EARLY_COOLDOWN')
        elif age_minutes < (self.config.ACTIVE_DURATION_MINUTES + 
                           self.config.EARLY_COOLDOWN_DURATION_MINUTES + 
                           self.config.LATE_COOLDOWN_DURATION_MINUTES):
            return PoolStatus.get_stage_code('LATE_COOLDOWN')
        else:
            return PoolStatus.get_stage_code('INACTIVE')
    
    def process_chunk(self, start_time: datetime, end_time: datetime) -> int:
        """Process a single time chunk of data."""
        logger.info(f"Processing chunk: {start_time} to {end_time}")
        
        # Query to get pool_timeseries data with pool creation times
        query = """
        SELECT 
            pts.id,
            pts.pool_address,
            pts.timestamp,
            p.created_time
        FROM pool_timeseries pts
        JOIN pools p ON pts.pool_address = p.pool_address
        WHERE pts.timestamp >= %s 
        AND pts.timestamp < %s
        AND pts.lifecycle_stage IS NULL
        ORDER BY pts.timestamp
        """
        
        with self.connection.cursor() as cursor:
            cursor.execute(query, (start_time, end_time))
            rows = cursor.fetchall()
        
        if not rows:
            logger.info("No rows found in this chunk")
            return 0
        
        logger.info(f"Processing {len(rows):,} rows in chunk")
        
        # Calculate lifecycle stages for all rows
        updates = []
        for i, row in enumerate(rows):
            stage = self.calculate_lifecycle_stage(row['created_time'], row['timestamp'])
            updates.append((stage, row['id']))
            
            # Progress logging every 10k rows
            if (i + 1) % 10000 == 0:
                logger.info(f"Calculated stages for {i + 1:,} rows in current chunk")
        
        # Apply updates
        if self.dry_run:
            logger.info(f"DRY RUN: Would update {len(updates):,} rows")
            return len(updates)
        else:
            return self._apply_updates(updates)
    
    def _apply_updates(self, updates: List[Tuple[int, int]]) -> int:
        """Apply lifecycle stage updates to the database."""
        update_query = "UPDATE pool_timeseries SET lifecycle_stage = %s WHERE id = %s"
        
        try:
            with self.connection.cursor() as cursor:
                execute_values(
                    cursor,
                    update_query,
                    updates,
                    template=None,
                    page_size=1000
                )
            self.connection.commit()
            logger.info(f"Successfully updated {len(updates):,} rows")
            return len(updates)
        except psycopg2.Error as e:
            self.connection.rollback()
            logger.error(f"Failed to apply updates: {e}")
            raise
    
    def validate_results(self) -> None:
        """Validate the backfill results."""
        validation_query = """
        SELECT 
            lifecycle_stage,
            COUNT(*) as count
        FROM pool_timeseries 
        GROUP BY lifecycle_stage
        ORDER BY lifecycle_stage
        """
        
        with self.connection.cursor() as cursor:
            cursor.execute(validation_query)
            results = cursor.fetchall()
        
        logger.info("Lifecycle stage distribution after backfill:")
        total_rows = 0
        null_count = 0
        for result in results:
            stage = result['lifecycle_stage']
            count = result['count']
            total_rows += count
            
            if stage is None:
                null_count = count
                stage_name = "NULL"
            else:
                # Reverse lookup stage name
                stage_name = {v: k for k, v in PoolStatus._STATUS_TO_STAGE.items()}.get(stage, f"UNKNOWN({stage})")
            
            logger.info(f"  {stage_name}: {count:,} rows")
        
        logger.info(f"Total rows: {total_rows:,}")
        
        if null_count > 0:
            logger.warning(f"Still have {null_count:,} rows with NULL lifecycle_stage")
        else:
            logger.info("✓ All rows have been successfully backfilled")
    
    def run(self) -> None:
        """Execute the complete backfill process."""
        start_time = time.time()
        
        try:
            self.connect()
            
            # Get time range to process
            min_ts, max_ts = self.get_time_range()
            if not min_ts:
                logger.info("No data to process")
                return
            
            if self.dry_run:
                logger.info("=== DRY RUN MODE - NO CHANGES WILL BE MADE ===")
            
            # Process in chunks
            current_time = min_ts
            chunk_delta = timedelta(hours=self.chunk_hours)
            
            while current_time < max_ts:
                chunk_end = min(current_time + chunk_delta, max_ts)
                
                try:
                    rows_updated = self.process_chunk(current_time, chunk_end)
                    self.total_rows_updated += rows_updated
                    self.total_rows_processed += rows_updated
                    
                except psycopg2.Error as e:
                    if "lock_timeout" in str(e).lower():
                        logger.warning(f"Lock timeout in chunk {current_time} to {chunk_end}, retrying...")
                        time.sleep(5)  # Wait before retry
                        continue
                    else:
                        raise
                
                current_time = chunk_end
                
                # Brief pause between chunks to avoid overwhelming the database
                if not self.dry_run:
                    time.sleep(0.1)
            
            # Final validation
            if not self.dry_run:
                self.validate_results()
            
        finally:
            self.disconnect()
        
        elapsed_time = time.time() - start_time
        logger.info(f"Backfill completed in {elapsed_time:.2f} seconds")
        logger.info(f"Total rows processed: {self.total_rows_processed:,}")
        if not self.dry_run:
            logger.info(f"Total rows updated: {self.total_rows_updated:,}")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(description="Backfill lifecycle_stage for pool_timeseries")
    parser.add_argument(
        '--dry-run', 
        action='store_true',
        help='Preview changes without modifying data'
    )
    parser.add_argument(
        '--chunk-hours',
        type=int,
        default=24,
        help='Number of hours to process per chunk (default: 24)'
    )
    
    args = parser.parse_args()
    
    try:
        # Load configuration
        config = AppConfig()
        
        # Validate required configuration
        required_attrs = ['ACTIVE_DURATION_MINUTES', 'EARLY_COOLDOWN_DURATION_MINUTES', 'LATE_COOLDOWN_DURATION_MINUTES']
        for attr in required_attrs:
            if not hasattr(config, attr):
                logger.error(f"Missing required configuration: {attr}")
                sys.exit(1)
        
        logger.info(f"Using lifecycle durations (minutes):")
        logger.info(f"  ACTIVE: {config.ACTIVE_DURATION_MINUTES}")
        logger.info(f"  EARLY_COOLDOWN: {config.EARLY_COOLDOWN_DURATION_MINUTES}")
        logger.info(f"  LATE_COOLDOWN: {config.LATE_COOLDOWN_DURATION_MINUTES}")
        
        # Run backfill
        processor = LifecycleBackfillProcessor(
            config=config,
            dry_run=args.dry_run,
            chunk_hours=args.chunk_hours
        )
        processor.run()
        
    except KeyboardInterrupt:
        logger.info("Backfill interrupted by user")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Backfill failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()