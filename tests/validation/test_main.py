"""
Unit tests for `helios.validation.main`.

These tests validate CLI argument parsing and main() control flow, without invoking
the real ValidationHarness implementation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from helios.validation import main as validation_main
from helios.validation.report import EnhancedValidationResult


class TestParseArgs:
    def test_parse_args_parses_required_arguments_and_defaults(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Parses required args and applies defaults for optional flags."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        monkeypatch.setattr(
            validation_main.sys,
            "argv",
            [
                "prog",
                "--csv",
                str(csv_path),
                "--db-url",
                "postgresql://test:test@localhost:5432/test",
            ],
        )

        args = validation_main.parse_args()

        assert args.csv == csv_path
        assert args.db_url == "postgresql://test:test@localhost:5432/test"
        assert args.minutes == 45
        assert args.skip_backfill is False
        assert args.skip_trading is False
        assert args.output is None
        assert args.log_level == "INFO"

    def test_parse_args_parses_flags_and_paths(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Parses optional flags, minutes, log level, and output path."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        output_path = tmp_path / "report.json"
        monkeypatch.setattr(
            validation_main.sys,
            "argv",
            [
                "prog",
                "--csv",
                str(csv_path),
                "--db-url",
                "postgresql://test:test@localhost:5432/test",
                "--minutes",
                "10",
                "--skip-backfill",
                "--skip-trading",
                "--output",
                str(output_path),
                "--log-level",
                "DEBUG",
            ],
        )

        args = validation_main.parse_args()

        assert args.minutes == 10
        assert args.skip_backfill is True
        assert args.skip_trading is True
        assert args.output == output_path
        assert args.log_level == "DEBUG"


@dataclass(frozen=True)
class _Args:
    csv: Path
    db_url: str
    minutes: int = 45
    skip_backfill: bool = False
    skip_trading: bool = False
    output: Path | None = None
    log_level: str = "INFO"


class TestMain:
    def test_main_exits_when_csv_missing(self, tmp_path: Path):
        """Exits with code 1 when the CSV path does not exist."""
        args = _Args(
            csv=tmp_path / "missing.csv",
            db_url="postgresql://test:test@localhost:5432/test",
        )

        logger = MagicMock()
        with (
            patch("helios.validation.main.parse_args", return_value=args),
            patch("helios.validation.main.logging.basicConfig"),
            patch("helios.validation.main.logging.getLogger", return_value=logger),
            patch("helios.validation.main.ValidationHarness") as harness_cls,
            pytest.raises(SystemExit) as exc,
        ):
            validation_main.main()

        assert exc.value.code == 1
        harness_cls.assert_not_called()
        assert logger.error.call_count >= 1
        assert "CSV file not found" in str(logger.error.call_args.args[0])

    def test_main_exits_when_csv_missing_even_if_logger_breaks(self, tmp_path: Path):
        """Broken error logging must not bypass the missing-CSV exit path."""
        args = _Args(
            csv=tmp_path / "missing.csv",
            db_url="postgresql://test:test@localhost:5432/test",
        )

        logger = MagicMock()
        logger.error.side_effect = RuntimeError("log fail")
        with (
            patch("helios.validation.main.parse_args", return_value=args),
            patch("helios.validation.main.logging.basicConfig"),
            patch("helios.validation.main.logging.getLogger", return_value=logger),
            patch("helios.validation.main.ValidationHarness") as harness_cls,
            pytest.raises(SystemExit) as exc,
        ):
            validation_main.main()

        assert exc.value.code == 1
        harness_cls.assert_not_called()

    def test_main_exits_when_db_url_looks_like_production(self, tmp_path: Path):
        """Exits with code 1 when db-url contains production-like keywords."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        args = _Args(csv=csv_path, db_url="postgresql://prod-db.example.com:5432/prod")

        logger = MagicMock()
        with (
            patch("helios.validation.main.parse_args", return_value=args),
            patch("helios.validation.main.logging.basicConfig"),
            patch("helios.validation.main.logging.getLogger", return_value=logger),
            patch("helios.validation.main.ValidationHarness") as harness_cls,
            pytest.raises(SystemExit) as exc,
        ):
            validation_main.main()

        assert exc.value.code == 1
        harness_cls.assert_not_called()
        assert logger.error.call_count >= 1
        assert "Database URL appears to be production" in str(
            logger.error.call_args.args[0]
        )

    def test_main_exits_when_db_url_looks_like_production_even_if_logger_breaks(
        self, tmp_path: Path
    ):
        """Broken error logging must not bypass the production-DB safety exit."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        args = _Args(csv=csv_path, db_url="postgresql://prod-db.example.com:5432/prod")

        logger = MagicMock()
        logger.error.side_effect = RuntimeError("log fail")
        with (
            patch("helios.validation.main.parse_args", return_value=args),
            patch("helios.validation.main.logging.basicConfig"),
            patch("helios.validation.main.logging.getLogger", return_value=logger),
            patch("helios.validation.main.ValidationHarness") as harness_cls,
            pytest.raises(SystemExit) as exc,
        ):
            validation_main.main()

        assert exc.value.code == 1
        harness_cls.assert_not_called()

    def test_main_runs_harness_prints_report_and_exits_zero_on_success(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ):
        """Runs harness, prints console report, and exits 0 when result.success is True."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        output_path = tmp_path / "report.json"
        args = _Args(
            csv=csv_path,
            db_url="postgresql://test:test@localhost:5432/test",
            output=output_path,
        )

        result = EnhancedValidationResult(
            success=True,
            pools_processed=1,
            backfill_success=1,
            backfill_failed=0,
            predictions_generated=1,
            buy_signals=0,
            rejections=0,
        )

        logger = MagicMock()
        harness = MagicMock()
        harness.run = AsyncMock(return_value=result)

        with (
            patch("helios.validation.main.parse_args", return_value=args),
            patch("helios.validation.main.logging.basicConfig"),
            patch("helios.validation.main.logging.getLogger", return_value=logger),
            patch(
                "helios.validation.main.ValidationHarness", return_value=harness
            ) as harness_cls,
            patch(
                "helios.validation.main.generate_console_report",
                return_value="CONSOLE_REPORT",
            ),
            pytest.raises(SystemExit) as exc,
        ):
            validation_main.main()

        assert exc.value.code == 0
        harness_cls.assert_called_once()
        captured = capsys.readouterr()
        assert "CONSOLE_REPORT" in captured.out

    def test_main_runs_harness_and_exits_one_on_failure(self, tmp_path: Path):
        """Exits with code 1 when result.success is False."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        args = _Args(csv=csv_path, db_url="postgresql://test:test@localhost:5432/test")

        result = EnhancedValidationResult(
            success=False,
            pools_processed=1,
            backfill_success=0,
            backfill_failed=1,
            predictions_generated=0,
            buy_signals=0,
            rejections=0,
            errors=["boom"],
        )

        logger = MagicMock()
        harness = MagicMock()
        harness.run = AsyncMock(return_value=result)

        with (
            patch("helios.validation.main.parse_args", return_value=args),
            patch("helios.validation.main.logging.basicConfig"),
            patch("helios.validation.main.logging.getLogger", return_value=logger),
            patch("helios.validation.main.ValidationHarness", return_value=harness),
            patch(
                "helios.validation.main.generate_console_report",
                return_value="CONSOLE_REPORT",
            ),
            pytest.raises(SystemExit) as exc,
        ):
            validation_main.main()

        assert exc.value.code == 1

    def test_main_logs_exception_and_exits_one_when_harness_raises(
        self, tmp_path: Path
    ):
        """Logs unexpected exceptions and exits with code 1."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        args = _Args(csv=csv_path, db_url="postgresql://test:test@localhost:5432/test")

        logger = MagicMock()
        harness = MagicMock()
        harness.run = AsyncMock(side_effect=RuntimeError("boom"))

        with (
            patch("helios.validation.main.parse_args", return_value=args),
            patch("helios.validation.main.logging.basicConfig"),
            patch("helios.validation.main.logging.getLogger", return_value=logger),
            patch("helios.validation.main.ValidationHarness", return_value=harness),
            pytest.raises(SystemExit) as exc,
        ):
            validation_main.main()

        assert exc.value.code == 1
        logger.exception.assert_called_once()

    def test_main_exits_one_when_harness_raises_even_if_exception_logger_breaks(
        self, tmp_path: Path
    ):
        """Broken exception logging must not bypass the failure exit path."""
        csv_path = tmp_path / "pools.csv"
        csv_path.write_text("pool_address,creation_time\nPoolA,2024-01-01T00:00:00Z\n")
        args = _Args(csv=csv_path, db_url="postgresql://test:test@localhost:5432/test")

        logger = MagicMock()
        logger.exception.side_effect = RuntimeError("log fail")
        harness = MagicMock()
        harness.run = AsyncMock(side_effect=RuntimeError("boom"))

        with (
            patch("helios.validation.main.parse_args", return_value=args),
            patch("helios.validation.main.logging.basicConfig"),
            patch("helios.validation.main.logging.getLogger", return_value=logger),
            patch("helios.validation.main.ValidationHarness", return_value=harness),
            pytest.raises(SystemExit) as exc,
        ):
            validation_main.main()

        assert exc.value.code == 1
