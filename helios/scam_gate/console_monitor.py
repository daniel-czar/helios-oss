"""Console monitoring helpers for long-running scam blacklist builds."""

from __future__ import annotations

import sys
import time
from typing import Any

from helios.scam_gate.blacklist_builder import BlacklistProgressSnapshot


_SPECIAL_EVENTS = {
    "run_started",
    "resumed",
    "seed_started",
    "seed_completed",
    "wallet_skipped",
    "checkpoint_written",
    "budget_hit",
    "run_completed",
}


class BlacklistConsoleMonitor:
    """Best-effort live console monitor with rich and plain-text fallbacks."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        plain_interval_seconds: float = 5.0,
        rich_interval_seconds: float = 0.25,
    ) -> None:
        self._enabled = enabled
        self._plain_interval_seconds = plain_interval_seconds
        self._rich_interval_seconds = rich_interval_seconds
        self._last_plain_emit_monotonic = 0.0
        self._last_rich_emit_monotonic = 0.0
        self._last_snapshot: BlacklistProgressSnapshot | None = None
        self._rich_available = False
        self._rich_console: Any = None
        self._live: Any = None
        self._tty_enabled = False

    def __enter__(self) -> "BlacklistConsoleMonitor":
        if not self._enabled:
            return self
        self._tty_enabled = bool(getattr(sys.stderr, "isatty", lambda: False)())
        if not self._tty_enabled:
            return self
        try:
            from rich.console import Console

            self._rich_console = Console(stderr=True)
            self._rich_available = True
        except Exception:
            self._rich_available = False
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        """Stop any active live display."""
        if self._live is not None:
            try:
                self._live.stop()
            except Exception:
                pass
        self._live = None

    def update(self, snapshot: BlacklistProgressSnapshot) -> None:
        """Record and render one progress update."""
        if not self._enabled:
            return
        self._last_snapshot = snapshot
        if self._rich_available and self._tty_enabled:
            self._update_rich(snapshot)
            return
        self._update_plain(snapshot)

    def _update_rich(self, snapshot: BlacklistProgressSnapshot) -> None:
        """Render or refresh the rich live panel."""
        try:
            now = time.monotonic()
            if snapshot.event not in _SPECIAL_EVENTS and (
                now - self._last_rich_emit_monotonic < self._rich_interval_seconds
            ):
                return
            if self._live is None:
                from rich.live import Live

                self._live = Live(
                    self._render(snapshot),
                    console=self._rich_console,
                    refresh_per_second=4,
                    transient=False,
                )
                self._live.start()
            else:
                self._live.update(self._render(snapshot), refresh=True)
            self._last_rich_emit_monotonic = now
            if snapshot.event in _SPECIAL_EVENTS and self._rich_console is not None:
                self._rich_console.log(snapshot.message)
        except Exception:
            self._rich_available = False
            self._update_plain(snapshot)

    def _render(self, snapshot: BlacklistProgressSnapshot) -> Any:
        """Return the rich renderable for the current snapshot."""
        from rich import box
        from rich.panel import Panel
        from rich.table import Table

        table = Table(box=box.SIMPLE_HEAVY)
        table.add_column("Metric")
        table.add_column("Value", justify="right")
        table.add_row("Status", snapshot.run_status)
        table.add_row(
            "Seed",
            self._seed_progress_label(snapshot),
        )
        table.add_row("Current Wallet", _shorten_wallet(snapshot.current_wallet))
        table.add_row("Current Hop", str(snapshot.current_hop or 0))
        table.add_row("Queue Depth", str(snapshot.queue_depth))
        table.add_row("Seed Wallets", str(snapshot.current_seed_wallets))
        table.add_row("Total Wallets", str(snapshot.total_blacklist_wallets))
        table.add_row("Exchange Stops", str(snapshot.exchange_terminations))
        table.add_row("Pages Fetched", str(snapshot.pages_fetched))
        table.add_row("Transfers Examined", str(snapshot.transfers_examined))
        table.add_row("Qualifying SOL", str(snapshot.qualifying_sol_transfers))
        table.add_row(
            "Below Threshold",
            str(snapshot.threshold_filtered_transfers),
        )
        table.add_row("Non-SOL Filtered", str(snapshot.non_sol_filtered_transfers))
        table.add_row("Invalid Filtered", str(snapshot.invalid_filtered_transfers))
        table.add_row(
            "Edges Trimmed",
            str(snapshot.edges_trimmed_by_wallet_cap),
        )
        table.add_row(
            "Transfer Fetch Skips",
            str(snapshot.transfer_fetch_failures),
        )
        table.add_row(
            "Known Prunes",
            str(snapshot.known_wallet_expansion_prunes),
        )
        table.add_row("Checkpoints", str(snapshot.checkpoints_written))
        table.add_row(
            "Checkpoint Age", _format_age(snapshot.last_checkpoint_age_seconds)
        )
        table.add_row("Elapsed", _format_duration(snapshot.elapsed_seconds))
        return Panel(
            table,
            title="Scam Blacklist Builder",
            subtitle=snapshot.message,
        )

    def _update_plain(self, snapshot: BlacklistProgressSnapshot) -> None:
        """Emit periodic plain-text operator lines."""
        now = time.monotonic()
        should_emit = snapshot.event in _SPECIAL_EVENTS
        if not should_emit and (
            now - self._last_plain_emit_monotonic < self._plain_interval_seconds
        ):
            return
        self._last_plain_emit_monotonic = now
        print(self._plain_line(snapshot), file=sys.stderr, flush=True)

    def _plain_line(self, snapshot: BlacklistProgressSnapshot) -> str:
        """Return a concise plain-text status line."""
        return (
            f"[blacklist:{snapshot.event}] {snapshot.message} | "
            f"seed={self._seed_progress_label(snapshot)} "
            f"wallet={_shorten_wallet(snapshot.current_wallet)} "
            f"hop={snapshot.current_hop or 0} "
            f"queue={snapshot.queue_depth} "
            f"seed_wallets={snapshot.current_seed_wallets} "
            f"total_wallets={snapshot.total_blacklist_wallets} "
            f"exchange_stops={snapshot.exchange_terminations} "
            f"pages={snapshot.pages_fetched} "
            f"qualifying={snapshot.qualifying_sol_transfers} "
            f"below_threshold={snapshot.threshold_filtered_transfers} "
            f"non_sol={snapshot.non_sol_filtered_transfers} "
            f"trimmed={snapshot.edges_trimmed_by_wallet_cap} "
            f"transfer_fetch_skips={snapshot.transfer_fetch_failures} "
            f"known_prunes={snapshot.known_wallet_expansion_prunes} "
            f"checkpoints={snapshot.checkpoints_written} "
            f"elapsed={_format_duration(snapshot.elapsed_seconds)}"
        )

    def _seed_progress_label(self, snapshot: BlacklistProgressSnapshot) -> str:
        """Return the current seed position label."""
        if snapshot.current_seed_number <= 0 or not snapshot.current_seed:
            return "-"
        return (
            f"{snapshot.current_seed_number}/{snapshot.total_seeds} "
            f"{_shorten_wallet(snapshot.current_seed)}"
        )


def _shorten_wallet(value: str | None) -> str:
    """Return a human-friendly short wallet label."""
    if value is None or not value.strip():
        return "-"
    if len(value) <= 12:
        return value
    return f"{value[:6]}...{value[-6:]}"


def _format_duration(seconds: float) -> str:
    """Return a compact elapsed duration."""
    total_seconds = max(0, int(seconds))
    minutes, sec = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:d}h{minutes:02d}m{sec:02d}s"
    if minutes > 0:
        return f"{minutes:d}m{sec:02d}s"
    return f"{sec:d}s"


def _format_age(seconds: float | None) -> str:
    """Return a compact checkpoint-age label."""
    if seconds is None:
        return "-"
    return _format_duration(seconds)
