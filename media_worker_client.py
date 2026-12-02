"""Parent-side client for the isolated one-link media download worker."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from media_types import DownloadedMedia, MediaKind, SourceError, TransientSourceError

LOGGER = logging.getLogger(__name__)
SCRIPT_DIR = Path(__file__).resolve().parent
WORKER_SCRIPT = SCRIPT_DIR / "media_worker.py"
WORKER_RUNTIME_DIR = SCRIPT_DIR / "runtime" / "media_workers"
WORKER_RETRY_ATTEMPTS = 3
WORKER_RETRY_DELAY_SECONDS = 3
TRANSIENT_SOURCE_RETRY_ATTEMPTS = 6
TRANSIENT_SOURCE_RETRY_DELAY_SECONDS = 10


def download_in_worker(
    url: str,
    destination: Path,
    title_hint: str | None = None,
    *,
    task_id: str | None = None,
) -> list[DownloadedMedia]:
    """Download one link outside the Telegram process.

    A forced process exit, native dependency fault, or other worker-only crash
    cannot take down the bot. Its result and stderr are retained in ``runtime``
    so a later failure has concrete diagnostic evidence.
    """
    worker_id = task_id or uuid.uuid4().hex
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    work_dir = WORKER_RUNTIME_DIR / f"{stamp}_{worker_id}"
    work_dir.mkdir(parents=True, exist_ok=True)
    request_path = work_dir / "request.json"
    result_path = work_dir / "result.json"
    log_path = work_dir / "worker.log"
    _write_json(
        request_path,
        {
            "task_id": worker_id,
            "url": url,
            "destination": str(destination.resolve()),
            "title_hint": title_hint,
            "result_path": str(result_path.resolve()),
            "log_path": str(log_path.resolve()),
        },
    )

    for attempt in range(1, TRANSIENT_SOURCE_RETRY_ATTEMPTS + 1):
        result_path.unlink(missing_ok=True)
        completed = _run_worker(request_path, log_path)
        payload = _read_result(result_path)
        if payload is not None:
            status = payload.get("status")
            if status == "success":
                return _deserialize_media(payload.get("media"), destination)
            if status == "transient_source_error":
                reason = str(payload.get("reason") or "下载连接暂时中断。")
                if attempt < TRANSIENT_SOURCE_RETRY_ATTEMPTS:
                    delay = TRANSIENT_SOURCE_RETRY_DELAY_SECONDS * attempt
                    LOGGER.warning(
                        "Media worker reported a temporary source failure task_id=%s "
                        "attempt=%d/%d reason=%s; retrying in %s seconds.",
                        worker_id,
                        attempt,
                        TRANSIENT_SOURCE_RETRY_ATTEMPTS,
                        reason,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise TransientSourceError(
                    f"下载连接多次中断，已保留断点文件等待后续恢复：{reason}"
                )
            reason = str(payload.get("reason") or "下载子进程没有提供失败原因。")
            if status == "source_error":
                raise SourceError(reason)
            raise SourceError(f"下载子进程异常：{reason}（诊断：{log_path}）")

        detail = (
            f"下载子进程异常结束 exit_code={completed.returncode} "
            f"attempt={attempt}/{WORKER_RETRY_ATTEMPTS} diagnostic={log_path}"
        )
        LOGGER.warning("%s", detail)
        if attempt < WORKER_RETRY_ATTEMPTS:
            time.sleep(WORKER_RETRY_DELAY_SECONDS * attempt)
            continue
        raise SourceError(f"{detail}。已保留子进程诊断记录。")

    raise AssertionError("Worker retry loop exited unexpectedly")


def _run_worker(request_path: Path, log_path: Path) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            [sys.executable, str(WORKER_SCRIPT), str(request_path)],
            cwd=SCRIPT_DIR,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        _append_launcher_log(log_path, f"Could not start worker: {exc}")
        return subprocess.CompletedProcess([], returncode=-1, stdout="", stderr=str(exc))
    _append_launcher_log(
        log_path,
        "Worker process exited "
        f"exit_code={completed.returncode}\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
    )
    return completed


def _append_launcher_log(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(f"\n[{datetime.now().isoformat()}] {text}\n")


def _read_result(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _deserialize_media(raw_media: object, destination: Path) -> list[DownloadedMedia]:
    if not isinstance(raw_media, list) or not raw_media:
        raise SourceError("下载子进程未返回有效文件列表。")
    destination_root = destination.resolve()
    media: list[DownloadedMedia] = []
    for raw in raw_media:
        if not isinstance(raw, dict):
            raise SourceError("下载子进程返回的文件信息无效。")
        try:
            path = Path(str(raw["path"])).resolve()
            path.relative_to(destination_root)
            if not path.is_file():
                raise ValueError("media file does not exist")
            media.append(
                DownloadedMedia(
                    kind=MediaKind(str(raw["kind"])),
                    path=path,
                    title=str(raw["title"]),
                    source_url=str(raw["source_url"]),
                    provider=str(raw.get("provider") or "未注明"),
                    provider_notice=_optional_text(raw.get("provider_notice")),
                    notice=_optional_text(raw.get("notice")),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise SourceError(f"下载子进程返回无效文件信息：{exc}") from exc
    return media


def _optional_text(value: object) -> str | None:
    return str(value) if value is not None else None


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(path)
