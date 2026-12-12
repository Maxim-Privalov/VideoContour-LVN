import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

HLS_SEGMENT_SECONDS = 4
MAX_DURATION_SEC = 4 * 3600
LADDER = [(1080, 5000, 128), (720, 2800, 128), (480, 1400, 96), (360, 800, 96)]


class ProbeError(Exception):
    pass


@dataclass
class SourceInfo:
    duration: float
    width: int
    height: int
    has_audio: bool


@dataclass
class Rendition:
    height: int
    width: int
    v_kbps: int
    a_kbps: int

    @property
    def name(self) -> str:
        return f"{self.height}p"

    @property
    def bandwidth(self) -> int:
        return int((self.v_kbps + self.a_kbps) * 1000 * 1.1)


def probe(path: Path, timeout: int = 60) -> SourceInfo:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True).stdout
        data = json.loads(out)
    except subprocess.CalledProcessError as exc:
        raise ProbeError(f"ffprobe не смог прочитать файл: {exc.stderr[-500:]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProbeError("ffprobe timeout") from exc

    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if video is None:
        raise ProbeError("В файле нет видеопотока")
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    if width <= 0 or height <= 0:
        raise ProbeError("Не удалось определить разрешение")
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    if duration <= 0:
        raise ProbeError("Не удалось определить длительность")
    if duration > MAX_DURATION_SEC:
        raise ProbeError(f"Видео слишком длинное: {duration:.0f}s > {MAX_DURATION_SEC}s")
    has_audio = any(s.get("codec_type") == "audio" for s in data["streams"])
    return SourceInfo(duration=duration, width=width, height=height, has_audio=has_audio)


def plan_renditions(src_w: int, src_h: int) -> list[Rendition]:
    steps = [(h, v, a) for h, v, a in LADDER if h <= src_h]
    if not steps:
        steps = [(src_h - src_h % 2, LADDER[-1][1], LADDER[-1][2])]
    result = []
    for h, v, a in steps:
        w = round(src_w * h / src_h / 2) * 2
        result.append(Rendition(height=h, width=max(w, 2), v_kbps=v, a_kbps=a))
    return result


def build_ffmpeg_cmd(src: Path, out_dir: Path, r: Rendition, has_audio: bool) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-nostdin", "-i", str(src),
        "-map", "0:v:0",
    ]
    if has_audio:
        cmd += ["-map", "0:a:0"]
    cmd += [
        "-vf", f"scale={r.width}:{r.height}",
        "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "main", "-pix_fmt", "yuv420p",
        "-b:v", f"{r.v_kbps}k", "-maxrate", f"{int(r.v_kbps * 1.07)}k", "-bufsize", f"{r.v_kbps * 2}k",
        "-sc_threshold", "0",
        "-force_key_frames", f"expr:gte(t,n_forced*{HLS_SEGMENT_SECONDS})",
    ]
    if has_audio:
        cmd += ["-c:a", "aac", "-b:a", f"{r.a_kbps}k", "-ac", "2"]
    cmd += [
        "-f", "hls", "-hls_time", str(HLS_SEGMENT_SECONDS), "-hls_playlist_type", "vod",
        "-hls_segment_filename", str(out_dir / "seg_%05d.ts"),
        str(out_dir / "index.m3u8"),
    ]
    return cmd


def run_ffmpeg(cmd: list[str], timeout: int) -> None:
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"ffmpeg завершился с кодом {exc.returncode}: {exc.stderr[-1500:]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ffmpeg timeout {timeout}s") from exc


def build_master_playlist(renditions: list[Rendition]) -> str:
    lines = ["#EXTM3U", "#EXT-X-VERSION:3"]
    for r in sorted(renditions, key=lambda x: -x.height):
        lines.append(f"#EXT-X-STREAM-INF:BANDWIDTH={r.bandwidth},RESOLUTION={r.width}x{r.height},NAME=\"{r.name}\"")
        lines.append(f"{r.name}/index.m3u8")
    return "\n".join(lines) + "\n"
