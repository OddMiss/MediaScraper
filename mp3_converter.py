"""Local, lossily encoded video-to-MP3 conversion using FFmpeg on PATH."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

LOGGER = logging.getLogger(__name__)


class Mp3ConversionError(RuntimeError):
    """FFmpeg could not create a usable MP3 output."""


class Mp3Converter:
    def __init__(self, executable: str | None = None) -> None:
        self.executable = executable

    def convert(self, video_path: Path) -> Path:
        executable = self.executable or shutil.which("ffmpeg")
        if not executable:
            raise Mp3ConversionError("未找到 FFmpeg。请安装 FFmpeg 并加入 PATH 后重启机器人。")
        if not video_path.is_file():
            raise Mp3ConversionError("对应的视频文件已不存在。")
        target = video_path.with_suffix(".mp3")
        if target.exists():
            raise Mp3ConversionError("同名 MP3 文件已存在，无法安全覆盖。")
        temporary = target.with_name(f"{target.stem}.part{target.suffix}")
        command = [
            executable,
            "-nostdin",
            "-y",
            "-i",
            str(video_path),
            "-map",
            "0:a:0",
            "-vn",
            "-codec:a",
            "libmp3lame",
            "-q:a",
            "2",
            str(temporary),
        ]
        LOGGER.info("MP3 conversion started source=%s target=%s", video_path.name, target.name)
        process_options: dict[str, object] = {}
        if os.name == "nt":
            # This optional feature should yield CPU scheduling preference to
            # the active downloader and the rest of the Windows desktop.
            process_options["creationflags"] = subprocess.BELOW_NORMAL_PRIORITY_CLASS
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                **process_options,
            )
        except OSError as exc:
            raise Mp3ConversionError(f"无法启动 FFmpeg：{exc}") from exc
        if completed.returncode != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
            temporary.unlink(missing_ok=True)
            detail = completed.stderr.strip().splitlines()[-1:] if completed.stderr else []
            LOGGER.warning(
                "MP3 conversion failed source=%s returncode=%s detail=%s",
                video_path.name,
                completed.returncode,
                detail[0] if detail else "none",
            )
            raise Mp3ConversionError("FFmpeg 未能从该视频提取音频。")
        temporary.replace(target)
        LOGGER.info("MP3 conversion completed source=%s target=%s", video_path.name, target.name)
        return target
