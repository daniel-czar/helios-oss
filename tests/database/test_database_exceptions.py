"""Unit tests for `helios.database.exceptions`."""

from __future__ import annotations

from helios.database.exceptions import (
    APIRateLimitError,
    APIResponseError,
    APISchemaValidationError,
    DBConnectionError,
    QueryError,
    SolscanAPIError,
)


def test_solscan_api_error_str_includes_fields() -> None:
    """`SolscanAPIError.__str__` includes status code, endpoint, and message."""
    err = SolscanAPIError("boom", status_code=500, endpoint="/v1/test")
    s = str(err)
    assert "SolscanAPIError" in s
    assert "status_code=500" in s
    assert "endpoint='/v1/test'" in s
    assert "message='boom'" in s


def test_solscan_api_error_subclasses_preserve_type() -> None:
    """Concrete subclasses are distinct types for call-site handling."""
    assert isinstance(APIRateLimitError("x"), SolscanAPIError)
    assert isinstance(APIResponseError("x"), SolscanAPIError)


def test_api_schema_validation_error_str_includes_excerpt_when_present() -> None:
    """Schema validation errors include excerpt only when provided."""
    err = APISchemaValidationError(
        "invalid",
        status_code=200,
        endpoint="/v1/schema",
        validation_error={"field": "bad"},
        response_excerpt="{'oops': 1}",
    )
    s = str(err)
    assert "APISchemaValidationError" in s
    assert "status_code=200" in s
    assert "endpoint='/v1/schema'" in s
    assert "message='invalid'" in s
    assert "response_excerpt='{'oops': 1}'" in s

    err2 = APISchemaValidationError("invalid", status_code=200, endpoint="/v1/schema")
    s2 = str(err2)
    assert "response_excerpt=" not in s2


def test_database_exception_hierarchy_is_consistent() -> None:
    """Database errors inherit from `Exception` and remain catchable by base types."""
    assert isinstance(DBConnectionError("x"), Exception)
    assert isinstance(QueryError("x"), Exception)
