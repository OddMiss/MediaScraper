from pathlib import Path
from types import SimpleNamespace

import pytest

from bilibili_source import BilibiliSource
from media_types import MediaKind, SourceError, TransientSourceError


def test_bilibili_source_matches_only_supported_domains() -> None:
    source = BilibiliSource()
    assert source.matches("https://www.bilibili.com/video/BV1kF411f7xK")
    assert source.matches("https://b23.tv/abc")
    assert source.matches("https://www.bilibili.tv/en/video/1")
    assert not source.matches("https://not-bilibili.com/video/BV1kF411f7xK")


def test_bilibili_source_downloads_primary_result(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "bilibili_source.Bili23Client",
        lambda: SimpleNamespace(
            parse=lambda url: SimpleNamespace(
                title="B站作品",
                url="https://cdn.example/video.mp4",
                provider="B站公开播放接口（Bili23 方案）",
                provider_notice=None,
            )
        ),
    )
    monkeypatch.setattr("bilibili_source.ParseDockClient", lambda: pytest.fail("fallback should not run"))
    monkeypatch.setattr("bilibili_source.stream_to_file", lambda url, target, **kwargs: target.write_bytes(b"mp4"))

    media = BilibiliSource().download("https://www.bilibili.com/video/BV1kF411f7xK", tmp_path)

    assert len(media) == 1
    assert media[0].kind == MediaKind.VIDEO
    assert media[0].path.name == "B站作品.mp4"
    assert media[0].provider == "B站公开播放接口（Bili23 方案）"


def test_bilibili_source_uses_parsedock_after_primary_failure(monkeypatch, tmp_path: Path) -> None:
    class BrokenPrimary:
        def parse(self, url):
            from bilibili_client import BilibiliError

            raise BilibiliError("公开接口暂不可用")

    monkeypatch.setattr("bilibili_source.Bili23Client", BrokenPrimary)
    monkeypatch.setattr(
        "bilibili_source.ParseDockClient",
        lambda: SimpleNamespace(
            parse=lambda url: SimpleNamespace(
                title="ParseDock 作品",
                url="https://cdn.example/fallback.mp4",
                provider="ParseDock",
                provider_notice="已切换到备用获取源：ParseDock。",
            )
        ),
    )
    monkeypatch.setattr("bilibili_source.stream_to_file", lambda url, target, **kwargs: target.write_bytes(b"mp4"))

    media = BilibiliSource().download("https://b23.tv/abc", tmp_path)

    assert media[0].provider == "ParseDock"
    assert media[0].provider_notice == "已切换到备用获取源：ParseDock。"


def test_bilibili_source_rejects_unrelated_url(tmp_path: Path) -> None:
    with pytest.raises(SourceError, match="仅支持 B站"):
        BilibiliSource().download("https://example.com/video", tmp_path)


def test_bilibili_source_retries_primary_after_transient_media_drop(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "bilibili_source.Bili23Client",
        lambda: SimpleNamespace(
            parse=lambda url: SimpleNamespace(
                title="B站作品",
                url="https://cdn.example/video.mp4",
                provider="B站公开播放接口（Bili23 方案）",
                provider_notice=None,
            )
        ),
    )
    monkeypatch.setattr(
        "bilibili_source.ParseDockClient",
        lambda: pytest.fail("temporary CDN failures should not switch providers"),
    )
    import requests

    monkeypatch.setattr(
        "bilibili_source.stream_to_file",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            requests.exceptions.ChunkedEncodingError("connection dropped")
        ),
    )

    with pytest.raises(TransientSourceError, match="媒体连接暂时中断"):
        BilibiliSource().download("https://www.bilibili.com/video/BV1kF411f7xK", tmp_path)
