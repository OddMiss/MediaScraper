import asyncio
from pathlib import Path
from types import SimpleNamespace

import bot
from download_index import DownloadIndex
from media_types import DownloadedMedia, MediaKind
from mp3_converter import Mp3ConversionError
from mp3_convert_index import Mp3ConvertIndex
from source_registry import SourceRegistry
from video_index import VideoIndex


class _VideoSource:
    name = "demo_video"
    hosts = {"video.example"}

    def matches(self, url: str) -> bool:
        return "video.example" in url

    def download(self, url: str, destination: Path, title_hint: str | None = None):
        target = destination / "新视频.mp4"
        target.write_bytes(b"video")
        return [DownloadedMedia(MediaKind.VIDEO, target, "新视频", url, "测试来源")]


class _Status:
    text = ""
    parse_mode = None

    async def edit_text(self, text: str, **kwargs):
        self.text = text
        self.parse_mode = kwargs.get("parse_mode")
        return self


class _Message:
    message_id = 1

    def __init__(self, text: str) -> None:
        self.text = text
        self.status = _Status()

    async def reply_text(self, text: str, **kwargs):
        self.status.text = text
        self.status.parse_mode = kwargs.get("parse_mode")
        return self.status


def _configure_indexes(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(bot, "DOWNLOAD_DIR", tmp_path)
    monkeypatch.setattr(bot, "DOWNLOAD_INDEX", DownloadIndex(tmp_path / "index.json"))
    monkeypatch.setattr(bot, "VIDEO_INDEX", VideoIndex(tmp_path / "video_index.json"))
    monkeypatch.setattr(bot, "MP3_CONVERT_INDEX", Mp3ConvertIndex(tmp_path / "mp3_convert_index.json"))
    monkeypatch.setattr(bot, "ALLOWED_USER_IDS", set())
    monkeypatch.setattr(bot, "QUEUE_LOCK", asyncio.Lock())
    monkeypatch.setattr(bot, "MP3_QUEUE_LOCK", asyncio.Lock())
    monkeypatch.setattr(bot, "FFMPEG_INSTALL_LOCK", asyncio.Lock())


def test_new_video_download_result_includes_copyable_video_id(monkeypatch, tmp_path: Path) -> None:
    _configure_indexes(monkeypatch, tmp_path)
    monkeypatch.setattr(bot, "SOURCES", SourceRegistry([_VideoSource()]))
    monkeypatch.setattr(
        bot,
        "download_in_worker",
        lambda url, destination, title_hint=None, **_kwargs: bot.SOURCES.download(
            url, destination, title_hint
        ),
    )
    message = _Message("https://video.example/one")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=2),
    )

    asyncio.run(bot.handle_links(update, None))

    assert "视频 ID：<code>V-" in message.status.text
    assert message.status.parse_mode == "HTML"
    assert len(bot.VIDEO_INDEX._read()["videos"]) == 1


def test_mp3_command_converts_once_and_uses_index_to_skip_duplicates(monkeypatch, tmp_path: Path) -> None:
    _configure_indexes(monkeypatch, tmp_path)
    source = tmp_path / "新视频.mp4"
    source.write_bytes(b"video")
    video_id = bot.VIDEO_INDEX.add(source)
    calls = []

    class FakeConverter:
        def convert(self, video_path: Path) -> Path:
            calls.append(video_path)
            output = video_path.with_suffix(".mp3")
            output.write_bytes(b"mp3")
            return output

    monkeypatch.setattr(bot, "Mp3Converter", FakeConverter)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=2),
    )
    first_message = _Message(f"/mp3 {video_id}")
    update.effective_message = first_message
    context = SimpleNamespace(args=[video_id])

    asyncio.run(bot.handle_mp3(update, context))

    assert calls == [source]
    assert "MP3 转换完成" in first_message.status.text
    assert (tmp_path / "新视频.mp3").is_file()

    second_message = _Message(f"/mp3 {video_id}")
    update.effective_message = second_message
    asyncio.run(bot.handle_mp3(update, context))

    assert calls == [source]
    assert "已转换，已跳过" in second_message.status.text


def test_mp3_without_ffmpeg_never_blocks_normal_downloads_or_installs(monkeypatch, tmp_path: Path) -> None:
    _configure_indexes(monkeypatch, tmp_path)
    source = tmp_path / "新视频.mp4"
    source.write_bytes(b"video")
    video_id = bot.VIDEO_INDEX.add(source)

    class MissingConverter:
        def convert(self, video_path: Path) -> Path:
            raise Mp3ConversionError("未找到 FFmpeg。请安装 FFmpeg 并加入 PATH 后重启机器人。")

    monkeypatch.setattr(bot, "Mp3Converter", MissingConverter)
    message = _Message(f"/mp3 {video_id}")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=2),
    )

    asyncio.run(bot.handle_mp3(update, SimpleNamespace(args=[video_id])))

    assert "普通视频下载不受影响" in message.status.text
    assert "/ffmpeg self" in message.status.text
    assert bot.MP3_QUEUE_LOCK is not bot.QUEUE_LOCK
