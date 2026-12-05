"""Safe parsing for identifiers supplied by API clients.

FastAPI validates ``UUID`` path parameters automatically, but several request
fields (body, multipart form, query string) are strings for frontend
compatibility. Calling ``uuid.UUID`` on those without a guard raised
``ValueError`` and surfaced as an opaque 500. This helper converts malformed
input into the same 422 envelope that pydantic validation produces.
"""

from __future__ import annotations

import uuid

from app.core.exceptions import AppError


def parse_uuid(value: str | uuid.UUID | None, *, field: str = "id") -> uuid.UUID:
    """Return ``value`` as a UUID or raise a 422 ``VALIDATION_ERROR``."""
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value).strip())
    except (AttributeError, TypeError, ValueError):
        raise AppError(
            "VALIDATION_ERROR",
            f"'{field}' must be a valid UUID.",
            status_code=422,
        ) from None


def parse_uuid_or_none(
    value: str | uuid.UUID | None, *, field: str = "id"
) -> uuid.UUID | None:
    """Like :func:`parse_uuid`, but empty/omitted values stay ``None``."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return parse_uuid(value, field=field)


__all__ = ["parse_uuid", "parse_uuid_or_none"]
