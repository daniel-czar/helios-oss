"""Unit tests for `helios.orchestrator.pipeline.stages.side_collector_sync_stage`."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from helios.orchestrator.pipeline.interfaces import CycleContext, PoolRecord
from helios.orchestrator.pipeline.stages.side_collector_sync_stage import (
    SideCollectorSyncStage,
)
from helios.providers.pool_log_mux import PoolLogMuxShardCapacityError


@dataclass
class _TxStub:
    added: list[str]
    removed: list[str]

    async def add_pool(self, pool_id: str) -> None:
        self.added.append(pool_id)

    async def remove_pool(self, pool_id: str) -> None:
        self.removed.append(pool_id)


@dataclass
class _VolumeStub:
    added: list[tuple[str, str, str, str | None, str | None, str | None]]
    removed: list[str]

    async def add_pool(
        self,
        pool_id: str,
        base_mint: str,
        quote_mint: str,
        *,
        base_vault: str | None = None,
        quote_vault: str | None = None,
        program_id: str | None = None,
    ) -> None:
        self.added.append(
            (pool_id, base_mint, quote_mint, base_vault, quote_vault, program_id)
        )

    async def remove_pool(self, pool_id: str) -> None:
        self.removed.append(pool_id)


@dataclass
class _TraderStub:
    added: list[str]
    removed: list[str]

    async def add_pool(
        self,
        pool_id: str,
        *,
        base_mint: str | None = None,
        quote_mint: str | None = None,
        base_vault: str | None = None,
        quote_vault: str | None = None,
        program_id: str | None = None,
    ) -> None:
        self.added.append(pool_id)

    async def remove_pool(self, pool_id: str) -> None:
        self.removed.append(pool_id)


def _pool(pid: str) -> PoolRecord:
    return PoolRecord(
        pool_address=pid,
        program_id="PROG",
        token1_address="BASE",
        token1_account="BASE_VAULT",
        token2_address="QUOTE",
        token2_account="QUOTE_VAULT",
        status="ACTIVE",
        is_reference_pool=False,
    )


class TestSideCollectorSyncStage:
    @pytest.mark.asyncio
    async def test_init_uses_explicit_app_config_tuning_values(
        self, mock_app_config
    ) -> None:
        """Constructor reads the promoted AppConfig tuning fields directly."""
        mock_app_config.SIDE_COLLECTOR_SYNC_CONCURRENCY = 7
        mock_app_config.SIDE_COLLECTOR_SYNC_ADD_CAP = 125
        mock_app_config.SIDE_COLLECTOR_SYNC_REMOVE_CAP = 300

        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=None,
            unique_trader_collector=None,
        )
        assert stage._sem._value == 7
        assert stage._add_cap == 125
        assert stage._remove_cap == 300

    @pytest.mark.asyncio
    async def test_none_volume_and_trader_collectors_are_skipped(
        self, mock_app_config
    ) -> None:
        """Process succeeds when optional collectors are None."""
        tx = _TxStub(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=tx,
            volume_collector=None,
            unique_trader_collector=None,
        )
        ctx = CycleContext(pools_monitored=[_pool("P1")])
        out = await stage.process(ctx)

        assert out is ctx
        assert tx.added == ["P1"]

    @pytest.mark.asyncio
    async def test_tx_add_failure_logs_and_does_not_track(
        self, mock_app_config
    ) -> None:
        """When tx_counter.add_pool raises, pool is NOT added to _tx_pools."""

        class _FailingTx(_TxStub):
            async def add_pool(self, pool_id: str) -> None:
                raise RuntimeError("ws down")

        tx = _FailingTx(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=tx,
            volume_collector=None,
            unique_trader_collector=None,
        )
        ctx = CycleContext(pools_monitored=[_pool("P1")])
        await stage.process(ctx)

        assert "P1" not in stage._tx_pools

    @pytest.mark.asyncio
    async def test_tx_capacity_failure_logs_error_and_does_not_track(
        self, mock_app_config, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Shard-capacity add failures are loud but do not add the pool to tracked state."""

        class _CapacityFailingTx(_TxStub):
            async def add_pool(self, pool_id: str) -> None:
                raise PoolLogMuxShardCapacityError(
                    "PoolLogMux shard capacity exhausted"
                )

        tx = _CapacityFailingTx(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=tx,
            volume_collector=None,
            unique_trader_collector=None,
        )

        with caplog.at_level("ERROR"):
            await stage.process(CycleContext(pools_monitored=[_pool("P1")]))

        assert "P1" not in stage._tx_pools
        assert "tx_counter add_pool capacity_exhausted pid=P1" in caplog.text

    @pytest.mark.asyncio
    async def test_tx_remove_failure_keeps_pool_tracked(self, mock_app_config) -> None:
        """When tx_counter.remove_pool raises, pool stays in _tx_pools."""

        class _FailingRemoveTx(_TxStub):
            async def remove_pool(self, pool_id: str) -> None:
                raise RuntimeError("ws down")

        tx = _FailingRemoveTx(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=tx,
            volume_collector=None,
            unique_trader_collector=None,
        )
        # First cycle: add P1 successfully
        ctx = CycleContext(pools_monitored=[_pool("P1")])
        await stage.process(ctx)
        assert "P1" in stage._tx_pools

        # Second cycle: remove P1 but remove fails → still tracked
        ctx2 = CycleContext(pools_monitored=[])
        await stage.process(ctx2)
        assert "P1" in stage._tx_pools

    @pytest.mark.asyncio
    async def test_volume_add_failure_does_not_track(self, mock_app_config) -> None:
        """When volume_collector.add_pool raises, pool is NOT added to _volume_pools."""

        class _FailingVol(_VolumeStub):
            async def add_pool(self, pool_id, base_mint, quote_mint, **kw) -> None:
                raise RuntimeError("volume ws down")

        vol = _FailingVol(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=vol,
            unique_trader_collector=None,
        )
        ctx = CycleContext(pools_monitored=[_pool("P1")])
        await stage.process(ctx)

        assert "P1" not in stage._volume_pools

    @pytest.mark.asyncio
    async def test_volume_capacity_failure_logs_error_and_does_not_track(
        self, mock_app_config, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Volume collector capacity failures are loud and leave the pool retryable."""

        class _CapacityFailingVol(_VolumeStub):
            async def add_pool(self, pool_id, base_mint, quote_mint, **kw) -> None:
                raise PoolLogMuxShardCapacityError(
                    "PoolLogMux shard capacity exhausted"
                )

        vol = _CapacityFailingVol(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=vol,
            unique_trader_collector=None,
        )

        with caplog.at_level("ERROR"):
            await stage.process(CycleContext(pools_monitored=[_pool("P1")]))

        assert "P1" not in stage._volume_pools
        assert "volume_collector add_pool capacity_exhausted pid=P1" in caplog.text

    @pytest.mark.asyncio
    async def test_volume_remove_failure_keeps_tracked(self, mock_app_config) -> None:
        """When volume_collector.remove_pool raises, pool stays in _volume_pools."""

        class _FailingRemoveVol(_VolumeStub):
            async def remove_pool(self, pool_id: str) -> None:
                raise RuntimeError("remove failed")

        vol = _FailingRemoveVol(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=vol,
            unique_trader_collector=None,
        )
        ctx = CycleContext(pools_monitored=[_pool("P1")])
        await stage.process(ctx)
        assert "P1" in stage._volume_pools

        ctx2 = CycleContext(pools_monitored=[])
        await stage.process(ctx2)
        assert "P1" in stage._volume_pools

    @pytest.mark.asyncio
    async def test_traders_add_failure_does_not_track(self, mock_app_config) -> None:
        """When unique_trader_collector.add_pool raises, pool is NOT tracked."""

        class _FailingTrader(_TraderStub):
            async def add_pool(self, pool_id: str, **_: object) -> None:
                raise RuntimeError("trader ws down")

        traders = _FailingTrader(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=None,
            unique_trader_collector=traders,
        )
        ctx = CycleContext(pools_monitored=[_pool("P1")])
        await stage.process(ctx)

        assert "P1" not in stage._trader_pools

    @pytest.mark.asyncio
    async def test_traders_capacity_failure_logs_error_and_does_not_track(
        self, mock_app_config, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Unique trader capacity failures are loud and leave the pool retryable."""

        class _CapacityFailingTrader(_TraderStub):
            async def add_pool(self, pool_id: str, **_: object) -> None:
                raise PoolLogMuxShardCapacityError(
                    "PoolLogMux shard capacity exhausted"
                )

        traders = _CapacityFailingTrader(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=None,
            unique_trader_collector=traders,
        )

        with caplog.at_level("ERROR"):
            await stage.process(CycleContext(pools_monitored=[_pool("P1")]))

        assert "P1" not in stage._trader_pools
        assert "unique_traders add_pool capacity_exhausted pid=P1" in caplog.text

    @pytest.mark.asyncio
    async def test_traders_remove_failure_keeps_tracked(self, mock_app_config) -> None:
        """When unique_trader_collector.remove_pool raises, pool stays tracked."""

        class _FailingRemoveTrader(_TraderStub):
            async def remove_pool(self, pool_id: str) -> None:
                raise RuntimeError("remove failed")

        traders = _FailingRemoveTrader(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=None,
            unique_trader_collector=traders,
        )
        ctx = CycleContext(pools_monitored=[_pool("P1")])
        await stage.process(ctx)
        assert "P1" in stage._trader_pools

        ctx2 = CycleContext(pools_monitored=[])
        await stage.process(ctx2)
        assert "P1" in stage._trader_pools

    @pytest.mark.asyncio
    async def test_volume_skips_pool_with_empty_mints(self, mock_app_config) -> None:
        """Pools with blank base/quote mints are skipped during volume subscription."""
        vol = _VolumeStub(added=[], removed=[])
        pool_no_mints = PoolRecord(
            pool_address="P_NO_MINTS",
            program_id="PROG",
            token1_address="",
            token1_account="V1",
            token2_address="",
            token2_account="V2",
            status="ACTIVE",
            is_reference_pool=False,
        )
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=vol,
            unique_trader_collector=None,
        )
        ctx = CycleContext(pools_monitored=[pool_no_mints])
        await stage.process(ctx)

        assert vol.added == []
        assert "P_NO_MINTS" not in stage._volume_pools

    @pytest.mark.asyncio
    async def test_adds_and_removes_pools_incrementally(self, mock_app_config) -> None:
        mock_app_config.SIDE_COLLECTOR_SYNC_ADD_CAP = 1
        mock_app_config.SIDE_COLLECTOR_SYNC_REMOVE_CAP = 10
        mock_app_config.SIDE_COLLECTOR_SYNC_CONCURRENCY = 5

        tx = _TxStub(added=[], removed=[])
        vol = _VolumeStub(added=[], removed=[])
        traders = _TraderStub(added=[], removed=[])

        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=tx,
            volume_collector=vol,
            unique_trader_collector=traders,
        )

        ctx = CycleContext(pools_monitored=[_pool("P1"), _pool("P2")])

        # First cycle: add cap=1, so only one pool is subscribed.
        await stage.process(ctx)
        assert tx.added == ["P1"]
        assert vol.added == [
            ("P1", "BASE", "QUOTE", "BASE_VAULT", "QUOTE_VAULT", "PROG")
        ]
        assert traders.added == ["P1"]

        # Second cycle: remaining pool gets subscribed.
        await stage.process(ctx)
        assert tx.added == ["P1", "P2"]
        assert ("P2", "BASE", "QUOTE", "BASE_VAULT", "QUOTE_VAULT", "PROG") in vol.added
        assert traders.added.count("P1") == 2
        assert traders.added.count("P2") == 1

        # Remove P1: stage unsubscribes.
        ctx2 = CycleContext(pools_monitored=[_pool("P2")])
        await stage.process(ctx2)
        assert "P1" in tx.removed
        assert "P1" in vol.removed
        assert "P1" in traders.removed

    @pytest.mark.asyncio
    async def test_volume_refreshes_metadata_for_tracked_pool(
        self, mock_app_config
    ) -> None:
        """Existing volume subscriptions should refresh vault/program metadata."""
        vol = _VolumeStub(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=vol,
            unique_trader_collector=None,
        )

        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))
        refreshed = PoolRecord(
            pool_address="P1",
            program_id="PROG2",
            token1_address="BASE",
            token1_account="BASE_VAULT2",
            token2_address="QUOTE",
            token2_account="QUOTE_VAULT2",
            status="ACTIVE",
            is_reference_pool=False,
        )
        await stage.process(CycleContext(pools_monitored=[refreshed]))

        assert vol.added[-1] == (
            "P1",
            "BASE",
            "QUOTE",
            "BASE_VAULT2",
            "QUOTE_VAULT2",
            "PROG2",
        )

    @pytest.mark.asyncio
    async def test_unhealthy_volume_collector_restarts_and_resubscribes_tracked_pool(
        self, mock_app_config
    ) -> None:
        """A dead volume processor clears stage tracking so add_pool resubscribes."""

        class _RestartingVolume(_VolumeStub):
            def __init__(self) -> None:
                super().__init__(added=[], removed=[])
                self.started = 0
                self.stopped = 0
                self.unhealthy = False

            def get_health(self, *, max_queue_size=None):  # noqa: ANN001
                return {
                    "is_healthy": not self.unhealthy,
                    "reason": "processor_stopped" if self.unhealthy else "ok",
                    "max_queue_size": max_queue_size,
                }

            async def stop(self) -> None:
                self.stopped += 1
                self.unhealthy = False

            async def start(self) -> None:
                self.started += 1

        vol = _RestartingVolume()
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=vol,
            unique_trader_collector=None,
        )

        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))
        vol.unhealthy = True
        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))

        assert vol.stopped == 1
        assert vol.started == 1
        assert (
            vol.added.count(
                ("P1", "BASE", "QUOTE", "BASE_VAULT", "QUOTE_VAULT", "PROG")
            )
            == 2
        )

    @pytest.mark.asyncio
    async def test_failed_volume_restart_keeps_stage_tracking(
        self, mock_app_config
    ) -> None:
        """A failed restart must not clear tracked pools as if resubscribe happened."""

        class _FailingRestartVolume(_VolumeStub):
            def __init__(self) -> None:
                super().__init__(added=[], removed=[])
                self.unhealthy = False

            def get_health(self, *, max_queue_size=None):  # noqa: ANN001
                return {
                    "is_healthy": not self.unhealthy,
                    "reason": "processor_stopped" if self.unhealthy else "ok",
                    "max_queue_size": max_queue_size,
                }

            async def stop(self) -> None:
                self.unhealthy = False

            async def start(self) -> None:
                raise RuntimeError("start failed")

        vol = _FailingRestartVolume()
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=vol,
            unique_trader_collector=None,
        )

        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))
        vol.unhealthy = True
        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))

        assert (
            vol.added.count(
                ("P1", "BASE", "QUOTE", "BASE_VAULT", "QUOTE_VAULT", "PROG")
            )
            == 1
        )

    @pytest.mark.asyncio
    async def test_unhealthy_trader_collector_restarts_and_resubscribes_tracked_pool(
        self, mock_app_config
    ) -> None:
        """A dead unique-trader processor clears stage tracking for resubscribe."""

        class _RestartingTrader(_TraderStub):
            def __init__(self) -> None:
                super().__init__(added=[], removed=[])
                self.started = 0
                self.stopped = 0
                self.unhealthy = False

            def get_health(self, *, max_queue_size=None):  # noqa: ANN001
                return {
                    "is_healthy": not self.unhealthy,
                    "reason": "processor_stopped" if self.unhealthy else "ok",
                    "max_queue_size": max_queue_size,
                }

            async def stop(self) -> None:
                self.stopped += 1
                self.unhealthy = False

            async def start(self) -> None:
                self.started += 1

        traders = _RestartingTrader()
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=None,
            unique_trader_collector=traders,
        )

        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))
        traders.unhealthy = True
        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))

        assert traders.stopped == 1
        assert traders.started == 1
        assert traders.added == ["P1", "P1"]

    @pytest.mark.asyncio
    async def test_traders_refresh_existing_tracked_pool(self, mock_app_config) -> None:
        """Existing trader subscriptions should retry add_pool for healing metadata."""
        traders = _TraderStub(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=None,
            unique_trader_collector=traders,
        )

        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))
        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))

        assert traders.added == ["P1", "P1"]

    @pytest.mark.asyncio
    async def test_traders_refresh_metadata_for_tracked_pool(
        self, mock_app_config
    ) -> None:
        """Existing trader subscriptions should receive refreshed pool metadata."""

        @dataclass
        class _TraderMetadataStub:
            added: list[
                tuple[str, str | None, str | None, str | None, str | None, str | None]
            ]
            removed: list[str]

            async def add_pool(
                self,
                pool_id: str,
                *,
                base_mint: str | None = None,
                quote_mint: str | None = None,
                base_vault: str | None = None,
                quote_vault: str | None = None,
                program_id: str | None = None,
            ) -> None:
                self.added.append(
                    (
                        pool_id,
                        base_mint,
                        quote_mint,
                        base_vault,
                        quote_vault,
                        program_id,
                    )
                )

            async def remove_pool(self, pool_id: str) -> None:
                self.removed.append(pool_id)

        traders = _TraderMetadataStub(added=[], removed=[])
        stage = SideCollectorSyncStage(
            mock_app_config,
            tx_counter=_TxStub(added=[], removed=[]),
            volume_collector=None,
            unique_trader_collector=traders,
        )

        await stage.process(CycleContext(pools_monitored=[_pool("P1")]))
        refreshed = PoolRecord(
            pool_address="P1",
            program_id="PROG2",
            token1_address="BASE2",
            token1_account="BASE_VAULT2",
            token2_address="QUOTE2",
            token2_account="QUOTE_VAULT2",
            status="ACTIVE",
            is_reference_pool=False,
        )
        await stage.process(CycleContext(pools_monitored=[refreshed]))

        assert traders.added[-1] == (
            "P1",
            "BASE2",
            "QUOTE2",
            "BASE_VAULT2",
            "QUOTE_VAULT2",
            "PROG2",
        )
