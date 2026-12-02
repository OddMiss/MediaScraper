from pathlib import Path

import pytest
import requests

import storage


class _Response:
    def __init__(self, status: int, chunks: list[bytes | Exception], headers: dict[str, str]) -> None:
        self.status_code = status
        self._chunks = chunks
        self.headers = headers

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            error = requests.exceptions.HTTPError(f"HTTP {self.status_code}")
            error.response = self
            raise error

    def iter_content(self, chunk_size: int):
        for chunk in self._chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


def test_stream_to_file_resumes_after_connection_is_interrupted(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "large.mp4"
    requests_seen = []
    responses = iter(
        [
            _Response(
                200,
                [b"abc", requests.exceptions.ChunkedEncodingError("connection dropped")],
                {"content-length": "6"},
            ),
            _Response(206, [b"def"], {"content-length": "3", "content-range": "bytes 3-5/6"}),
        ]
    )

    def fake_get(url, **kwargs):
        requests_seen.append(kwargs["headers"].copy())
        return next(responses)

    monkeypatch.setattr(storage.requests, "get", fake_get)
    monkeypatch.setattr(storage.time, "sleep", lambda seconds: None)

    storage.stream_to_file("https://cdn.example/large.mp4", target, {"Referer": "https://example.com"})

    assert target.read_bytes() == b"abcdef"
    assert not target.with_name("large.mp4.part").exists()
    assert "Range" not in requests_seen[0]
    assert requests_seen[1]["Range"] == "bytes=3-"
    assert requests_seen[1]["Referer"] == "https://example.com"


def test_stream_to_file_restarts_safely_when_cdn_ignores_range(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "restart.mp4"
    requests_seen = []
    responses = iter(
        [
            _Response(
                200,
                [b"old", requests.exceptions.ChunkedEncodingError("connection dropped")],
                {"content-length": "6"},
            ),
            _Response(200, [b"abcdef"], {"content-length": "6"}),
        ]
    )

    def fake_get(url, **kwargs):
        requests_seen.append(kwargs["headers"].copy())
        return next(responses)

    monkeypatch.setattr(storage.requests, "get", fake_get)
    monkeypatch.setattr(storage.time, "sleep", lambda seconds: None)

    storage.stream_to_file("https://cdn.example/restart.mp4", target)

    assert target.read_bytes() == b"abcdef"
    assert requests_seen[1]["Range"] == "bytes=3-"


def test_stream_to_file_removes_partial_after_non_retryable_failure(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "forbidden.mp4"

    monkeypatch.setattr(
        storage.requests,
        "get",
        lambda *args, **kwargs: _Response(403, [], {"content-length": "0"}),
    )

    with pytest.raises(requests.exceptions.HTTPError):
        storage.stream_to_file("https://cdn.example/forbidden.mp4", target)

    assert not target.with_name("forbidden.mp4.part").exists()


def test_stream_to_file_keeps_partial_after_exhausted_transient_failures(
    monkeypatch, tmp_path: Path
) -> None:
    target = tmp_path / "interrupted.mp4"
    responses = iter(
        [
            _Response(
                200,
                [b"partial", requests.exceptions.ChunkedEncodingError("connection dropped")],
                {"content-length": "99"},
            ),
            *[
                _Response(
                    206,
                    [requests.exceptions.ChunkedEncodingError("connection dropped")],
                    {"content-length": "92"},
                )
                for _ in range(storage.DOWNLOAD_RETRY_ATTEMPTS - 1)
            ],
        ]
    )
    monkeypatch.setattr(storage.requests, "get", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(storage.time, "sleep", lambda seconds: None)

    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        storage.stream_to_file("https://cdn.example/interrupted.mp4", target)

    assert target.with_name("interrupted.mp4.part").read_bytes() == b"partial"
