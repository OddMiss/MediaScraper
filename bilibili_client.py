"""Resolve public Bilibili pages to downloadable MP4 files.

The primary resolver follows the public playback flow used by Bili23-Downloader:
read the video's metadata, then request Bilibili's progressive (audio+video)
play URL.  When that flow is unavailable, ParseDock and an optionally configured
TapSave OpenAPI key are tried by :mod:`bilibili_source`.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests

LOGGER = logging.getLogger(__name__)

_BVID = re.compile(r"\b(BV[0-9A-Za-z]{10})\b", re.IGNORECASE)
_VIDEO_PAGE_URL = "https://www.bilibili.com/"


class BilibiliError(RuntimeError):
    """A Bilibili resolver did not return a usable progressive MP4."""


@dataclass(frozen=True)
class BilibiliVideo:
    title: str
    url: str
    provider: str
    provider_notice: str | None = None
    request_headers: dict[str, str] | None = None


class Bili23Client:
    """Minimal, dependency-free public Bilibili resolver.

    Bili23-Downloader uses the same official metadata/playback route, but it
    targets DASH tracks for its GUI and combines them with FFmpeg.  This bot
    intentionally requests Bilibili's progressive MP4 variant instead, because
    it already contains both video and audio and can be saved directly.
    """

    VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
    PLAY_URL = "https://api.bilibili.com/x/player/playurl"

    def __init__(self, timeout: tuple[int, int] = (15, 90)) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"
                ),
                "Referer": _VIDEO_PAGE_URL,
                "Origin": "https://www.bilibili.com",
            }
        )

    def parse(self, source_url: str) -> BilibiliVideo:
        bvid, final_url = self._resolve_bvid(source_url)
        view = self._api_json(self.VIEW_URL, {"bvid": bvid}, "作品信息")
        data = self._data(view, "作品信息")
        title = str(data.get("title") or "").strip()
        if not title:
            raise BilibiliError("B站作品没有返回标题。")
        cid = self._select_cid(data, final_url)

        # Logged-out visitors are often limited to a lower progressive stream.
        # Prefer the best one that Bilibili actually returns rather than fail
        # merely because a high quality level needs a logged-in cookie.
        errors: list[str] = []
        for quality in (80, 64, 32, 16):
            try:
                payload = self._api_json(
                    self.PLAY_URL,
                    {"bvid": bvid, "cid": cid, "qn": quality, "fnval": 0, "fnver": 0, "fourk": 1},
                    "播放地址",
                )
                result = self._data(payload, "播放地址")
                durl = result.get("durl")
                if not isinstance(durl, list) or len(durl) != 1:
                    raise BilibiliError("B站本次只提供了分段媒体，无法直接保存为单个 MP4。")
                stream_url = durl[0].get("url") if isinstance(durl[0], dict) else None
                if not isinstance(stream_url, str) or not stream_url.startswith(("https://", "http://")):
                    raise BilibiliError("B站播放地址格式无效。")
                actual_quality = result.get("quality")
                LOGGER.info(
                    "Bilibili official parse completed bvid=%s cid=%s requested_qn=%s actual_qn=%s",
                    bvid,
                    cid,
                    quality,
                    actual_quality,
                )
                return BilibiliVideo(
                    title,
                    stream_url,
                    "B站公开播放接口（Bili23 方案）",
                    request_headers={
                        "Referer": _VIDEO_PAGE_URL,
                        "Origin": "https://www.bilibili.com",
                        "User-Agent": self.session.headers["User-Agent"],
                    },
                )
            except BilibiliError as exc:
                errors.append(str(exc))
        raise BilibiliError("；".join(dict.fromkeys(errors)) or "B站没有返回可直接下载的 MP4。")

    def _resolve_bvid(self, source_url: str) -> tuple[str, str]:
        # Normal Bilibili URLs already include their canonical ID.  Avoid
        # opening the HTML page first: its anti-bot page may return 412 even
        # while the public metadata and playback endpoints are available.
        direct_match = _BVID.search(source_url)
        if direct_match:
            return direct_match.group(1), source_url
        try:
            response = self.session.get(source_url, timeout=self.timeout, allow_redirects=True)
            response.raise_for_status()
            final_url = response.url
        except requests.RequestException as exc:
            raise BilibiliError(f"无法打开 B站链接：{exc}") from exc
        for value in (final_url, source_url):
            match = _BVID.search(value)
            if match:
                return match.group(1), final_url
        raise BilibiliError("链接中未找到有效的 B站 BV 号。")

    def _api_json(self, url: str, params: dict[str, Any], label: str) -> dict[str, Any]:
        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise BilibiliError(f"B站{label}请求失败：{exc}") from exc
        except ValueError as exc:
            raise BilibiliError(f"B站{label}返回了非 JSON 数据。") from exc
        if not isinstance(payload, dict):
            raise BilibiliError(f"B站{label}结果格式异常。")
        if payload.get("code") != 0:
            message = str(payload.get("message") or payload.get("msg") or "未知错误")
            raise BilibiliError(f"B站{label}失败：{message}")
        return payload

    @staticmethod
    def _data(payload: dict[str, Any], label: str) -> dict[str, Any]:
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BilibiliError(f"B站{label}缺少数据。")
        return data

    @staticmethod
    def _select_cid(data: dict[str, Any], source_url: str) -> int:
        pages = data.get("pages")
        parsed = urlparse(source_url)
        page_number = parse_qs(parsed.query).get("p", ["1"])[0]
        try:
            index = max(1, int(page_number)) - 1
        except ValueError:
            index = 0
        if isinstance(pages, list) and index < len(pages) and isinstance(pages[index], dict):
            cid = pages[index].get("cid")
        else:
            cid = data.get("cid")
        try:
            cid_number = int(cid)
        except (TypeError, ValueError) as exc:
            raise BilibiliError("B站作品没有返回可播放的分 P。") from exc
        if cid_number <= 0:
            raise BilibiliError("B站作品没有返回可播放的分 P。")
        return cid_number


class ParseDockClient:
    """Use ParseDock's public browser job API as a no-key fallback."""

    API_URL = "https://api.parsedock.kitt.tools/v1/jobs"
    PROVIDER = "ParseDock"

    def __init__(self, timeout: tuple[int, int] = (15, 90), poll_seconds: float = 1.0) -> None:
        self.timeout = timeout
        self.poll_seconds = poll_seconds
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0",
                "Origin": "https://parsedock.kitt.tools",
                "Referer": "https://parsedock.kitt.tools/bilibili",
            }
        )

    def parse(self, source_url: str) -> BilibiliVideo:
        body = {
            "url": source_url,
            "action": "resolve",
            "preset": "metadata_only",
            "playlist": {"enabled": False, "max_items": 1, "items": []},
        }
        try:
            created = self.session.post(
                self.API_URL,
                json=body,
                headers={"Idempotency-Key": str(uuid.uuid4())},
                timeout=self.timeout,
            )
            created.raise_for_status()
            job = created.json()
        except requests.RequestException as exc:
            raise BilibiliError(f"ParseDock 请求失败：{exc}") from exc
        except ValueError as exc:
            raise BilibiliError("ParseDock 返回了非 JSON 结果。") from exc
        if not isinstance(job, dict):
            raise BilibiliError("ParseDock 创建任务结果格式异常。")
        job_id = job.get("job_id")
        job_token = job.get("job_token")
        if not isinstance(job_id, str) or not isinstance(job_token, str):
            raise BilibiliError("ParseDock 没有返回可查询的任务。")

        deadline = time.monotonic() + self.timeout[1]
        payload: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            try:
                response = self.session.get(
                    f"{self.API_URL}/{job_id}",
                    headers={"Authorization": f"Bearer {job_token}"},
                    timeout=self.timeout,
                )
                response.raise_for_status()
                candidate = response.json()
            except requests.RequestException as exc:
                raise BilibiliError(f"ParseDock 查询失败：{exc}") from exc
            except ValueError as exc:
                raise BilibiliError("ParseDock 查询返回了非 JSON 结果。") from exc
            if not isinstance(candidate, dict):
                raise BilibiliError("ParseDock 查询结果格式异常。")
            status = candidate.get("status")
            if status == "succeeded":
                payload = candidate
                break
            if status in {"failed", "cancelled", "expired"}:
                message = str(candidate.get("error") or candidate.get("error_code") or "任务失败")
                raise BilibiliError(f"ParseDock 解析失败：{message}")
            time.sleep(self.poll_seconds)
        if payload is None:
            raise BilibiliError("ParseDock 解析超时。")
        return self._video(payload)

    @staticmethod
    def _video(payload: dict[str, Any]) -> BilibiliVideo:
        result = payload.get("result")
        if not isinstance(result, dict):
            raise BilibiliError("ParseDock 没有返回媒体结果。")
        title = str(result.get("title") or "").strip()
        formats = result.get("formats")
        if not isinstance(formats, list):
            raise BilibiliError("ParseDock 没有返回可下载格式。")
        candidates: list[tuple[tuple[int, int], str]] = []
        for item in formats:
            if not isinstance(item, dict):
                continue
            stream_url = item.get("source_url")
            if (
                item.get("delivery_type") != "direct"
                or item.get("track_type") != "audio_video"
                or str(item.get("container") or "").lower() != "mp4"
                or not isinstance(stream_url, str)
                or not stream_url.startswith(("https://", "http://"))
            ):
                continue
            try:
                size = int(item.get("file_size") or 0)
                height = int(item.get("height") or 0)
            except (TypeError, ValueError):
                size, height = 0, 0
            candidates.append(((height, size), stream_url))
        if not candidates:
            raise BilibiliError("ParseDock 没有返回带音频的 MP4。")
        _, stream_url = max(candidates, key=lambda item: item[0])
        LOGGER.info("ParseDock Bilibili parse completed title_present=%s", bool(title))
        return BilibiliVideo(
            title,
            stream_url,
            ParseDockClient.PROVIDER,
            "已切换到备用获取源：ParseDock。",
        )


class TapSaveClient:
    """Optional TapSave OpenAPI fallback; its key is never bundled with the bot."""

    API_URL = "https://api.videotool.cc/openapi/parse"
    PROVIDER = "TapSave OpenAPI"

    def __init__(self, api_key: str, timeout: tuple[int, int] = (15, 90)) -> None:
        self.api_key = api_key.strip()
        self.timeout = timeout

    def parse(self, source_url: str) -> BilibiliVideo:
        if not self.api_key:
            raise BilibiliError("TapSave 备用源未配置 TAPSAVE_API_KEY。")
        try:
            response = requests.post(
                self.API_URL,
                json={"url": source_url},
                headers={"X-API-Key": self.api_key, "User-Agent": "Mozilla/5.0"},
                timeout=self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise BilibiliError(f"TapSave 请求失败：{exc}") from exc
        except ValueError as exc:
            raise BilibiliError("TapSave 返回了非 JSON 结果。") from exc
        if not isinstance(payload, dict) or payload.get("code") != 200:
            message = payload.get("msg") if isinstance(payload, dict) else "结果格式异常"
            raise BilibiliError(f"TapSave 解析失败：{message}")
        data = payload.get("data")
        if not isinstance(data, dict) or data.get("resultCode") != 0:
            message = data.get("resultMsg") if isinstance(data, dict) else "没有可用媒体"
            raise BilibiliError(f"TapSave 解析失败：{message}")
        videos = data.get("videoList")
        if not isinstance(videos, list):
            raise BilibiliError("TapSave 没有返回视频。")
        for video in videos:
            if not isinstance(video, dict):
                continue
            stream_url = video.get("url")
            if isinstance(stream_url, str) and stream_url.startswith(("https://", "http://")):
                title = str(data.get("desc") or data.get("title") or "").strip()
                return BilibiliVideo(
                    title,
                    stream_url,
                    self.PROVIDER,
                    "已切换到备用获取源：TapSave OpenAPI。",
                )
        raise BilibiliError("TapSave 没有返回可下载的视频地址。")
