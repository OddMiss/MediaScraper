"""Run authenticated, incremental downloads for public Douyin profile links."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import requests

from media_types import SourceError

LOGGER = logging.getLogger(__name__)

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_DOWNLOADER_DIR = SCRIPT_DIR / "vendor" / "douyin_downloader"
DEFAULT_RUNTIME_DIR = SCRIPT_DIR / "runtime" / "douyin_profile"
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | {".jpg", ".jpeg", ".png", ".webp", ".gif"}


@dataclass(frozen=True)
class ProfileBatchResult:
    """Files newly created by one incremental profile task."""

    files: tuple[Path, ...]
    summary_paths: tuple[Path, ...] = ()


class DouyinProfileBatchDownloader:
    """Bridge to the MIT-licensed downloader source vendored with this project."""

    name = "douyin_profile"

    def __init__(
        self,
        downloader_dir: Path = DEFAULT_DOWNLOADER_DIR,
        runtime_dir: Path = DEFAULT_RUNTIME_DIR,
    ) -> None:
        self.downloader_dir = downloader_dir
        self.runtime_dir = runtime_dir

    @staticmethod
    def matches(url: str) -> bool:
        """Return true for a direct or expanded Douyin profile URL."""
        return DouyinProfileBatchDownloader._normalise_profile_url(url) is not None

    @staticmethod
    def may_resolve_profile(url: str) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return host == "v.douyin.com" or host.endswith(".v.douyin.com")

    def resolve_profile_url(self, url: str) -> str | None:
        """Expand a user-share short link without downloading any media."""
        direct = self._normalise_profile_url(url)
        if direct:
            return direct
        if not self.may_resolve_profile(url):
            return None
        try:
            response = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0"},
                allow_redirects=True,
                timeout=(10, 20),
            )
            return self._normalise_profile_url(response.url)
        except requests.RequestException as exc:
            LOGGER.info("Could not resolve possible Douyin profile link url=%s reason=%s", url, exc)
            return None

    def download(self, url: str, destination: Path) -> ProfileBatchResult:
        """Download all currently public posts for one profile incrementally."""
        profile_url = self.resolve_profile_url(url)
        if not profile_url:
            raise SourceError("这不是有效的抖音用户主页链接。")
        profile_id = self._profile_identifier(profile_url)
        if profile_id.isdecimal():
            raise SourceError(
                "抖音数字号不能直接用于批量下载。请从浏览器地址栏复制该账号完整的 "
                "https://www.douyin.com/user/MS4w... 主页链接。"
            )
        self._require_login_cookie()
        run_script = self.downloader_dir / "run.py"
        if not run_script.is_file():
            raise SourceError("未找到本地抖音批量下载器，无法处理用户主页链接。")

        output_dir = destination.resolve() / "douyin_profiles"
        output_dir.mkdir(parents=True, exist_ok=True)
        before = self._media_files(output_dir)
        config_path = self._write_job_config(profile_url, output_dir)
        child_log_path = config_path.with_suffix(".log")
        child_env = os.environ.copy()
        # The external CLI prints Rich symbols such as "✓".  Its default
        # Windows console encoding can be GBK even when stdout is a pipe,
        # which raises UnicodeEncodeError before any download starts.
        child_env["PYTHONIOENCODING"] = "utf-8"
        child_env["PYTHONUNBUFFERED"] = "1"
        child_env["RICH_FORCE_TERMINAL"] = "0"
        try:
            # The vendored downloader first enumerates every post and may use
            # a visible browser fallback under risk control. Persist its live
            # output immediately so a long task can be diagnosed without
            # exposing cookies in Telegram or waiting for process completion.
            with child_log_path.open("w", encoding="utf-8", newline="\n") as child_log:
                completed = subprocess.run(
                    [sys.executable, "-u", str(run_script), "-c", str(config_path)],
                    cwd=self.downloader_dir,
                    stdout=child_log,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=child_env,
                    timeout=4 * 60 * 60,
                    check=False,
                )
        except subprocess.TimeoutExpired as exc:
            raise SourceError("抖音主页批量下载超时，已停止本次任务。") from exc
        except OSError as exc:
            raise SourceError(f"无法启动本地抖音批量下载器：{exc}") from exc

        child_output = child_log_path.read_text(encoding="utf-8", errors="replace")
        if completed.returncode:
            if completed.returncode == 3:
                raise SourceError("抖音登录状态失效，请先在本机重新登录后再试。")
            detail = self._failure_detail(completed.stdout or child_output, completed.stderr or "")
            raise SourceError(f"抖音主页批量下载失败：{detail}")

        after = self._media_files(output_dir)
        new_files = tuple(sorted(after - before, key=lambda item: str(item).lower()))
        summary_paths = self._write_summaries(profile_url, output_dir, new_files)
        LOGGER.info(
            "Douyin profile batch completed profile=%s new_files=%d output_dir=%s",
            profile_url,
            len(new_files),
            output_dir,
        )
        return ProfileBatchResult(new_files, summary_paths)

    def cookie_path(self) -> Path:
        """Dedicated cookie path for this integration (outside the repository)."""
        return self.runtime_dir / "config" / "cookies.json"

    def has_login_cookie(self) -> bool:
        """Return whether this computer has the cookies needed for profile batches."""
        try:
            raw = json.loads(self.cookie_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        cookies = raw if isinstance(raw, dict) else {}
        has_session = any(str(cookies.get(key) or "").strip() for key in (
            "sessionid", "sid_tt", "sid_guard"
        ))
        has_uifid = any(str(cookies.get(key) or "").strip() for key in ("UIFID", "UIFID_TEMP"))
        return has_session and has_uifid

    def _require_login_cookie(self) -> None:
        """Fail before starting the long pager when this computer is not logged in."""
        if not self.has_login_cookie():
            raise SourceError(
                "此电脑尚未完成抖音登录。请在项目目录运行 "
                "python douyin_profile_login.py，完成浏览器登录后再发送链接。"
            )

    def _write_job_config(self, url: str, output_dir: Path) -> Path:
        jobs_dir = self.runtime_dir / "jobs"
        jobs_dir.mkdir(parents=True, exist_ok=True)
        database_path = self.runtime_dir / "douyin_profile_history.db"
        job_key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
        config_path = jobs_dir / f"{job_key}-{uuid.uuid4().hex}.yml"

        def yaml_value(value: str | Path) -> str:
            return json.dumps(str(value).replace("\\", "/"), ensure_ascii=False)

        content = "\n".join(
            [
                "link:",
                f"  - {yaml_value(url)}",
                f"path: {yaml_value(output_dir)}",
                "video: true",
                "music: false",
                "cover: false",
                "avatar: false",
                "json: false",
                "folderstyle: true",
                "group_by_mode: true",
                "author_dir: nickname_uid",
                "download_pinned: true",
                "author_url: true",
                "homepage_screenshot: false",
                'filename_template: "{date}_{title}_{id}"',
                'folder_template: "{date}_{title}_{id}"',
                "mode: [post]",
                "number:",
                "  post: 0",
                "increase:",
                "  post: true",
                "redownload_missing_files: true",
                "thread: 2",
                "rate_limit: 2",
                "retry_times: 3",
                "video_quality: highest",
                "database: true",
                f"database_path: {yaml_value(database_path)}",
                "auto_cookie: true",
                "browser_fallback:",
                "  enabled: true",
                "  headless: false",
                "progress:",
                "  quiet_logs: true",
                "",
            ]
        )
        config_path.write_text(content, encoding="utf-8", newline="\n")
        return config_path

    @staticmethod
    def _profile_identifier(url: str) -> str:
        parts = [part for part in urlparse(url).path.split("/") if part]
        return parts[1] if len(parts) >= 2 and parts[0] == "user" else ""

    @staticmethod
    def _normalise_profile_url(url: str) -> str | None:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not (
            host == "douyin.com"
            or host.endswith(".douyin.com")
            or host == "iesdouyin.com"
            or host.endswith(".iesdouyin.com")
        ):
            return None
        parts = [part for part in parsed.path.split("/") if part]
        profile_id = ""
        if len(parts) >= 2 and parts[0] == "user":
            profile_id = parts[1]
        elif len(parts) >= 3 and parts[:2] == ["share", "user"]:
            profile_id = (parse_qs(parsed.query).get("sec_uid") or [""])[0]
        if not profile_id:
            return None
        return f"https://www.douyin.com/user/{profile_id}"

    @staticmethod
    def _media_files(directory: Path) -> set[Path]:
        return {
            path.resolve()
            for path in directory.rglob("*")
            if path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS
        }

    @staticmethod
    def _write_summaries(
        profile_url: str, output_dir: Path, files: tuple[Path, ...]
    ) -> tuple[Path, ...]:
        """Keep the complete batch listing on disk instead of in Telegram."""
        by_author: dict[Path, list[Path]] = {}
        for path in files:
            try:
                relative = path.relative_to(output_dir)
            except ValueError:
                continue
            if relative.parts:
                by_author.setdefault(output_dir / relative.parts[0], []).append(path)

        summaries: list[Path] = []
        timestamp = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        for author_dir, author_files in by_author.items():
            summary = author_dir / "batch_download_summary.txt"
            lines = [
                f"下载时间：{timestamp}",
                f"主页链接：{profile_url}",
                f"本次新增文件：{len(author_files)}",
                "",
                "文件列表：",
            ]
            lines.extend(str(path.relative_to(author_dir)) for path in author_files)
            summary.write_text("\n".join(lines) + "\n", encoding="utf-8")
            summaries.append(summary)
        return tuple(summaries)

    @staticmethod
    def _failure_detail(stdout: str, stderr: str) -> str:
        lines = [line.strip() for line in (stderr + "\n" + stdout).splitlines() if line.strip()]
        if not lines:
            return "下载器未返回具体原因"
        detail = lines[-1]
        if "cookie" in detail.lower() and "=" in detail:
            return "下载器返回了敏感登录信息，详情请查看本机日志"
        return detail[:300]
