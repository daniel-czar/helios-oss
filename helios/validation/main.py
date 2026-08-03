# helios/validation/main.py
"""Validation Harness CLI entrypoint."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from helios.validation.harness import ValidationHarness
from helios.validation.report import generate_console_report


def _log_best_effort(
    logger_obj: logging.Logger, method_name: str, message: str
) -> None:
    """Emit a log message without letting logger failures alter exit behavior."""

    try:
        method = getattr(logger_obj, method_name)
        method(message)
    except Exception:
        pass


def parse_args():
    parser = argparse.ArgumentParser(
        description="Helios Validation Harness — Full-stack pre-production testing"
    )
    parser.add_argument("--csv", required=True, type=Path, help="Path to pool CSV file")
    parser.add_argument(
        "--db-url",
        required=True,
        help="Test database URL (required, no default for safety)",
    )
    parser.add_argument(
        "--minutes",
        type=int,
        default=45,
        help="Backfill window in minutes (default: 45)",
    )
    parser.add_argument(
        "--skip-backfill",
        action="store_true",
        help="Skip Phase 1 (backfill) if data already exists",
    )
    parser.add_argument(
        "--skip-trading", action="store_true", help="Skip Phase 3 (trading evaluation)"
    )
    parser.add_argument("--output", type=Path, help="Optional: JSON report output path")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging level (default: INFO)",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    # Configure logging
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger("ValidationHarness")

    # Validate inputs
    if not args.csv.exists():
        _log_best_effort(logger, "error", f"CSV file not found: {args.csv}")
        sys.exit(1)

    # Safety check: warn if db-url looks like production
    if "render" in args.db_url.lower() or "prod" in args.db_url.lower():
        _log_best_effort(
            logger,
            "error",
            "⛔ Database URL appears to be production! "
            "Validation harness must use a test database. Aborting.",
        )
        sys.exit(1)

    # Run harness
    harness = ValidationHarness(
        csv_path=args.csv,
        db_url=args.db_url,
        backfill_minutes=args.minutes,
        skip_backfill=args.skip_backfill,
        skip_trading=args.skip_trading,
        output_path=args.output,
    )

    try:
        result = asyncio.run(harness.run())

        # Generate and print detailed console report
        console_report = generate_console_report(result)
        print(console_report)

        # Exit with appropriate code
        sys.exit(0 if result.success else 1)

    except Exception as e:
        _log_best_effort(logger, "exception", f"Validation harness failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
