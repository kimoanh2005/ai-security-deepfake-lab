"""Tiền xử lý video cho Lab Deepfake (TV2): metadata + trích khung hình bằng ffmpeg.

Quy tắc (SPEC 5.4, INT-01): không import `app.api`, `app.models`, `app.jobs`; không chạm CSDL.
`subprocess.run([...], timeout=...)`, không `shell=True`; đường dẫn đầu vào do orchestrator đã dựng bằng
`safe_storage_path`, đầu ra nằm trong `storage/experiments/<experiment_id>/`.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.services.base import LabRunError

MAX_FRAME_WIDTH = 1280  # giới hạn bề rộng ảnh khung hình để không phình ổ đĩa


class ExtractionError(RuntimeError):
    """Tệp video không đọc/trích được (không phải lỗi phụ thuộc hay hết giờ)."""


@dataclass(frozen=True)
class VideoMeta:
    duration_s: float
    fps: float | None
    width: int | None
    height: int | None
    codec: str | None
    has_audio: bool


def _exe(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise LabRunError("DEP_UNAVAILABLE", f"{name} chưa được cài trên máy chủ.")
    return path


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise LabRunError("JOB_TIMEOUT", f"{Path(cmd[0]).name} quá thời gian {timeout:g}s.") from exc


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _fps(v) -> float | None:
    if isinstance(v, str) and "/" in v:
        a, _, b = v.partition("/")
        na, nb = _num(a), _num(b)
        return round(na / nb, 3) if na is not None and nb else None
    n = _num(v)
    return round(n, 3) if n else None


def probe_meta(video: Path, timeout: float) -> VideoMeta:
    cmd = [_exe("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(video)]
    proc = _run(cmd, timeout)
    if proc.returncode != 0:
        raise ExtractionError("ffprobe không đọc được video.")
    try:
        data = json.loads(proc.stdout or b"{}")
    except ValueError as exc:
        raise ExtractionError("ffprobe trả dữ liệu không hợp lệ.") from exc
    streams = data.get("streams", []) if isinstance(data, dict) else []
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise ExtractionError("Tệp không có luồng video.")
    duration = _num((data.get("format") or {}).get("duration")) or _num(video_stream.get("duration"))
    if duration is None or duration <= 0:
        raise ExtractionError("Không xác định được độ dài video.")
    width, height = video_stream.get("width"), video_stream.get("height")
    codec = video_stream.get("codec_name")
    return VideoMeta(
        duration_s=round(duration, 3),
        fps=_fps(video_stream.get("avg_frame_rate")) or _fps(video_stream.get("r_frame_rate")),
        width=width if isinstance(width, int) else None,
        height=height if isinstance(height, int) else None,
        codec=codec if isinstance(codec, str) else None,
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
    )


def _ffmpeg(video: Path, out_dir: Path, args: list[str], timeout: float) -> None:
    pattern = str(out_dir / "%06d.jpg")
    scale = f"scale=w='min({MAX_FRAME_WIDTH},iw)':h=-2"
    cmd = [_exe("ffmpeg"), "-v", "error", "-nostdin", "-y", "-i", str(video), "-an", "-sn",
           "-vf", ",".join([*args, scale]), "-q:v", "3", pattern]
    proc = _run(cmd, timeout)
    if proc.returncode != 0:
        raise ExtractionError("ffmpeg không trích được khung hình.")


def extract_frames(video: Path, exp_dir: Path, frame_limit: int, timeout: float) -> tuple[VideoMeta, int]:
    """Trích tối đa `frame_limit` khung hình trải đều theo thời gian vào `exp_dir/frames/` và ghi `metadata.json`
    (SPEC 9.3). Trả (metadata, số khung hình)."""
    if not video.is_file():
        raise ExtractionError("Không tìm thấy tệp video.")
    meta = probe_meta(video, timeout)
    frames_dir = exp_dir / "frames"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir(parents=True)

    _ffmpeg(video, frames_dir, [f"fps={frame_limit / meta.duration_s:.6f}"], timeout)
    files = sorted(frames_dir.glob("*.jpg"))
    if not files:  # video rất ngắn: fps theo độ dài ra 0 khung hình → lấy khung đầu
        _ffmpeg(video, frames_dir, ["select=eq(n\\,0)"], timeout)
        files = sorted(frames_dir.glob("*.jpg"))
    if not files:
        raise ExtractionError("Không trích được khung hình nào.")
    for extra in files[frame_limit:]:  # fps làm tròn có thể ra dư 1 khung
        extra.unlink()
    count = min(len(files), frame_limit)

    (exp_dir / "metadata.json").write_text(
        json.dumps({"duration_s": meta.duration_s, "fps": meta.fps, "width": meta.width, "height": meta.height,
                    "codec": meta.codec, "frame_count": count, "has_audio": meta.has_audio}),
        encoding="utf-8",
    )
    return meta, count
