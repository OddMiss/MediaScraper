"""Explicit, opt-in FFmpeg installation through Windows Package Manager."""

from __future__ import annotations

import logging
import shutil
import subprocess

LOGGER = logging.getLogger(__name__)


class FfmpegInstallError(RuntimeError):
    """Windows Package Manager could not install FFmpeg."""


class FfmpegInstaller:
    """Install FFmpeg only after a user explicitly chooses the auto option."""

    PACKAGE_ID = "Gyan.FFmpeg.Shared"

    def is_available(self) -> bool:
        return shutil.which("ffmpeg") is not None

    def install(self) -> None:
        if self.is_available():
            return
        winget = shutil.which("winget")
        if not winget:
            raise FfmpegInstallError("未找到 Windows 包管理器 winget，只能选择自行安装。")
        command = [
            winget,
            "install",
            "--id",
            self.PACKAGE_ID,
            "--exact",
            "--source",
            "winget",
            "--accept-package-agreements",
            "--accept-source-agreements",
            "--disable-interactivity",
        ]
        LOGGER.info("Starting user-requested FFmpeg installation package=%s", self.PACKAGE_ID)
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
                timeout=900,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FfmpegInstallError(f"FFmpeg 自动安装未能启动或超时：{exc}") from exc
        if completed.returncode != 0:
            detail = completed.stderr.strip().splitlines()[-1:] if completed.stderr else []
            LOGGER.warning(
                "FFmpeg installation failed returncode=%s detail=%s",
                completed.returncode,
                detail[0] if detail else "none",
            )
            raise FfmpegInstallError("FFmpeg 自动安装失败；请改用 /ffmpeg self 查看手动安装方式。")
        LOGGER.info("FFmpeg installation command completed package=%s", self.PACKAGE_ID)
