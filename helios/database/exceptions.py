# helios/database/exceptions.py
"""Database exceptions for Project Helios.

Shared across all database and client modules.
"""

from typing import Optional, Any


class SolscanAPIError(Exception):
    """
    Base class for Solscan API related errors.

    Attributes:
        message (str): The error message.
        status_code (Optional[int]): The HTTP status code, if applicable.
        endpoint (Optional[str]): The API endpoint that caused the error.
    """

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        endpoint: Optional[str] = None,
    ):
        """Initialize API error with message, status code, and endpoint information."""
        super().__init__(message)
        self.status_code = status_code
        self.endpoint = endpoint
        self.message = message

    def __str__(self) -> str:
        """Return formatted string representation of the API error."""
        return (
            f"{self.__class__.__name__}(status_code={self.status_code}, "
            f"endpoint='{self.endpoint}', message='{self.message}')"
        )


class APIRateLimitError(SolscanAPIError):
    """Exception for HTTP 429 rate limit errors."""

    pass


class APIResponseError(SolscanAPIError):
    """Exception for non-2xx responses or unexpected JSON structure."""

    pass


class APISchemaValidationError(SolscanAPIError):
    """
    Exception raised when an API response fails schema validation.
    """

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        endpoint: Optional[str] = None,
        validation_error: Optional[Any] = None,
        response_excerpt: Optional[str] = None,
    ):
        """Initialize schema validation error with validation details and response excerpt."""
        super().__init__(message, status_code, endpoint)
        self.validation_error = validation_error
        self.response_excerpt = response_excerpt

    def __str__(self) -> str:
        """Return formatted string representation including response excerpt."""
        excerpt_str = (
            f", response_excerpt='{self.response_excerpt}'"
            if self.response_excerpt
            else ""
        )
        return (
            f"{self.__class__.__name__}(status_code={self.status_code}, "
            f"endpoint='{self.endpoint}', message='{self.message}'{excerpt_str})"
        )


class DatabaseError(Exception):
    """Base class for database-related errors."""

    pass


class DBConnectionError(DatabaseError):
    """Exception for database connection failures."""

    pass


class QueryError(DatabaseError):
    """Exception for database query execution failures."""

    pass
