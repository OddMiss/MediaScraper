"""Local file naming and streaming helpers shared by all source plugins."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

LOGGER = logging.getLogger(__name__)

INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
DOWNLOAD_RETRY_ATTEMPTS = 4
DOWNLOAD_RETRY_DELAY_SECONDS = 2


def safe_stem(title: str) -> str:
    title = INVALID_FILENAME.sub("_", title).strip(" .")
    if not title or title.upper() in RESERVED:
        title = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S")
    return title[:180]


def available_path(destination: Path, title: str, extension: str) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    extension = extension if extension.startswith(".") else f".{extension}"
    stem = safe_stem(title)
    target = destination / f"{stem}{extension}"
    number = 1
    while target.exists():
        target = destination / f"{stem}_{number}{extension}"
        number += 1
    return target


def stream_to_file(
    url: str, target: Path, headers: dict[str, str] | None = None
) -> None:
    """Save a CDN URL, resuming a retained partial file after a transient drop."""
    partial = target.with_name(f"{target.name}.part")
    LOGGER.info("Download started target=%s", target.name)
    request_headers = {"User-Agent": "Mozilla/5.0"}
    if headers:
        request_headers.update(headers)

    for attempt in range(1, DOWNLOAD_RETRY_ATTEMPTS + 1):
        offset = partial.stat().st_size if partial.exists() else 0
        attempt_headers = request_headers.copy()
        if offset:
            attempt_headers["Range"] = f"bytes={offset}-"
        try:
            with requests.get(
                url,
                stream=True,
                timeout=(15, 300),
                headers=attempt_headers,
            ) as response:
                # A server can return 416 when the previous connection wrote
                # the complete file just before it broke. Preserve that work
                # only when its reported total exactly matches the part file.
                if offset and response.status_code == 416:
                    total = _range_total(response.headers.get("content-range"))
                    if total == offset:
                        partial.replace(target)
                        LOGGER.info("Download completed target=%s bytes=%d", target.name, offset)
                        return
                    partial.unlink(missing_ok=True)
                    raise requests.exceptions.ChunkedEncodingError(
                        "Server rejected the stale download range."
                    )
                response.raise_for_status()
                resumed = offset > 0 and response.status_code == 206
                if offset and not resumed:
                    # The CDN does not support Range for this URL. Restart the
                    # file safely instead of appending duplicate bytes.
                    LOGGER.warning(
                        "Download server ignored resume range target=%s offset=%d; restarting file.",
                        target.name,
                        offset,
                    )
                    offset = 0
                content_length = _content_length(response.headers.get("content-length"))
                expected_size = offset + content_length if content_length is not None else None
                LOGGER.info(
                    "Download response target=%s status=%s content_length=%s resume_offset=%d",
                    target.name,
                    response.status_code,
                    response.headers.get("content-length", "unknown"),
                    offset,
                )
                with partial.open("ab" if resumed else "wb") as stream:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            stream.write(chunk)
                bytes_written = partial.stat().st_size
                if expected_size is not None and bytes_written != expected_size:
                    raise requests.exceptions.ChunkedEncodingError(
                        f"Expected {expected_size} bytes but received {bytes_written}."
                    )
            partial.replace(target)
            LOGGER.info("Download completed target=%s bytes=%d", target.name, target.stat().st_size)
            return
        except requests.RequestException as exc:
            bytes_written = partial.stat().st_size if partial.exists() else 0
            retryable = _retryable_download_error(exc)
            if attempt < DOWNLOAD_RETRY_ATTEMPTS and retryable:
                LOGGER.warning(
                    "Download interrupted target=%s attempt=%d/%d bytes_written=%d reason=%s; resuming in %s seconds.",
                    target.name,
                    attempt,
                    DOWNLOAD_RETRY_ATTEMPTS,
                    bytes_written,
                    exc.__class__.__name__,
                    DOWNLOAD_RETRY_DELAY_SECONDS,
                )
                time.sleep(DOWNLOAD_RETRY_DELAY_SECONDS * attempt)
                continue
            # Retain a partial file after exhausting transient retries. The
            # caller may restart in a fresh worker later, and the CDN's Range
            # support lets that process continue instead of discarding hours
            # of progress. Invalid/forbidden responses still remove it.
            retained = retryable and partial.exists()
            if not retained:
                partial.unlink(missing_ok=True)
            LOGGER.warning(
                "Download failed target=%s attempts=%d bytes_written=%d reason=%s partial_retained=%s",
                target.name,
                attempt,
                bytes_written,
                exc.__class__.__name__,
                retained,
            )
            raise
        except OSError as exc:
            partial.unlink(missing_ok=True)
            LOGGER.error("Download failed locally target=%s reason=%s", target.name, exc)
            raise


def _content_length(value: str | None) -> int | None:
    try:
        length = int(value) if value is not None else None
    except ValueError:
        return None
    return length if length is not None and length >= 0 else None


def _range_total(value: str | None) -> int | None:
    if not value or "/" not in value:
        return None
    return _content_length(value.rsplit("/", 1)[1])


def _retryable_download_error(exc: requests.RequestException) -> bool:
    if isinstance(
        exc,
        (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
            requests.exceptions.ChunkedEncodingError,
        ),
    ):
        return True
    if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None:
        return 500 <= exc.response.status_code < 600
    return False
