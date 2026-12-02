"""Bilibili source plugin with public API and web-service fallbacks."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from urllib.parse import urlparse

import requests

from bilibili_client import Bili23Client, BilibiliError, ParseDockClient, TapSaveClient
from media_types import DownloadedMedia, MediaKind, SourceError, TransientSourceError
from storage import available_path, safe_stem, stream_to_file

LOGGER = logging.getLogger(__name__)


class BilibiliSource:
    name = "bilibili"
    hosts = {"bilibili.com", "bilibili.tv", "b23.tv"}

    def matches(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == domain or host.endswith(f".{domain}") for domain in self.hosts)

    def download(
        self, url: str, destination: Path, title_hint: str | None = None
    ) -> list[DownloadedMedia]:
        if not self.matches(url):
            raise SourceError("仅支持 B站、b23.tv 或 bilibili.tv 链接。")
        LOGGER.info("Bilibili source download started")
        errors: list[str] = []
        # Construct a fallback only after the previous provider has actually
        # failed.  Besides avoiding needless network state, this keeps the
        # normal B站 flow entirely independent of third-party availability.
        clients = [Bili23Client, ParseDockClient]
        tap_save_key = os.getenv("TAPSAVE_API_KEY", "").strip()
        if tap_save_key:
            clients.append(lambda: TapSaveClient(tap_save_key))

        for create_client in clients:
            client = create_client()
            try:
                video = client.parse(url)
                title = video.title or (title_hint or "")
                target = available_path(destination, title or safe_stem(""), ".mp4")
                stream_to_file(video.url, target, headers=getattr(video, "request_headers", None))
                LOGGER.info(
                    "Bilibili source download completed provider=%s target=%s",
                    video.provider,
                    target.name,
                )
                return [
                    DownloadedMedia(
                        MediaKind.VIDEO,
                        target,
                        title,
                        url,
                        video.provider,
                        video.provider_notice,
                    )
                ]
            except BilibiliError as exc:
                reason = str(exc)
            except requests.RequestException as exc:
                reason = f"媒体文件请求失败：{exc.__class__.__name__}"
                if _retryable_media_error(exc):
                    # The official CDN supplied a playable file but the
                    # connection dropped. Do not waste the preserved .part
                    # file by falling through to a third-party resolver; a
                    # fresh worker can resume this same file with Range.
                    raise TransientSourceError(f"B站媒体连接暂时中断：{reason}") from exc
            except OSError as exc:
                reason = f"本地保存失败：{exc}"
            provider = getattr(client, "PROVIDER", client.__class__.__name__)
            LOGGER.warning("Bilibili provider failed provider=%s reason=%s", provider, reason)
            errors.append(reason)
        detail = "；".join(dict.fromkeys(errors))
        if not tap_save_key:
            detail += "；TapSave 备用源未配置。"
        if any(_is_transient_reason(reason) for reason in errors):
            raise TransientSourceError(f"B站服务暂时不可用：{detail}")
        raise SourceError(f"B站视频下载失败：{detail}")


def _retryable_media_error(exc: requests.RequestException) -> bool:
    return isinstance(
        exc,
        (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
            requests.exceptions.ChunkedEncodingError,
        ),
    ) or (
        isinstance(exc, requests.exceptions.HTTPError)
        and exc.response is not None
        and 500 <= exc.response.status_code < 600
    )


def _is_transient_reason(reason: str) -> bool:
    lowered = reason.lower()
    return any(
        marker in lowered
        for marker in (
            "proxyerror",
            "connection",
            "timed out",
            "timeout",
            "503",
            "502",
            "504",
            "请求失败",
        )
    )
