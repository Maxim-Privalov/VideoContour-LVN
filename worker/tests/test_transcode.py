import shutil
import subprocess
from pathlib import Path

import pytest

from app import transcode as t


def test_plan_no_upscale():
    assert [r.height for r in t.plan_renditions(1920, 1080)] == [1080, 720, 480, 360]
    assert [r.height for r in t.plan_renditions(1280, 720)] == [720, 480, 360]
    assert [r.height for r in t.plan_renditions(320, 240)] == [240]


def test_even_width():
    for r in t.plan_renditions(1000, 563):
        assert r.width % 2 == 0 and r.height % 2 == 0


def test_master_playlist():
    m = t.build_master_playlist(t.plan_renditions(1280, 720))
    assert m.startswith("#EXTM3U") and "720p/index.m3u8" in m and "RESOLUTION=1280x720" in m


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.parametrize("audio", [True, False])
def test_end_to_end_transcode(tmp_path: Path, audio: bool):
    src = tmp_path / "in.mp4"
    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=25:duration=9"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=9", "-c:a", "aac"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)]
    subprocess.run(cmd, check=True, capture_output=True)

    info = t.probe(src)
    assert (info.width, info.height, info.has_audio) == (1280, 720, audio)
    assert 8 < info.duration < 10

    rends = t.plan_renditions(info.width, info.height)
    for r in rends:
        t.run_ffmpeg(t.build_ffmpeg_cmd(src, tmp_path / "out" / r.name, r, info.has_audio), timeout=120)
        assert (tmp_path / "out" / r.name / "index.m3u8").exists()
        assert len(list((tmp_path / "out" / r.name).glob("seg_*.ts"))) >= 2


def test_probe_rejects_garbage(tmp_path: Path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video at all" * 100)
    with pytest.raises(t.ProbeError):
        t.probe(bad)
