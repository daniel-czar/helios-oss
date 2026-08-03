"""Test handling of unsupported AMM programs via probe cache."""

from helios.orchestrator.state.decoder_probe_cache import DecoderProbeCache


def test_unknown_program_cached_as_unsupported():
    """Test that probe cache properly handles unsupported programs."""
    cache = DecoderProbeCache(ttl_seconds=60, max_size=100)

    unknown_pool = "UnknownPool1111111111111111111111111111111"

    # Initially should probe
    assert cache.should_probe(unknown_pool) is True

    # Mark as unsupported (what happens when decoder fails)
    cache.mark_unsupported(unknown_pool)

    # Should not probe again within TTL
    assert cache.should_probe(unknown_pool) is False

    # Verify it's cached as unsupported
    assert unknown_pool in cache._cache
    assert cache._cache[unknown_pool]["status"] == "UNSUPPORTED"


def test_supported_program_not_suppressed():
    """Test that supported programs are not suppressed by probe cache."""
    cache = DecoderProbeCache(ttl_seconds=60, max_size=100)

    supported_pool = "SupportedPool11111111111111111111111111111"

    # Initially should probe
    assert cache.should_probe(supported_pool) is True

    # Mark as supported (what happens when decoder succeeds)
    cache.mark_supported(supported_pool)

    # Should still probe (supported entries don't suppress)
    assert cache.should_probe(supported_pool) is True

    # Verify it's cached as supported
    assert supported_pool in cache._cache
    assert cache._cache[supported_pool]["status"] == "SUPPORTED"


def test_transition_from_unsupported_to_supported():
    """Test that pools can transition from unsupported to supported."""
    cache = DecoderProbeCache(ttl_seconds=60, max_size=100)

    pool = "TransitionPool1111111111111111111111111111111"

    # Mark as unsupported first
    cache.mark_unsupported(pool)
    assert cache.should_probe(pool) is False
    assert cache._cache[pool]["status"] == "UNSUPPORTED"

    # Later mark as supported (e.g., after program upgrade)
    cache.mark_supported(pool)
    assert cache.should_probe(pool) is True
    assert cache._cache[pool]["status"] == "SUPPORTED"
