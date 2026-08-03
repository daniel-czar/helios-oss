"""Unit tests for `helios.database.exceptions`."""

from __future__ import annotations

from helios.database.exceptions import (
    APIRateLimitError,
    APISchemaValidationError,
    APIResponseError,
    DBConnectionError,
    QueryError,
    SolscanAPIError,
)


def test_solscan_api_error_sets_attributes_and_formats_str() -> None:
    err = SolscanAPIError("boom", status_code=500, endpoint="/v1/pools")

    assert err.message == "boom"
    assert err.status_code == 500
    assert err.endpoint == "/v1/pools"

    s = str(err)
    assert "SolscanAPIError" in s
    assert "status_code=500" in s
    assert "endpoint='/v1/pools'" in s
    assert "message='boom'" in s


def test_solscan_api_error_subclasses_inherit_formatting() -> None:
    err = APIRateLimitError("slow down", status_code=429, endpoint="/v1/rate")
    assert isinstance(err, SolscanAPIError)
    assert "APIRateLimitError" in str(err)
    assert "status_code=429" in str(err)

    err2 = APIResponseError("bad json", status_code=502, endpoint="/v1/parse")
    assert isinstance(err2, SolscanAPIError)
    assert "APIResponseError" in str(err2)


def test_schema_validation_error_sets_details_and_includes_excerpt_when_present() -> (
    None
):
    err = APISchemaValidationError(
        "schema mismatch",
        status_code=400,
        endpoint="/v1/validate",
        validation_error={"field": "missing"},
        response_excerpt="{...}",
    )
    assert isinstance(err, SolscanAPIError)
    assert err.validation_error == {"field": "missing"}
    assert err.response_excerpt == "{...}"
    assert "response_excerpt='{...}'" in str(err)


def test_schema_validation_error_omits_excerpt_when_none() -> None:
    err = APISchemaValidationError(
        "schema mismatch",
        status_code=400,
        endpoint="/v1/validate",
        validation_error="oops",
        response_excerpt=None,
    )
    assert "response_excerpt" not in str(err)


def test_database_error_hierarchy_is_distinct() -> None:
    assert isinstance(DBConnectionError("no conn"), Exception)
    assert isinstance(QueryError("bad query"), Exception)
