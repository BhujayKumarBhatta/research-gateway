"""One-off IEEE reads, isolated from evidence, exports and search history."""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import Any

import httpx

from research_gateway.operations.logging import SafeRequestTargetFilter
from research_gateway.sources.base import ProviderError, SourceAdapter
from research_gateway.sources.ieee_xplore import IeeeXploreAdapter


async def read_article(
    source: SourceAdapter,
    article_number: str,
    *,
    check_only: bool = True,
    offset: int = 0,
    limit: int = 16000,
    local_copy: Path | None = None,
) -> dict[str, Any]:
    """Check actual access by reading one body. File output is CLI-only."""
    if not isinstance(source, IeeeXploreAdapter):
        raise ValueError("The configured source is not IEEE Xplore.")
    if offset < 0 or not 1 <= limit <= 32000:
        raise ValueError("Use a nonnegative offset and a limit of 1 to 32000 characters.")
    if local_copy is not None and check_only:
        raise ValueError("A check cannot write a file.")

    # The official API authenticates in the URL, including during stdio / CLI use.
    for name in ("httpx", "httpx._client"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, SafeRequestTargetFilter) for f in logger.filters):
            logger.addFilter(SafeRequestTargetFilter())

    result: dict[str, Any] = {"article_number": article_number, "stage": "metadata"}
    try:
        result.update(await source.article_metadata(article_number))
        result["url"] = f"https://ieeexplore.ieee.org/document/{article_number}/"
        result["stage"] = "full_text"
        text = await source.article_body(article_number, result["doi"])
    except ProviderError as exc:
        status = {403: "access_denied", 404: "unavailable"}.get(exc.status_code, exc.error_type)
        return {
            **result,
            "status": status,
            "http_status": exc.status_code,
            "detail": exc.safe_message,
        }
    except httpx.TimeoutException:
        return {**result, "status": "provider_timeout"}
    except httpx.HTTPError:
        return {**result, "status": "transport_error"}

    result.update(
        status="available", total_chars=len(text), sha256=hashlib.sha256(text.encode()).hexdigest()
    )
    if local_copy is not None:
        # Never overwrite a pre-existing path or follow a final symlink.
        fd = os.open(local_copy, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(text.encode())
        except OSError:
            local_copy.unlink(missing_ok=True)
            raise
    elif not check_only:
        end = offset + limit
        result.update(
            text=text[offset:end], offset=offset, next_offset=end if end < len(text) else None
        )
    return result
