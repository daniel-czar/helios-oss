import csv
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from helios.collectors.token_age_verifier import TokenAgeVerifier, TokenAge


class _DB(SimpleNamespace):
    def get_cached_token_age(self, mint):  # noqa: D401
        return None


class _RPC(SimpleNamespace):
    async def call(self, method, params):  # noqa: D401
        return None


@pytest.mark.asyncio
async def test_token_age_classify_fresh_using_csv_evidence(monkeypatch):
    # Use the CSV evidence to derive earliest_time_iso; pin time.time near that to assert 'FRESH'
    p = Path(
        "dev/api_captures/rpc_evidence/token_age_FeR8VBqNRSUD5NtXAj2n3j1dAHkZHfyDktKuLXD4pump_pl500_pg3_2025-11-16.csv"
    )
    if not p.exists():
        pytest.skip("captured RPC evidence not distributed with this repository")
    rows = list(csv.DictReader(p.read_text().splitlines()))
    assert rows
    row = rows[0]
    iso = row["earliest_time_iso"]
    epoch = int(datetime.fromisoformat(iso).timestamp())

    # Pin 'now' close to earliest_time to force FRESH with default 7-day threshold
    fake_now = epoch + int(0.5 * 86400)  # within 1 day
    monkeypatch.setattr("time.time", lambda: float(fake_now))

    v = TokenAgeVerifier(_RPC(), _DB(), SimpleNamespace(TOKEN_AGE_THRESHOLD_DAYS=7))
    res = v._classify_from_epoch(epoch)
    assert res.classification == TokenAge.FRESH
