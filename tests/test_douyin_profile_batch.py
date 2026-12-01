from pathlib import Path
from subprocess import CompletedProcess

import pytest

from douyin_profile_batch import DouyinProfileBatchDownloader, ProfileBatchResult
from douyin_profile_login import has_login_session
from media_types import SourceError


def test_matches_only_douyin_profile_urls() -> None:
    downloader = DouyinProfileBatchDownloader()

    assert downloader.matches("https://www.douyin.com/user/MS4wLjABAAAA-demo")
    assert downloader.matches("https://www.douyin.com/user/self")
    assert not downloader.matches("https://www.douyin.com/video/123456")
    assert not downloader.matches("https://v.douyin.com/example/")
    assert not downloader.matches("https://www.douyin.com.evil.example/user/demo")


def test_normalises_iesdouyin_profile_share_url() -> None:
    url = (
        "https://www.iesdouyin.com/share/user/ignored?sec_uid="
        "MS4wLjABAAAA-profile"
    )

    assert DouyinProfileBatchDownloader().resolve_profile_url(url) == (
        "https://www.douyin.com/user/MS4wLjABAAAA-profile"
    )


def test_login_cookie_detection_requires_a_session_cookie() -> None:
    assert not has_login_session({"ttwid": "visitor", "msToken": "visitor"})
    assert has_login_session({"sessionid": "authenticated"})


def test_batch_config_is_incremental_and_reports_new_videos(monkeypatch, tmp_path: Path) -> None:
    downloader_dir = tmp_path / "downloader"
    downloader_dir.mkdir()
    (downloader_dir / "run.py").touch()
    runtime_dir = tmp_path / "runtime"
    destination = tmp_path / "downloads"
    downloader = DouyinProfileBatchDownloader(downloader_dir, runtime_dir)
    downloader.cookie_path().parent.mkdir(parents=True)
    downloader.cookie_path().write_text(
        '{"sessionid": "session", "UIFID": "uifid"}', encoding="utf-8"
    )

    def fake_run(command, **kwargs):
        config_text = Path(command[-1]).read_text(encoding="utf-8")
        assert "post: 0" in config_text
        assert "post: true" in config_text
        assert "download_pinned: true" in config_text
        assert "auto_cookie: true" in config_text
        assert str((destination / "douyin_profiles").resolve()).replace("\\", "/") in config_text
        assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"
        assert kwargs["env"]["RICH_FORCE_TERMINAL"] == "0"
        video = destination / "douyin_profiles" / "作者_uid" / "post" / "作品.mp4"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"video")
        return CompletedProcess(command, 0, "done", "")

    monkeypatch.setattr("douyin_profile_batch.subprocess.run", fake_run)
    result = downloader.download("https://www.douyin.com/user/MS4wLjABAAAA-demo", destination)

    assert result.files == (
        (destination / "douyin_profiles" / "作者_uid" / "post" / "作品.mp4").resolve(),
    )
    assert downloader.cookie_path() == runtime_dir / "config" / "cookies.json"


def test_login_exit_code_has_clear_error(monkeypatch, tmp_path: Path) -> None:
    downloader_dir = tmp_path / "downloader"
    downloader_dir.mkdir()
    (downloader_dir / "run.py").touch()
    downloader = DouyinProfileBatchDownloader(downloader_dir, tmp_path / "runtime")
    downloader.cookie_path().parent.mkdir(parents=True)
    downloader.cookie_path().write_text(
        '{"sessionid": "session", "UIFID": "uifid"}', encoding="utf-8"
    )
    monkeypatch.setattr(
        "douyin_profile_batch.subprocess.run",
        lambda command, **kwargs: CompletedProcess(command, 3, "", "login required"),
    )

    with pytest.raises(SourceError, match="登录状态失效"):
        downloader.download("https://www.douyin.com/user/MS4wLjABAAAA-demo", tmp_path / "downloads")


def test_numeric_douyin_account_id_fails_without_starting_a_batch(tmp_path: Path) -> None:
    downloader = DouyinProfileBatchDownloader(tmp_path / "missing", tmp_path / "runtime")

    with pytest.raises(SourceError, match="数字号"):
        downloader.download("https://www.douyin.com/user/75049348098", tmp_path / "downloads")


def test_profile_batch_requires_local_douyin_login(tmp_path: Path) -> None:
    downloader_dir = tmp_path / "downloader"
    downloader_dir.mkdir()
    (downloader_dir / "run.py").touch()
    downloader = DouyinProfileBatchDownloader(downloader_dir, tmp_path / "runtime")

    with pytest.raises(SourceError, match="尚未完成抖音登录"):
        downloader.download("https://www.douyin.com/user/MS4wLjABAAAA-demo", tmp_path / "downloads")


def test_bot_routes_profile_link_to_batch_downloader(monkeypatch, tmp_path: Path) -> None:
    import asyncio
    from types import SimpleNamespace

    import bot
    from source_registry import SourceRegistry

    profile_url = "https://www.douyin.com/user/MS4wLjABAAAA-demo"
    video = tmp_path / "douyin_profiles" / "奎妮财经_uid" / "post" / "作品.mp4"

    class FakeProfileBatch:
        @staticmethod
        def matches(url: str) -> bool:
            return url == profile_url

        @staticmethod
        def may_resolve_profile(url: str) -> bool:
            return False

        @staticmethod
        def resolve_profile_url(url: str) -> str | None:
            return url if url == profile_url else None

        @staticmethod
        def has_login_cookie() -> bool:
            return True

        @staticmethod
        def download(url: str, destination: Path) -> ProfileBatchResult:
            assert destination == tmp_path
            video.parent.mkdir(parents=True)
            video.write_bytes(b"video")
            summary = video.parents[1] / "batch_download_summary.txt"
            summary.write_text("完整清单", encoding="utf-8")
            return ProfileBatchResult((video,), (summary,))

    class Status:
        text = ""

        async def edit_text(self, text: str, **kwargs):
            self.text = text
            return self

    class Message:
        text = profile_url
        message_id = 1

        def __init__(self):
            self.status = Status()

        async def reply_text(self, text: str, **kwargs):
            self.status.text = text
            return self.status

    monkeypatch.setattr(bot, "SOURCES", SourceRegistry([]))
    monkeypatch.setattr(bot, "DOUYIN_PROFILE_BATCH", FakeProfileBatch())
    monkeypatch.setattr(bot, "DOWNLOAD_DIR", tmp_path)
    monkeypatch.setattr(bot, "ALLOWED_USER_IDS", set())
    monkeypatch.setattr(bot, "QUEUE_LOCK", asyncio.Lock())
    monkeypatch.setattr(bot, "VIDEO_INDEX", bot.VideoIndex(tmp_path / "video_index.json"))

    message = Message()
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=2),
    )
    asyncio.run(bot.handle_links(update, None))

    assert "本地抖音批量下载器" in message.status.text
    assert "完整清单" in message.status.text
    assert "作品.mp4" not in message.status.text


def test_bot_resolves_profile_share_short_link(monkeypatch, tmp_path: Path) -> None:
    import asyncio
    from types import SimpleNamespace

    import bot
    from source_registry import SourceRegistry

    share_url = "https://v.douyin.com/profile-share/"
    profile_url = "https://www.douyin.com/user/MS4wLjABAAAA-demo"
    video = tmp_path / "douyin_profiles" / "作者_uid" / "post" / "作品.mp4"

    class FakeProfileBatch:
        @staticmethod
        def matches(url: str) -> bool:
            return False

        @staticmethod
        def may_resolve_profile(url: str) -> bool:
            return url == share_url

        @staticmethod
        def resolve_profile_url(url: str) -> str | None:
            return profile_url if url == share_url else None

        @staticmethod
        def has_login_cookie() -> bool:
            return True

        @staticmethod
        def download(url: str, destination: Path) -> ProfileBatchResult:
            assert url == profile_url
            video.parent.mkdir(parents=True)
            video.write_bytes(b"video")
            return ProfileBatchResult((video,))

    class Status:
        text = ""

        async def edit_text(self, text: str, **kwargs):
            self.text = text
            return self

    class Message:
        text = share_url
        message_id = 1

        def __init__(self):
            self.status = Status()

        async def reply_text(self, text: str, **kwargs):
            self.status.text = text
            return self.status

    monkeypatch.setattr(bot, "SOURCES", SourceRegistry([]))
    monkeypatch.setattr(bot, "DOUYIN_PROFILE_BATCH", FakeProfileBatch())
    monkeypatch.setattr(bot, "DOWNLOAD_DIR", tmp_path)
    monkeypatch.setattr(bot, "ALLOWED_USER_IDS", set())
    monkeypatch.setattr(bot, "QUEUE_LOCK", asyncio.Lock())
    monkeypatch.setattr(bot, "VIDEO_INDEX", bot.VideoIndex(tmp_path / "video_index.json"))

    message = Message()
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=2),
    )
    asyncio.run(bot.handle_links(update, None))

    assert "本地抖音批量下载器" in message.status.text


def test_bot_prompts_for_login_only_when_profile_batch_needs_it(monkeypatch, tmp_path: Path) -> None:
    import asyncio
    from types import SimpleNamespace

    import bot
    from source_registry import SourceRegistry

    profile_url = "https://www.douyin.com/user/MS4wLjABAAAA-demo"

    class FakeProfileBatch:
        @staticmethod
        def matches(url: str) -> bool:
            return url == profile_url

        @staticmethod
        def may_resolve_profile(url: str) -> bool:
            return False

        @staticmethod
        def resolve_profile_url(url: str) -> str | None:
            return url if url == profile_url else None

        @staticmethod
        def has_login_cookie() -> bool:
            return False

        @staticmethod
        def download(url: str, destination: Path) -> ProfileBatchResult:
            raise AssertionError("download must not start before login")

    class Message:
        text = profile_url
        message_id = 1

        def __init__(self):
            self.replies: list[tuple[str, object]] = []

        async def reply_text(self, text: str, **kwargs):
            self.replies.append((text, kwargs.get("reply_markup")))
            return SimpleNamespace(edit_text=None)

    monkeypatch.setattr(bot, "SOURCES", SourceRegistry([]))
    monkeypatch.setattr(bot, "DOUYIN_PROFILE_BATCH", FakeProfileBatch())
    monkeypatch.setattr(bot, "DOWNLOAD_DIR", tmp_path)
    monkeypatch.setattr(bot, "ALLOWED_USER_IDS", set())

    message = Message()
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=2),
    )
    asyncio.run(bot.handle_links(update, None))

    assert len(message.replies) == 1
    text, markup = message.replies[0]
    assert "尚未登录" in text
    assert markup.inline_keyboard[0][0].callback_data == "douyin_login:manual"
    assert markup.inline_keyboard[0][1].callback_data == "douyin_login:auto"
