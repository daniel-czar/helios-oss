"""End-to-end test for the repository's offline measurement walkthrough."""

from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import offline_measurement_walkthrough as walkthrough


REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_PATH = (
    REPO_ROOT / "examples" / "offline_measurement" / "expected_measurement.json"
)


def test_offline_measurement_walkthrough_matches_expected_output() -> None:
    """The one-command demo should remain deterministic and self-contained."""

    subprocess_env = os.environ.copy()
    subprocess_env.pop("DATABASE_URL", None)
    subprocess_env.pop("PYTHONPATH", None)
    completed = subprocess.run(
        [sys.executable, "-S", "-m", "scripts.offline_measurement_walkthrough"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        env=subprocess_env,
        text=True,
        timeout=30,
    )
    actual: object = json.loads(completed.stdout)
    expected: object = json.loads(EXPECTED_PATH.read_text(encoding="utf-8"))

    assert completed.stderr == ""
    assert actual == expected


@pytest.mark.parametrize(
    ("field_name", "replacement", "message"),
    [
        ("signature", "different-signature", "signature mismatch"),
        ("slot", 1, "slot mismatch"),
        ("block_time_utc", "2025-09-11T12:32:29Z", "block-time mismatch"),
    ],
)
def test_fixture_identity_must_match_manifest(
    field_name: str,
    replacement: str | int,
    message: str,
) -> None:
    """Core provenance fields must agree with the fingerprinted payload."""

    manifest = walkthrough._load_manifest()
    altered_manifest = replace(manifest, **{field_name: replacement})

    with pytest.raises(ValueError, match=message):
        walkthrough._load_fixture(altered_manifest)


@pytest.mark.parametrize("match_count", [0, 2])
def test_decode_rejects_ambiguous_target_instruction_count_before_decoder(
    monkeypatch: pytest.MonkeyPatch,
    match_count: int,
) -> None:
    """Transaction-level vault deltas require exactly one target instruction."""

    manifest = walkthrough._load_manifest()
    payload = walkthrough._load_fixture(manifest)
    monkeypatch.setattr(
        walkthrough,
        "_target_instruction_match_count",
        lambda _payload, *, pool_id: match_count,
    )

    class UnexpectedDecoder:
        """Fail if ambiguity reaches the pool decoder."""

        def __init__(self, **kwargs: object) -> None:
            raise AssertionError(f"decoder must not be constructed: {kwargs}")

    monkeypatch.setattr(walkthrough, "RaydiumV4SwapDecoder", UnexpectedDecoder)

    with pytest.raises(ValueError, match=f"found {match_count}"):
        walkthrough._decode_swap(payload, context=manifest.pool_context)
