import json
import subprocess
from pathlib import Path

import pytest

import media_worker_client
from media_types import MediaKind, SourceError, TransientSourceError


def test_worker_client_returns_verified_media(monkeypatch, tmp_path: Path) -> None:
    destination = tmp_path / "downloads"
    destination.mkdir()
    target = destination / "video.mp4"
    target.write_bytes(b"video")

    def fake_run(request_path: Path, log_path: Path) -> subprocess.CompletedProcess[str]:
        request = json.loads(request_path.read_text(encoding="utf-8"))
        Path(request["result_path"]).write_text(
            json.dumps(
                {
                    "status": "success",
                    "media": [
                        {
                            "kind": "video",
                            "path": str(target),
                            "title": "video",
                            "source_url": request["url"],
                            "provider": "test provider",
                            "provider_notice": None,
                            "notice": None,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess([], returncode=0, stdout="", stderr="")

    monkeypatch.setattr(media_worker_client, "WORKER_RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr(media_worker_client, "_run_worker", fake_run)

    media = media_worker_client.download_in_worker(
        "https://example.test/video", destination, task_id="task-1"
    )

    assert len(media) == 1
    assert media[0].kind == MediaKind.VIDEO
    assert media[0].path == target.resolve()


def test_worker_client_retries_a_terminated_worker(monkeypatch, tmp_path: Path) -> None:
    destination = tmp_path / "downloads"
    destination.mkdir()
    calls = 0

    def fake_run(request_path: Path, log_path: Path) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess([], returncode=-1, stdout="", stderr="")

    monkeypatch.setattr(media_worker_client, "WORKER_RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr(media_worker_client, "WORKER_RETRY_ATTEMPTS", 2)
    monkeypatch.setattr(media_worker_client, "_run_worker", fake_run)
    monkeypatch.setattr(media_worker_client.time, "sleep", lambda _seconds: None)

    with pytest.raises(SourceError, match="exit_code=-1"):
        media_worker_client.download_in_worker(
            "https://example.test/video", destination, task_id="task-1"
        )

    assert calls == 2


def test_worker_client_rejects_a_file_outside_download_folder(
    monkeypatch, tmp_path: Path
) -> None:
    destination = tmp_path / "downloads"
    destination.mkdir()
    foreign_file = tmp_path / "foreign.mp4"
    foreign_file.write_bytes(b"video")

    def fake_run(request_path: Path, log_path: Path) -> subprocess.CompletedProcess[str]:
        request = json.loads(request_path.read_text(encoding="utf-8"))
        Path(request["result_path"]).write_text(
            json.dumps(
                {
                    "status": "success",
                    "media": [
                        {
                            "kind": "video",
                            "path": str(foreign_file),
                            "title": "foreign",
                            "source_url": request["url"],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess([], returncode=0, stdout="", stderr="")

    monkeypatch.setattr(media_worker_client, "WORKER_RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr(media_worker_client, "_run_worker", fake_run)

    with pytest.raises(SourceError, match="无效文件信息"):
        media_worker_client.download_in_worker(
            "https://example.test/video", destination, task_id="task-1"
        )


def test_worker_client_retries_a_transient_source_error(monkeypatch, tmp_path: Path) -> None:
    destination = tmp_path / "downloads"
    destination.mkdir()
    target = destination / "video.mp4"
    target.write_bytes(b"video")
    calls = 0

    def fake_run(request_path: Path, log_path: Path) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        request = json.loads(request_path.read_text(encoding="utf-8"))
        result = (
            {"status": "transient_source_error", "reason": "connection dropped"}
            if calls == 1
            else {
                "status": "success",
                "media": [
                    {
                        "kind": "video",
                        "path": str(target),
                        "title": "video",
                        "source_url": request["url"],
                    }
                ],
            }
        )
        Path(request["result_path"]).write_text(json.dumps(result), encoding="utf-8")
        return subprocess.CompletedProcess([], returncode=0, stdout="", stderr="")

    monkeypatch.setattr(media_worker_client, "WORKER_RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr(media_worker_client, "_run_worker", fake_run)
    monkeypatch.setattr(media_worker_client.time, "sleep", lambda _seconds: None)

    media = media_worker_client.download_in_worker(
        "https://example.test/video", destination, task_id="task-1"
    )

    assert calls == 2
    assert media[0].path == target.resolve()
