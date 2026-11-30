"""Persistent IDs for videos downloaded after the ID feature was introduced."""

from __future__ import annotations

import json
import logging
import secrets
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

LOGGER = logging.getLogger(__name__)


class VideoIndex:
    """Map a short, user-facing video ID to one file below ``downloads``."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write({"version": 1, "videos": {}})
            LOGGER.info("Created video index path=%s", self.path)

    def add(self, video_path: Path) -> str:
        """Assign and persist a new ID. Existing downloads are never imported."""
        relative_path = self._relative_file_name(video_path)
        with self._lock:
            payload = self._read()
            videos = payload["videos"]
            assert isinstance(videos, dict)
            while True:
                video_id = f"V-{secrets.token_hex(5).upper()}"
                if video_id not in videos:
                    break
            videos[video_id] = {
                "file": relative_path,
                "downloaded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
            }
            self._write(payload)
        LOGGER.info("Assigned video ID id=%s file=%s", video_id, relative_path)
        return video_id

    def file_for(self, video_id: str) -> Path | None:
        """Return the indexed path, including a missing path for a stale entry."""
        normalized = self.normalize(video_id)
        if normalized is None:
            return None
        with self._lock:
            videos = self._read()["videos"]
            assert isinstance(videos, dict)
            record = videos.get(normalized)
        if not isinstance(record, dict) or not isinstance(record.get("file"), str):
            return None
        return self._safe_path(record["file"])

    @staticmethod
    def normalize(video_id: str) -> str | None:
        value = video_id.strip().upper()
        if len(value) != 12 or not value.startswith("V-"):
            return None
        if any(character not in "0123456789ABCDEF" for character in value[2:]):
            return None
        return value

    def _relative_file_name(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.path.parent.resolve()).as_posix()
        except ValueError as exc:
            raise ValueError("视频文件必须保存到下载目录中。") from exc

    def _safe_path(self, relative_name: str) -> Path | None:
        candidate = self.path.parent / relative_name
        try:
            candidate.resolve().relative_to(self.path.parent.resolve())
        except ValueError:
            LOGGER.warning("Ignored unsafe video index path=%s", relative_name)
            return None
        return candidate

    def _read(self) -> dict[str, object]:
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                payload = json.load(stream)
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.warning("Could not read video index; starting with an empty index: %s", exc)
            return {"version": 1, "videos": {}}
        if not isinstance(payload, dict) or not isinstance(payload.get("videos"), dict):
            LOGGER.warning("Video index has an invalid structure; starting with an empty index")
            return {"version": 1, "videos": {}}
        return payload

    def _write(self, payload: dict[str, object]) -> None:
        temporary = self.path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
        temporary.replace(self.path)
