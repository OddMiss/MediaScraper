"""Telegram link downloader with pluggable media sources."""

from __future__ import annotations

import asyncio
import ctypes
import faulthandler
import hashlib
import html
import logging
import os
import subprocess
import sys
import traceback
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.error import NetworkError, TimedOut
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ExtBot,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest
from dotenv import load_dotenv

from download_index import DownloadIndex
from download_queue import DownloadQueue, QueuedDownload
from bilibili_source import BilibiliSource
from ffmpeg_installer import FfmpegInstallError, FfmpegInstaller
from inmp3_source import InMp3Source
from media_types import MediaKind, SourceError
from mp3_convert_index import Mp3ConvertIndex
from mp3_converter import Mp3ConversionError, Mp3Converter
from source_registry import SourceRegistry
from url_tools import extract_urls, title_hint_before_url
from douyin_source import DouyinSource
from douyin_profile_batch import DouyinProfileBatchDownloader
from netease_music_source import NeteaseMusicSource
from pipixia_source import PipixiaSource
from tiktok_source import TikTokSource
from x_twitter_source import XTwitterSource
from xiaohongshu_source import XiaohongshuSource
from video_index import VideoIndex

SCRIPT_DIR = Path(__file__).resolve().parent
LOG_DIR = SCRIPT_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)
LOG_PATH = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S_%f}.log"
FATAL_LOG_PATH = LOG_DIR / f"fatal_{datetime.now():%Y%m%d_%H%M%S_%f}.log"
_FATAL_LOG_STREAM = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
    ],
)


class _TelegramNetworkLogFilter(logging.Filter):
    """Replace expected Telegram reconnection tracebacks with concise warnings."""

    def filter(self, record: logging.LogRecord) -> bool:
        if (
            record.name == "telegram.ext"
            and record.getMessage().startswith("Network Retry Loop (Bootstrap")
        ):
            record.levelno = logging.WARNING
            record.levelname = "WARNING"
            record.msg = (
                "Telegram connection is unavailable during startup; retrying automatically."
            )
            record.args = ()
            record.exc_info = None
            record.exc_text = None
        elif (
            record.name == "telegram.ext.Updater"
            and record.getMessage().startswith(
                "Error while calling `get_updates` one more time to mark all fetched updates."
            )
        ):
            # This request only acknowledges the final polling offset during a
            # reconnect shutdown. The Telegram library already suppresses its
            # failure, so avoid writing a misleading full traceback to logs.
            record.levelno = logging.WARNING
            record.levelname = "WARNING"
            record.msg = (
                "Telegram polling cleanup could not finish during reconnect; "
                "continuing with the new connection."
            )
            record.args = ()
            record.exc_info = None
            record.exc_text = None
        elif (
            record.name == "asyncio"
            and record.getMessage().startswith("Task exception was never retrieved")
            and record.exc_info
            and isinstance(record.exc_info[1], TimedOut)
            and "connection pool" in str(record.exc_info[1]).lower()
        ):
            # A stalled long-poll can be cancelled at the same time its next
            # retry waits for a pool slot. The watchdog immediately rebuilds
            # that connection, so this expected shutdown race needs only a
            # concise warning rather than asyncio's full task traceback.
            record.levelno = logging.WARNING
            record.levelname = "WARNING"
            record.msg = (
                "Telegram polling task ended while waiting for a reconnect "
                "connection; continuing with the restart."
            )
            record.args = ()
            record.exc_info = None
            record.exc_text = None
        return True


for _handler in logging.getLogger().handlers:
    _handler.addFilter(_TelegramNetworkLogFilter())

# HTTP client request URLs include the Bot API token; keep them out of logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
# The polling watchdog runs every 30 seconds.  Keep APScheduler's routine
# start/success messages out of the log while retaining warnings and errors.
logging.getLogger("apscheduler.executors").setLevel(logging.WARNING)
LOGGER = logging.getLogger("bot")
# Read configuration next to this script.  Do not print the token or its value.
load_dotenv(SCRIPT_DIR / ".env")
DOWNLOAD_DIR = SCRIPT_DIR / "downloads"
DOWNLOAD_INDEX = DownloadIndex(DOWNLOAD_DIR / "index.json")
VIDEO_INDEX = VideoIndex(DOWNLOAD_DIR / "video_index.json")
MP3_CONVERT_INDEX = Mp3ConvertIndex(DOWNLOAD_DIR / "mp3_convert_index.json")
DOWNLOAD_QUEUE = DownloadQueue(SCRIPT_DIR / "runtime" / "download_tasks.sqlite3")
ALLOWED_USER_IDS = {int(value) for value in os.getenv("ALLOWED_USER_IDS", "").split(",") if value.strip()}
# Add each future platform implementation here.  The router keeps the bot and
# queue independent from whether a plugin downloads video, images, or text.
SOURCES = SourceRegistry(
    [
        BilibiliSource(),
        XiaohongshuSource(),
        DouyinSource(),
        PipixiaSource(),
        TikTokSource(),
        XTwitterSource(),
        NeteaseMusicSource(),
        InMp3Source(),
    ]
)
DOUYIN_PROFILE_BATCH = DouyinProfileBatchDownloader()
QUEUE_LOCK = asyncio.Lock()
# Auxiliary audio work deliberately has its own queue. A long conversion or a
# package installation must never delay normal media downloads.
MP3_QUEUE_LOCK = asyncio.Lock()
FFMPEG_INSTALL_LOCK = asyncio.Lock()
DOUYIN_LOGIN_PROCESS: subprocess.Popen[bytes] | None = None
# Telegram gives getUpdates a one-connection pool by default. Keep several
# slots available for a stuck long poll, its retry, and shutdown cleanup.
TELEGRAM_GET_UPDATES_CONNECTION_POOL_SIZE = 4
TELEGRAM_GET_UPDATES_POOL_TIMEOUT_SECONDS = 10
TELEGRAM_MESSAGE_RETRY_ATTEMPTS = 3
TELEGRAM_MESSAGE_RETRY_DELAY_SECONDS = 2
# A status message is helpful, but it must never prevent a local download from
# beginning when a proxy or Telegram connection stalls.
TELEGRAM_STATUS_UPDATE_TIMEOUT_SECONDS = 12
Result = TypeVar("Result")


def _configure_fault_logging() -> None:
    """Keep a separate report for interpreter-level crashes when possible."""
    global _FATAL_LOG_STREAM
    try:
        _FATAL_LOG_STREAM = FATAL_LOG_PATH.open("a", encoding="utf-8")
        faulthandler.enable(_FATAL_LOG_STREAM, all_threads=True)
    except (OSError, RuntimeError) as exc:
        LOGGER.warning("Could not enable native crash diagnostics: %s", exc)


def _write_fatal_report(exc: BaseException) -> None:
    """Store a traceback in a separate file without printing it to the console."""
    try:
        with FATAL_LOG_PATH.open("a", encoding="utf-8") as stream:
            stream.write(f"{datetime.now().isoformat()} unexpected bot termination\n")
            traceback.print_exception(type(exc), exc, exc.__traceback__, file=stream)
            stream.write("\n")
    except OSError:
        # Logging the original exception to the console would leak an unwanted
        # traceback; the concise lifecycle warning below is still available.
        pass


class BotInstanceLock:
    """Windows mutex that prevents two copies of the same bot token polling."""

    _ALREADY_EXISTS = 183

    def __init__(self, token: str) -> None:
        token_id = hashlib.sha256(token.encode("utf-8")).hexdigest()[:24]
        self._name = f"Local\\MediaScraper-{token_id}"
        self._handle: int | None = None

    def acquire(self) -> bool:
        """Return false when another process already owns this token's mutex."""
        if os.name != "nt":
            return True

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_mutex = kernel32.CreateMutexW
        create_mutex.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
        create_mutex.restype = ctypes.c_void_p
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (ctypes.c_void_p,)
        close_handle.restype = ctypes.c_bool

        ctypes.set_last_error(0)
        handle = create_mutex(None, False, self._name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == self._ALREADY_EXISTS:
            close_handle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle is None or os.name != "nt":
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle(ctypes.c_void_p(self._handle))
        self._handle = None


async def retry_telegram_call(
    operation: Callable[[], Awaitable[Result]], description: str
) -> Result | None:
    """Retry a transient outbound Telegram request without dropping its work item."""
    for attempt in range(1, TELEGRAM_MESSAGE_RETRY_ATTEMPTS + 1):
        try:
            return await operation()
        except NetworkError as exc:
            if attempt == TELEGRAM_MESSAGE_RETRY_ATTEMPTS:
                LOGGER.warning(
                    "Telegram %s failed after %d attempts: %s",
                    description,
                    attempt,
                    exc,
                )
                return None
            delay = TELEGRAM_MESSAGE_RETRY_DELAY_SECONDS * attempt
            LOGGER.warning(
                "Telegram %s failed (attempt %d/%d): %s; retrying in %s seconds.",
                description,
                attempt,
                TELEGRAM_MESSAGE_RETRY_ATTEMPTS,
                exc,
                delay,
            )
            await asyncio.sleep(delay)
    return None


async def reply_with_retry(
    message: Message,
    text: str,
    description: str,
    parse_mode: str | None = None,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> Message | None:
    kwargs: dict[str, Any] = {}
    if parse_mode:
        kwargs["parse_mode"] = parse_mode
    if reply_markup:
        kwargs["reply_markup"] = reply_markup
    return await retry_telegram_call(lambda: message.reply_text(text, **kwargs), description)


async def update_status_with_retry(
    status: Message | None, text: str, parse_mode: str | None = None
) -> Message | None:
    if status is None:
        return None
    kwargs = {"parse_mode": parse_mode} if parse_mode else {}
    try:
        updated = await asyncio.wait_for(
            retry_telegram_call(
                lambda: status.edit_text(text, **kwargs),
                "download status update",
            ),
            timeout=TELEGRAM_STATUS_UPDATE_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        LOGGER.warning(
            "Telegram download status update timed out after %s seconds; continuing download.",
            TELEGRAM_STATUS_UPDATE_TIMEOUT_SECONDS,
        )
        return None
    return status if updated is not None else None


async def handle_application_error(
    update: object, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Keep transient Telegram polling failures out of the error traceback."""
    if isinstance(context.error, NetworkError):
        LOGGER.warning(
            "Telegram connection failed temporarily; polling will retry automatically: %s",
            context.error,
        )
        return
    LOGGER.exception("Unhandled Telegram application error", exc_info=context.error)


def _authorised(update: Update) -> bool:
    return not ALLOWED_USER_IDS or (update.effective_user and update.effective_user.id in ALLOWED_USER_IDS)


def _douyin_login_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("手动登录", callback_data="douyin_login:manual"),
            InlineKeyboardButton("自动打开扫码窗口", callback_data="douyin_login:auto"),
        ]]
    )


async def _send_douyin_login_prompt(message: Message) -> None:
    await reply_with_retry(
        message,
        "检测到抖音用户主页下载，但这台电脑尚未登录抖音。\n"
        "请选择登录方式；登录完成后重新发送主页链接即可开始下载。",
        "Douyin login prompt reply",
        reply_markup=_douyin_login_keyboard(),
    )


def _start_douyin_login_window() -> bool:
    """Open one local QR-login helper process, returning false if it is already open."""
    global DOUYIN_LOGIN_PROCESS
    if DOUYIN_LOGIN_PROCESS is not None and DOUYIN_LOGIN_PROCESS.poll() is None:
        return False
    login_script = SCRIPT_DIR / "douyin_profile_login.py"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    DOUYIN_LOGIN_PROCESS = subprocess.Popen(
        [sys.executable, str(login_script)],
        cwd=SCRIPT_DIR,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    return True


async def handle_douyin_login_choice(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle an explicit user's choice to start the local Douyin QR login."""
    query = update.callback_query
    if query is None:
        return
    await query.answer()
    if not _authorised(update):
        await query.message.reply_text("你没有使用此机器人的权限。")
        return
    if query.data == "douyin_login:manual":
        await query.message.reply_text(
            "请在运行机器的项目目录执行：\n"
            "`python douyin_profile_login.py`\n\n"
            "浏览器打开后请扫码登录。登录成功后窗口会自动关闭；再重新发送主页链接。",
            parse_mode=ParseMode.MARKDOWN,
        )
        return
    if query.data == "douyin_login:auto":
        try:
            opened = _start_douyin_login_window()
        except OSError as exc:
            LOGGER.warning("Could not open Douyin login helper: %s", exc)
            await query.message.reply_text("无法打开本机登录窗口，请选择手动登录后重试。")
            return
        text = (
            "已在运行机器打开抖音登录窗口，请在该电脑浏览器中扫码。"
            "登录成功后窗口会自动关闭；再重新发送主页链接。"
            if opened
            else "登录窗口已经打开，请在运行机器的浏览器中扫码完成登录。"
        )
        await query.message.reply_text(text)


async def _download_douyin_profile_with_progress(
    url: str,
    status: Message | None,
    *,
    chat_id: int | None,
    index: int,
    total: int,
):
    """Keep profile enumeration observable without delaying the downloader."""
    download_task = asyncio.create_task(
        asyncio.to_thread(DOUYIN_PROFILE_BATCH.download, url, DOWNLOAD_DIR)
    )
    elapsed_seconds = 0
    while not download_task.done():
        done, _ = await asyncio.wait({download_task}, timeout=30)
        if done:
            break
        elapsed_seconds += 30
        LOGGER.info(
            "Douyin profile batch is still preparing chat_id=%s index=%d/%d elapsed_seconds=%d",
            chat_id,
            index,
            total,
            elapsed_seconds,
        )
        status = await update_status_with_retry(
            status,
            f"正在获取抖音主页作品列表，已等待 {elapsed_seconds} 秒。"
            "如运行机器弹出抖音验证浏览器，请完成验证后保持窗口打开。",
        )
    return await download_task


async def handle_links(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user_id = update.effective_user.id if update.effective_user else None
    chat_id = update.effective_chat.id if update.effective_chat else None
    if not _authorised(update):
        LOGGER.warning("Rejected unauthorized message chat_id=%s user_id=%s", chat_id, user_id)
        await reply_with_retry(message, "你没有使用此机器人的权限。", "permission reply")
        return
    urls = extract_urls(message.text or "")
    if not urls:
        LOGGER.debug("Ignored text message without links chat_id=%s user_id=%s", chat_id, user_id)
        return

    profile_targets: dict[str, str] = {}
    for url in urls:
        if not (DOUYIN_PROFILE_BATCH.matches(url) or DOUYIN_PROFILE_BATCH.may_resolve_profile(url)):
            continue
        resolved = await asyncio.to_thread(DOUYIN_PROFILE_BATCH.resolve_profile_url, url)
        if resolved:
            profile_targets[url] = resolved

    profile_urls = list(profile_targets)
    supported_urls = [
        url for url in urls if SOURCES.supports(url) and url not in profile_urls
    ]
    invalid_urls = [
        url
        for url in urls
        if not SOURCES.supports(url) and url not in profile_targets
    ]
    # Check local login state only after a link has been identified as a
    # Douyin profile. Normal single-video links never trigger this check.
    profile_login_required = bool(profile_targets) and not DOUYIN_PROFILE_BATCH.has_login_cookie()
    queued_items = [
        ("douyin_profile", profile_targets[url])
        if url in profile_targets
        else ("single", url)
        for url in urls
        if SOURCES.supports(url) or (url in profile_targets and not profile_login_required)
    ]
    LOGGER.info(
        "Received links chat_id=%s user_id=%s message_id=%s total=%d supported=%d invalid=%d",
        chat_id,
        user_id,
        message.message_id,
        len(urls),
        len(queued_items),
        len(invalid_urls),
    )
    if profile_login_required:
        await _send_douyin_login_prompt(message)
    if not queued_items:
        if profile_login_required:
            return
        LOGGER.warning("Rejected message with no whitelisted links chat_id=%s", chat_id)
        whitelist = "、".join(SOURCES.whitelist())
        await reply_with_retry(
            message,
            f"链接无效：不在允许列表中。\n当前允许：{whitelist}",
            "invalid-link reply",
        )
        return

    # Save normal media links *before* replying or starting their network
    # download. If Python is killed later, the next process receives the
    # original link and can resolve a fresh CDN URL instead of losing the job.
    persistent_task_ids: dict[int, str] = {}
    for queue_index, (item_type, url) in enumerate(queued_items, start=1):
        if item_type != "single" or DOWNLOAD_INDEX.contains(url):
            continue
        persistent_task_ids[queue_index] = DOWNLOAD_QUEUE.enqueue_or_get_active(
            chat_id=chat_id,
            message_id=message.message_id,
            source_url=url,
            platform=SOURCES.source_name(url),
            title_hint=title_hint_before_url(message.text or "", url),
        )

    queue_text = f"发现 {len(queued_items)} 个有效链接，已进入队列…"
    if invalid_urls:
        shown_urls = "\n".join(invalid_urls[:3])
        extra = "" if len(invalid_urls) <= 3 else f"\n另有 {len(invalid_urls) - 3} 条无效链接。"
        queue_text = f"以下链接无效，已跳过：\n{shown_urls}{extra}\n\n{queue_text}"
    status = await reply_with_retry(message, queue_text, "queue-status reply")
    if status is None:
        LOGGER.warning(
            "Could not send queue status chat_id=%s; continuing download without a status message.",
            chat_id,
        )
    finished: list[tuple[str, str | None]] = []
    failed: list[str] = []
    providers: set[str] = set()
    provider_notices: list[str] = []
    item_notices: list[str] = []
    batch_summaries: list[str] = []
    batch_file_count = 0
    skipped_duplicates = 0
    LOGGER.info("Queued download batch chat_id=%s items=%d", chat_id, len(queued_items))
    async with QUEUE_LOCK:
        LOGGER.info("Started download batch chat_id=%s items=%d", chat_id, len(queued_items))
        for index, (item_type, url) in enumerate(queued_items, start=1):
            persistent_task_id = persistent_task_ids.get(index)
            status = await update_status_with_retry(
                status,
                (
                    f"正在批量下载抖音主页 {index}/{len(queued_items)}，请保持机器人运行…"
                    if item_type == "douyin_profile"
                    else f"正在处理 {index}/{len(queued_items)}…"
                ),
            )
            try:
                if item_type == "douyin_profile":
                    LOGGER.info(
                        "Launching Douyin profile batch chat_id=%s index=%d/%d profile=%s",
                        chat_id,
                        index,
                        len(queued_items),
                        url,
                    )
                    result = await _download_douyin_profile_with_progress(
                        url,
                        status,
                        chat_id=chat_id,
                        index=index,
                        total=len(queued_items),
                    )
                    for path in result.files:
                        video_id = None
                        if path.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".m4v"}:
                            try:
                                video_id = VIDEO_INDEX.add(path)
                            except (OSError, ValueError) as exc:
                                LOGGER.warning(
                                    "Could not assign profile video ID file=%s reason=%s",
                                    path.name,
                                    exc,
                                )
                        batch_file_count += 1
                    providers.add("本地抖音批量下载器")
                    batch_summaries.extend(
                        str(path.relative_to(DOWNLOAD_DIR)) for path in result.summary_paths
                    )
                    if not result.files:
                        item_notices.append("抖音主页没有发现需要新增下载的作品。")
                    continue
                platform = SOURCES.source_name(url)
                if DOWNLOAD_INDEX.contains(url):
                    skipped_duplicates += 1
                    LOGGER.info(
                        "Skipped duplicate item chat_id=%s index=%d platform=%s",
                        chat_id,
                        index,
                        platform,
                    )
                    continue
                title_hint = title_hint_before_url(message.text or "", url)
                LOGGER.info(
                    "Starting item chat_id=%s index=%d/%d title_hint=%s",
                    chat_id,
                    index,
                    len(queued_items),
                    bool(title_hint),
                )
                if persistent_task_id is not None:
                    DOWNLOAD_QUEUE.mark_running(persistent_task_id)
                media = await asyncio.to_thread(
                    SOURCES.download, url, DOWNLOAD_DIR, title_hint
                )
                DOWNLOAD_INDEX.record(url, platform, media)
                for item in media:
                    relative_name = str(item.path.relative_to(DOWNLOAD_DIR))
                    video_id = None
                    if item.kind == MediaKind.VIDEO:
                        try:
                            video_id = VIDEO_INDEX.add(item.path)
                        except (OSError, ValueError) as exc:
                            # The ID is auxiliary metadata. The already saved
                            # video remains a successful download if its index
                            # cannot be updated.
                            LOGGER.warning(
                                "Could not assign video ID file=%s reason=%s",
                                item.path.name,
                                exc,
                            )
                    finished.append((relative_name, video_id))
                providers.update(item.provider for item in media)
                for item in media:
                    if item.provider_notice and item.provider_notice not in provider_notices:
                        provider_notices.append(item.provider_notice)
                    if item.notice and item.notice not in item_notices:
                        item_notices.append(item.notice)
                if persistent_task_id is not None:
                    DOWNLOAD_QUEUE.mark_completed(persistent_task_id)
                LOGGER.info(
                    "Completed item chat_id=%s index=%d files=%s",
                    chat_id,
                    index,
                    [item.path.name for item in media],
                )
            except SourceError as exc:
                if persistent_task_id is not None:
                    DOWNLOAD_QUEUE.mark_failed(persistent_task_id, str(exc))
                failed.append(f"第 {index} 条：{exc}")
                LOGGER.warning("Item failed chat_id=%s index=%d reason=%s", chat_id, index, exc)
            except Exception:
                if persistent_task_id is not None:
                    DOWNLOAD_QUEUE.mark_failed(persistent_task_id, "网络或下载服务异常")
                LOGGER.exception("Unexpected item failure chat_id=%s index=%d", chat_id, index)
                failed.append(f"第 {index} 条：网络或下载服务异常")

    lines = [f"处理完成：{len(finished) + batch_file_count} 个文件"]
    if providers:
        lines.append(f"获取源：{'、'.join(sorted(providers))}")
    lines.extend(provider_notices)
    lines.extend(item_notices)
    if batch_file_count:
        lines.append(f"抖音主页批量下载：新增 {batch_file_count} 个文件。")
    lines.extend(f"完整清单：{path}" for path in batch_summaries)
    if finished:
        for name, video_id in finished[:10]:
            lines.append(f"✓ {name}")
            if video_id:
                lines.append(f"  视频 ID：{video_id}")
        if len(finished) > 10:
            lines.append(f"其余 {len(finished) - 10} 个文件已保存。")
    if failed:
        lines.extend(f"✗ {reason}" for reason in failed)
    if skipped_duplicates:
        lines.append(f"已跳过 {skipped_duplicates} 条已下载链接。")
    lines.append(f"保存位置：{DOWNLOAD_DIR}")
    final_text = "\n".join(lines)
    final_html = _format_download_result_html(lines)
    status = await update_status_with_retry(status, final_html, ParseMode.HTML)
    if status is None:
        await reply_with_retry(
            message,
            final_html,
            "final download result reply",
            ParseMode.HTML,
        )
    LOGGER.info(
        "Finished download batch chat_id=%s files=%d failures=%d skipped_duplicates=%d",
        chat_id,
        len(finished),
        len(failed),
        skipped_duplicates,
    )


def _format_download_result_html(lines: list[str]) -> str:
    """Render only generated video IDs as Telegram copyable code spans."""
    formatted: list[str] = []
    for line in lines:
        if line.startswith("  视频 ID："):
            video_id = line.removeprefix("  视频 ID：")
            formatted.append(f"  视频 ID：<code>{html.escape(video_id)}</code>")
        else:
            formatted.append(html.escape(line))
    return "\n".join(formatted)


async def _send_recovery_result(
    application: Application,
    task: QueuedDownload,
    lines: list[str],
) -> None:
    """Notify the original chat after a locally persisted task is recovered."""
    text = _format_download_result_html(lines)
    await retry_telegram_call(
        lambda: application.bot.send_message(
            chat_id=task.chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
        ),
        "recovered download result reply",
    )


async def _recover_interrupted_downloads(application: Application) -> None:
    """Resume pending work left by a terminated previous bot process."""
    tasks = DOWNLOAD_QUEUE.recoverable_tasks()
    if not tasks:
        return
    LOGGER.warning("Recovering %d unfinished download task(s) from local queue.", len(tasks))
    async with QUEUE_LOCK:
        for task in tasks:
            DOWNLOAD_QUEUE.mark_running(task.id)
            try:
                if DOWNLOAD_INDEX.contains(task.source_url):
                    DOWNLOAD_QUEUE.mark_completed(task.id)
                    LOGGER.info(
                        "Recovered task was already saved task_id=%s platform=%s",
                        task.id,
                        task.platform,
                    )
                    await _send_recovery_result(
                        application,
                        task,
                        ["机器人重启后已确认此前任务已完成，无需重复下载。"],
                    )
                    continue

                LOGGER.info(
                    "Resuming persisted download task_id=%s platform=%s attempts_before=%d",
                    task.id,
                    task.platform,
                    task.attempts,
                )
                media = await asyncio.to_thread(
                    SOURCES.download,
                    task.source_url,
                    DOWNLOAD_DIR,
                    task.title_hint,
                )
                DOWNLOAD_INDEX.record(task.source_url, task.platform, media)
                lines = ["机器人重启后已恢复并完成下载："]
                for item in media:
                    relative_name = str(item.path.relative_to(DOWNLOAD_DIR))
                    lines.append(f"✓ {relative_name}")
                    if item.kind == MediaKind.VIDEO:
                        try:
                            video_id = VIDEO_INDEX.add(item.path)
                        except (OSError, ValueError) as exc:
                            LOGGER.warning(
                                "Could not assign recovered video ID file=%s reason=%s",
                                item.path.name,
                                exc,
                            )
                        else:
                            lines.append(f"  视频 ID：{video_id}")
                lines.append(f"保存位置：{DOWNLOAD_DIR}")
                DOWNLOAD_QUEUE.mark_completed(task.id)
                LOGGER.info("Recovered download task completed task_id=%s", task.id)
                await _send_recovery_result(application, task, lines)
            except SourceError as exc:
                DOWNLOAD_QUEUE.mark_failed(task.id, str(exc))
                LOGGER.warning("Recovered download task failed task_id=%s reason=%s", task.id, exc)
                await _send_recovery_result(
                    application,
                    task,
                    [f"机器人重启后恢复下载失败：{exc}"],
                )
            except Exception:
                DOWNLOAD_QUEUE.mark_failed(task.id, "网络或下载服务异常")
                LOGGER.exception("Unexpected recovered download failure task_id=%s", task.id)
                await _send_recovery_result(
                    application,
                    task,
                    ["机器人重启后恢复下载失败：网络或下载服务异常。"],
                )


async def handle_mp3(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Convert one newly downloaded, indexed video to an MP3 on request."""
    message = update.effective_message
    user_id = update.effective_user.id if update.effective_user else None
    chat_id = update.effective_chat.id if update.effective_chat else None
    if not _authorised(update):
        LOGGER.warning("Rejected unauthorized MP3 request chat_id=%s user_id=%s", chat_id, user_id)
        await reply_with_retry(message, "你没有使用此机器人的权限。", "MP3 permission reply")
        return
    arguments = context.args or []
    if len(arguments) != 1:
        await reply_with_retry(message, "用法：/mp3 <视频 ID>", "MP3 usage reply")
        return
    video_id = VIDEO_INDEX.normalize(arguments[0])
    if video_id is None:
        await reply_with_retry(message, "视频 ID 格式无效。请复制下载结果中的 ID。", "MP3 invalid-ID reply")
        return
    source_path = VIDEO_INDEX.file_for(video_id)
    if source_path is None:
        await reply_with_retry(
            message,
            "未找到该视频 ID。只有新增下载的视频可以转换。",
            "MP3 unknown-ID reply",
        )
        return
    if not source_path.is_file():
        await reply_with_retry(message, "该视频对应的本地文件已不存在。", "MP3 missing-file reply")
        return

    status = await reply_with_retry(message, f"正在转换 `{video_id}` 为 MP3…", "MP3 status reply")
    async with MP3_QUEUE_LOCK:
        existing_output = MP3_CONVERT_INDEX.output_for(video_id)
        if existing_output and existing_output.is_file():
            final_text = f"该视频已转换，已跳过：\n✓ {existing_output.relative_to(DOWNLOAD_DIR)}"
            LOGGER.info("Skipped duplicate MP3 conversion id=%s output=%s", video_id, existing_output.name)
        else:
            if existing_output:
                MP3_CONVERT_INDEX.discard(video_id)
            try:
                output_path = await asyncio.to_thread(Mp3Converter().convert, source_path)
                MP3_CONVERT_INDEX.record(video_id, source_path, output_path)
            except Mp3ConversionError as exc:
                LOGGER.warning("MP3 conversion failed id=%s reason=%s", video_id, exc)
                final_text = (
                    _missing_ffmpeg_text()
                    if "未找到 FFmpeg" in str(exc)
                    else f"MP3 转换失败：{exc}"
                )
            except OSError as exc:
                LOGGER.warning("MP3 conversion local failure id=%s reason=%s", video_id, exc)
                final_text = f"MP3 转换失败：本地文件错误：{exc}"
            else:
                final_text = f"MP3 转换完成：\n✓ {output_path.relative_to(DOWNLOAD_DIR)}"
                LOGGER.info("MP3 conversion finished id=%s output=%s", video_id, output_path.name)
    status = await update_status_with_retry(status, final_text)
    if status is None:
        await reply_with_retry(message, final_text, "MP3 final result reply")


def _missing_ffmpeg_text() -> str:
    return (
        "未找到 FFmpeg，MP3 转换暂不可用。普通视频下载不受影响。\n"
        "可选：/ffmpeg self 查看自行安装方式；或 /ffmpeg auto 自动安装。"
    )


async def handle_ffmpeg(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Offer manual instructions or perform an explicitly requested install."""
    message = update.effective_message
    user_id = update.effective_user.id if update.effective_user else None
    chat_id = update.effective_chat.id if update.effective_chat else None
    if not _authorised(update):
        LOGGER.warning("Rejected unauthorized FFmpeg request chat_id=%s user_id=%s", chat_id, user_id)
        await reply_with_retry(message, "你没有使用此机器人的权限。", "FFmpeg permission reply")
        return
    arguments = context.args or []
    choice = arguments[0].lower() if len(arguments) == 1 else ""
    if choice in {"self", "manual"}:
        await reply_with_retry(
            message,
            "FFmpeg 仅用于 /mp3，普通下载不受影响。\n"
            "请从 https://ffmpeg.org/download.html 安装，并确认命令行执行 ffmpeg -version 有输出；随后重启机器人。",
            "FFmpeg manual-install reply",
        )
        return
    if choice != "auto":
        await reply_with_retry(
            message,
            "用法：/ffmpeg self（自行安装） 或 /ffmpeg auto（通过 Windows winget 自动安装）。",
            "FFmpeg usage reply",
        )
        return

    installer = FfmpegInstaller()
    if installer.is_available():
        await reply_with_retry(message, "已检测到 FFmpeg，可直接使用 /mp3 <视频 ID>。", "FFmpeg available reply")
        return
    status = await reply_with_retry(
        message,
        "正在按你的选择通过 Windows winget 安装 FFmpeg；普通下载继续正常运行…",
        "FFmpeg install status reply",
    )
    async with FFMPEG_INSTALL_LOCK:
        try:
            await asyncio.to_thread(installer.install)
        except FfmpegInstallError as exc:
            LOGGER.warning("FFmpeg auto-install failed reason=%s", exc)
            final_text = f"FFmpeg 自动安装失败：{exc}"
        else:
            final_text = (
                "FFmpeg 自动安装命令已完成。请重启 videoscraper.bat 后使用 /mp3 <视频 ID>。"
            )
            LOGGER.info("FFmpeg auto-install completed")
    status = await update_status_with_retry(status, final_text)
    if status is None:
        await reply_with_retry(message, final_text, "FFmpeg install final reply")


def build_application(token: str) -> Application:
    bot = ExtBot(
        token,
        get_updates_request=HTTPXRequest(
            connection_pool_size=TELEGRAM_GET_UPDATES_CONNECTION_POOL_SIZE,
            pool_timeout=TELEGRAM_GET_UPDATES_POOL_TIMEOUT_SECONDS,
        ),
    )
    application = Application.builder().bot(bot).post_init(post_initialize).build()
    application.add_error_handler(handle_application_error)
    application.add_handler(CommandHandler("mp3", handle_mp3))
    application.add_handler(CommandHandler("ffmpeg", handle_ffmpeg))
    application.add_handler(CallbackQueryHandler(handle_douyin_login_choice, pattern=r"^douyin_login:"))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_links))
    return application


async def post_initialize(application: Application) -> None:
    """Register recovery to run after the Telegram application is running.

    ``post_init`` itself runs before :meth:`Application.start`.  Creating an
    application task there leaves it outside PTB's lifecycle and emits a
    warning.  A one-off job is registered here and begins only after PTB starts
    its job queue, so shutdown and errors remain managed by the application.
    """
    if application.job_queue is None:
        LOGGER.error("Telegram job queue is unavailable; pending downloads cannot auto-resume.")
        return
    application.job_queue.run_once(
        _run_startup_download_recovery,
        when=0,
        name="startup-download-recovery",
    )


async def _run_startup_download_recovery(
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Job-queue entry point for recovery after the app has fully started."""
    await _recover_interrupted_downloads(context.application)


def run_application(application: Application) -> None:
    """Run one polling lifecycle without closing the reusable event loop."""
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        bootstrap_retries=-1,
        # Keep the event loop available for the Telegram library's own
        # automatic network retries.
        close_loop=False,
    )


def main() -> int:
    _configure_fault_logging()
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        LOGGER.error("TELEGRAM_BOT_TOKEN is not configured; bot cannot start.")
        return 1
    instance_lock = BotInstanceLock(token)
    try:
        if not instance_lock.acquire():
            LOGGER.warning(
                "Another bot process is already polling with this Telegram token; exiting."
            )
            return 3
    except OSError as exc:
        LOGGER.error("Could not acquire the single-instance lock: %s", exc)
        return 1

    try:
        LOGGER.info(
            "Starting bot download_dir=%s log_file=%s sources=%s access_restricted=%s",
            DOWNLOAD_DIR,
            LOG_PATH,
            [source.name for source in SOURCES.sources],
            bool(ALLOWED_USER_IDS),
        )
        application = build_application(token)
        run_application(application)
        if DOWNLOAD_QUEUE.has_active_tasks():
            LOGGER.warning(
                "Bot polling ended while downloads were still active; launcher should restart it."
            )
            return 2
        LOGGER.info("Bot process stopped normally")
        return 0
    except KeyboardInterrupt:
        LOGGER.info("Bot process stopped by keyboard interrupt")
        return 0
    except BaseException as exc:
        _write_fatal_report(exc)
        LOGGER.error(
            "Bot process stopped unexpectedly type=%s reason=%s; diagnostic=%s",
            type(exc).__name__,
            exc,
            FATAL_LOG_PATH,
        )
        return 1
    finally:
        instance_lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
