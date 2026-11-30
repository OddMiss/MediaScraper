"""Persistent de-duplication records for requested video-to-MP3 conversions."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

LOGGER = logging.getLogger(__name__)


class Mp3ConvertIndex:
    """Store only successfully finished MP3 conversions, atomically."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write({"version": 1, "conversions": {}})
            LOGGER.info("Created MP3 conversion index path=%s", self.path)

    def output_for(self, video_id: str) -> Path | None:
        with self._lock:
            conversions = self._read()["conversions"]
            assert isinstance(conversions, dict)
            record = conversions.get(video_id)
        if not isinstance(record, dict) or not isinstance(record.get("output_file"), str):
            return None
        return self._safe_path(record["output_file"])

    def record(self, video_id: str, source_path: Path, output_path: Path) -> None:
        with self._lock:
            payload = self._read()
            conversions = payload["conversions"]
            assert isinstance(conversions, dict)
            conversions[video_id] = {
                "source_file": self._relative_file_name(source_path),
                "output_file": self._relative_file_name(output_path),
                "converted_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
            }
            self._write(payload)
        LOGGER.info("Recorded MP3 conversion id=%s output=%s", video_id, output_path.name)

    def discard(self, video_id: str) -> None:
        """Forget a record only when its recorded output is no longer present."""
        with self._lock:
            payload = self._read()
            conversions = payload["conversions"]
            assert isinstance(conversions, dict)
            if video_id in conversions:
                del conversions[video_id]
                self._write(payload)
                LOGGER.warning("Discarded stale MP3 conversion record id=%s", video_id)

    def _relative_file_name(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.path.parent.resolve()).as_posix()
        except ValueError as exc:
            raise ValueError("转换文件必须保存到下载目录中。") from exc

    def _safe_path(self, relative_name: str) -> Path | None:
        candidate = self.path.parent / relative_name
        try:
            candidate.resolve().relative_to(self.path.parent.resolve())
        except ValueError:
            LOGGER.warning("Ignored unsafe MP3 conversion index path=%s", relative_name)
            return None
        return candidate

    def _read(self) -> dict[str, object]:
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                payload = json.load(stream)
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.warning("Could not read MP3 conversion index; starting with an empty index: %s", exc)
            return {"version": 1, "conversions": {}}
        if not isinstance(payload, dict) or not isinstance(payload.get("conversions"), dict):
            LOGGER.warning("MP3 conversion index has an invalid structure; starting with an empty index")
            return {"version": 1, "conversions": {}}
        return payload

    def _write(self, payload: dict[str, object]) -> None:
        temporary = self.path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
        temporary.replace(self.path)
