from pathlib import Path
from types import SimpleNamespace

import pytest

from mp3_converter import Mp3ConversionError, Mp3Converter


def test_mp3_converter_uses_ffmpeg_and_atomically_renames_output(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "作品.mp4"
    source.write_bytes(b"video")
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        Path(command[-1]).write_bytes(b"ID3" + b"audio")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr("mp3_converter.shutil.which", lambda executable: "C:/ffmpeg.exe")
    monkeypatch.setattr("mp3_converter.subprocess.run", fake_run)

    output = Mp3Converter().convert(source)

    assert output == tmp_path / "作品.mp3"
    assert output.read_bytes().startswith(b"ID3")
    assert not (tmp_path / "作品.part.mp3").exists()
    assert commands[0][0] == "C:/ffmpeg.exe"
    assert commands[0][commands[0].index("-map") + 1] == "0:a:0"


def test_mp3_converter_does_not_overwrite_a_same_named_audio(tmp_path: Path) -> None:
    source = tmp_path / "作品.mp4"
    source.write_bytes(b"video")
    source.with_suffix(".mp3").write_bytes(b"existing")

    with pytest.raises(Mp3ConversionError, match="同名 MP3"):
        Mp3Converter("C:/ffmpeg.exe").convert(source)
