import json
from pathlib import Path

from mp3_convert_index import Mp3ConvertIndex
from video_index import VideoIndex


def test_video_index_assigns_unique_ids_only_to_newly_registered_files(tmp_path: Path) -> None:
    video = tmp_path / "nested" / "作品.mp4"
    video.parent.mkdir()
    video.write_bytes(b"video")
    index = VideoIndex(tmp_path / "video_index.json")

    video_id = index.add(video)

    assert VideoIndex.normalize(video_id.lower()) == video_id
    assert index.file_for(video_id) == video
    payload = json.loads((tmp_path / "video_index.json").read_text(encoding="utf-8"))
    assert payload["videos"][video_id]["file"] == "nested/作品.mp4"
    assert index.file_for("V-0000000000") is None


def test_mp3_convert_index_records_and_removes_stale_conversion(tmp_path: Path) -> None:
    source = tmp_path / "作品.mp4"
    output = tmp_path / "作品.mp3"
    source.write_bytes(b"video")
    output.write_bytes(b"mp3")
    index = Mp3ConvertIndex(tmp_path / "mp3_convert_index.json")

    index.record("V-0123456789", source, output)

    assert index.output_for("V-0123456789") == output
    index.discard("V-0123456789")
    assert index.output_for("V-0123456789") is None
