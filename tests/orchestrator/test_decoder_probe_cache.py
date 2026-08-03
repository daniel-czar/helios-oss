"""Test decoder probe cache TTL behavior."""

from unittest.mock import patch

from helios.orchestrator.state.decoder_probe_cache import DecoderProbeCache


def test_probe_cache_should_probe_logic():
    """Test the should_probe decision logic."""
    cache = DecoderProbeCache(ttl_seconds=60, max_size=100)

    # No entry: should probe
    assert cache.should_probe("pool1") is True

    # Mark as unsupported: should not probe within TTL
    cache.mark_unsupported("pool1")
    assert cache.should_probe("pool1") is False

    # Mark as supported: should probe (supported entries don't suppress)
    cache.mark_supported("pool2")
    assert cache.should_probe("pool2") is True


def test_probe_cache_ttl_expiration():
    """Test that UNSUPPORTED entries expire after TTL."""
    with patch("time.time") as mock_time:
        base_time = 1000000.0
        mock_time.return_value = base_time

        cache = DecoderProbeCache(ttl_seconds=60, max_size=100)

        # Mark as unsupported
        cache.mark_unsupported("pool1")
        assert cache.should_probe("pool1") is False

        # Still within TTL (30 seconds later)
        mock_time.return_value = base_time + 30
        assert cache.should_probe("pool1") is False

        # After TTL expires (61 seconds later)
        mock_time.return_value = base_time + 61
        assert cache.should_probe("pool1") is True


def test_probe_cache_zero_ttl_always_probes():
    """Test that TTL=0 means always probe."""
    cache = DecoderProbeCache(ttl_seconds=0, max_size=100)

    cache.mark_unsupported("pool1")
    # Even after marking unsupported, should still probe with TTL=0
    assert cache.should_probe("pool1") is True


def test_probe_cache_size_limit_eviction():
    """Test FIFO eviction when cache is full."""
    cache = DecoderProbeCache(ttl_seconds=60, max_size=3)

    # Fill cache to capacity
    cache.mark_unsupported("pool1")
    cache.mark_unsupported("pool2")
    cache.mark_unsupported("pool3")

    # All should be cached
    assert cache.should_probe("pool1") is False
    assert cache.should_probe("pool2") is False
    assert cache.should_probe("pool3") is False

    # Add a new entry, should evict pool1 (first inserted - FIFO)
    cache.mark_unsupported("pool4")

    # pool2, pool3, pool4 should be cached
    assert cache.should_probe("pool2") is False
    assert cache.should_probe("pool3") is False
    assert cache.should_probe("pool4") is False
    # pool1 was evicted (FIFO)
    assert cache.should_probe("pool1") is True


def test_probe_cache_supported_vs_unsupported():
    """Test different handling of SUPPORTED vs UNSUPPORTED entries."""
    cache = DecoderProbeCache(ttl_seconds=60, max_size=100)

    # UNSUPPORTED suppresses probing
    cache.mark_unsupported("unsupported_pool")
    assert cache.should_probe("unsupported_pool") is False

    # SUPPORTED allows probing (doesn't suppress)
    cache.mark_supported("supported_pool")
    assert cache.should_probe("supported_pool") is True

    # Switching from UNSUPPORTED to SUPPORTED
    cache.mark_unsupported("changing_pool")
    assert cache.should_probe("changing_pool") is False
    cache.mark_supported("changing_pool")
    assert cache.should_probe("changing_pool") is True


def test_probe_cache_get_status_and_purge_expired_only_removes_unsupported():
    """get_status returns current status; purge_expired removes only expired UNSUPPORTED entries."""
    with patch("time.time") as mock_time:
        t0 = 1_000_000.0
        mock_time.return_value = t0
        cache = DecoderProbeCache(ttl_seconds=10, max_size=10)

        cache.mark_supported("supported_pool")
        cache.mark_unsupported("unsupported_pool")

        assert cache.get_status("supported_pool") == "SUPPORTED"
        assert cache.get_status("unsupported_pool") == "UNSUPPORTED"
        assert cache.get_status("missing") is None

        # Nothing expired yet
        mock_time.return_value = t0 + 5
        assert cache.purge_expired() == 0
        assert cache.get_status("unsupported_pool") == "UNSUPPORTED"

        # UNSUPPORTED expires after TTL; SUPPORTED remains
        mock_time.return_value = t0 + 11
        assert cache.purge_expired() == 1
        assert cache.get_status("unsupported_pool") is None
        assert cache.get_status("supported_pool") == "SUPPORTED"


def test_probe_cache_update_overwrite_does_not_evict():
    """Updating an existing key does not evict other keys even when at max size."""
    cache = DecoderProbeCache(ttl_seconds=60, max_size=2)
    cache.mark_unsupported("pool1")
    cache.mark_unsupported("pool2")

    # Overwrite existing key (should not evict pool2)
    cache.mark_supported("pool1")
    assert cache.get_status("pool1") == "SUPPORTED"
    assert cache.get_status("pool2") == "UNSUPPORTED"


def test_probe_cache_purge_expired_noop_when_disabled_or_empty():
    """purge_expired returns 0 when TTL <= 0 or cache is empty."""
    cache = DecoderProbeCache(ttl_seconds=0, max_size=10)
    assert cache.purge_expired() == 0

    cache2 = DecoderProbeCache(ttl_seconds=10, max_size=10)
    assert cache2.purge_expired() == 0
