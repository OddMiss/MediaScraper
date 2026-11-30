from types import SimpleNamespace

from ffmpeg_installer import FfmpegInstaller


def test_ffmpeg_auto_installer_uses_winget_only_after_explicit_call(monkeypatch) -> None:
    commands = []

    def fake_which(name: str):
        return {"ffmpeg": None, "winget": "C:/Windows/System32/winget.exe"}[name]

    def fake_run(command, **kwargs):
        commands.append((command, kwargs))
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr("ffmpeg_installer.shutil.which", fake_which)
    monkeypatch.setattr("ffmpeg_installer.subprocess.run", fake_run)

    FfmpegInstaller().install()

    assert commands[0][0][0].endswith("winget.exe")
    assert commands[0][0][1:4] == ["install", "--id", "Gyan.FFmpeg.Shared"]
    assert "--disable-interactivity" in commands[0][0]
