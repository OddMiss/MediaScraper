from types import SimpleNamespace

import pytest

from bilibili_client import Bili23Client, BilibiliError, ParseDockClient, TapSaveClient


def _response(payload, *, url="https://www.bilibili.com/video/BV1kF411f7xK/"):
    return SimpleNamespace(
        url=url,
        json=lambda: payload,
        raise_for_status=lambda: None,
    )


def test_bili23_client_resolves_bvid_from_collection_url_and_uses_first_page(monkeypatch) -> None:
    client = Bili23Client()
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        if url.startswith("https://www.bilibili.com/list/"):
            return _response({}, url="https://www.bilibili.com/list/ml1?bvid=BV1kF411f7xK")
        if url == client.VIEW_URL:
            return _response(
                {
                    "code": 0,
                    "data": {"title": "测试作品", "cid": 100, "pages": [{"cid": 100}]},
                }
            )
        if url == client.PLAY_URL:
            return _response(
                {
                    "code": 0,
                    "data": {"quality": 64, "durl": [{"url": "https://cdn.example/video.mp4"}]},
                }
            )
        raise AssertionError(url)

    monkeypatch.setattr(client.session, "get", fake_get)
    result = client.parse("https://www.bilibili.com/list/ml1?oid=1&bvid=BV1kF411f7xK")

    assert result.title == "测试作品"
    assert result.url == "https://cdn.example/video.mp4"
    assert result.provider == "B站公开播放接口（Bili23 方案）"
    assert calls[1][1]["params"]["cid"] == 100


def test_bili23_client_uses_requested_part_number(monkeypatch) -> None:
    client = Bili23Client()

    def fake_get(url, **kwargs):
        if url.startswith("https://www.bilibili.com/video/"):
            return _response({}, url=url)
        if url == client.VIEW_URL:
            return _response(
                {
                    "code": 0,
                    "data": {
                        "title": "多分P",
                        "cid": 100,
                        "pages": [{"cid": 100}, {"cid": 200}],
                    },
                }
            )
        assert kwargs["params"]["cid"] == 200
        return _response(
            {"code": 0, "data": {"durl": [{"url": "https://cdn.example/p2.mp4"}]}}
        )

    monkeypatch.setattr(client.session, "get", fake_get)
    assert client.parse("https://www.bilibili.com/video/BV1kF411f7xK?p=2").url.endswith("p2.mp4")


def test_bili23_client_rejects_segmented_stream(monkeypatch) -> None:
    client = Bili23Client()

    def fake_get(url, **kwargs):
        if url.startswith("https://www.bilibili.com/video/"):
            return _response({}, url=url)
        if url == client.VIEW_URL:
            return _response({"code": 0, "data": {"title": "分段", "cid": 100}})
        return _response(
            {"code": 0, "data": {"durl": [{"url": "https://cdn.example/1.mp4"}, {"url": "https://cdn.example/2.mp4"}]}}
        )

    monkeypatch.setattr(client.session, "get", fake_get)
    with pytest.raises(BilibiliError, match="分段媒体"):
        client.parse("https://www.bilibili.com/video/BV1kF411f7xK")


def test_parsedock_selects_largest_available_audio_video_mp4() -> None:
    result = ParseDockClient._video(
        {
            "result": {
                "title": "备用结果",
                "formats": [
                    {"delivery_type": "direct", "track_type": "video", "container": "mp4", "source_url": "https://cdn.example/video-only.mp4"},
                    {"delivery_type": "direct", "track_type": "audio_video", "container": "mp4", "height": 480, "file_size": 30, "source_url": "https://cdn.example/sd.mp4"},
                    {"delivery_type": "direct", "track_type": "audio_video", "container": "mp4", "height": 720, "file_size": 20, "source_url": "https://cdn.example/hd.mp4"},
                ],
            }
        }
    )
    assert result.url == "https://cdn.example/hd.mp4"
    assert result.provider == "ParseDock"
    assert result.provider_notice == "已切换到备用获取源：ParseDock。"


def test_tapsave_client_reads_direct_video_from_openapi_response(monkeypatch) -> None:
    observed = {}

    def fake_post(url, **kwargs):
        observed.update({"url": url, **kwargs})
        return _response(
            {
                "code": 200,
                "data": {
                    "resultCode": 0,
                    "title": "TapSave 作品",
                    "videoList": [{"url": "https://cdn.example/tapsave.mp4"}],
                },
            }
        )

    monkeypatch.setattr("bilibili_client.requests.post", fake_post)
    result = TapSaveClient("secret-key").parse("https://www.bilibili.com/video/BV1kF411f7xK")

    assert observed["url"] == TapSaveClient.API_URL
    assert observed["headers"]["X-API-Key"] == "secret-key"
    assert result.url == "https://cdn.example/tapsave.mp4"
    assert result.provider == "TapSave OpenAPI"
