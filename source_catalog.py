"""Central registry of normal single-link media sources."""

from __future__ import annotations

from bilibili_source import BilibiliSource
from douyin_source import DouyinSource
from inmp3_source import InMp3Source
from netease_music_source import NeteaseMusicSource
from pipixia_source import PipixiaSource
from source_registry import SourceRegistry
from tiktok_source import TikTokSource
from x_twitter_source import XTwitterSource
from xiaohongshu_source import XiaohongshuSource


def create_source_registry() -> SourceRegistry:
    """Create a fresh plugin registry for a bot or isolated worker process."""
    return SourceRegistry(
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
