"""TV2 — Tiền xử lý video cho Lab Deepfake (SPEC 9.3, FR-DF-03, D-03).

Quy tắc phụ thuộc (SPEC 5.4):
- KHÔNG import `app.api`, `app.models`, `app.jobs`; không chạm CSDL trực tiếp.
- Nhận `asset_id` + `file_path` do orchestrator tra từ `media_assets`, kiểm tra đường dẫn qua `safe_storage_path`.
- Sinh thư mục bàn giao TV2 -> TV3 tại `storage/experiments/<experiment_id>/`:
    ├─ metadata.json   (đồng bộ khóa phẳng SPEC 9.3 + chi tiết video/preprocessing/tensor_contract/frames)
    ├─ frames/000001.jpg ...
    ├─ faces/000001_face_001.jpg ...
    └─ audio.wav       (nếu video có luồng âm thanh và FFmpeg khả dụng; MVP không phân tích — D-03)
- Ghi vào thư mục tạm `.tmp_*` rồi thay thế nguyên tử để worker chạy lại không dùng nhầm dữ liệu cũ.
"""
from __future__ import annotations

import json
import math
import os
import secrets
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Literal, Protocol

import cv2
import numpy as np

from app.config import Settings
from app.core.errors import AppError
from app.core.files import safe_storage_path, sniff_mime
from app.services.base import RunContext

PreprocessStatus = Literal["completed", "insufficient_data", "failed"]
SamplingStrategy = Literal["uniform", "fps", "interval"]

# Hợp đồng chuẩn hóa pixel khớp tuyệt đối với TV3 (`deepfake_detector.py`).
IMAGENET_MEAN: tuple[float, float, float] = (0.485, 0.456, 0.406)
IMAGENET_STD: tuple[float, float, float] = (0.229, 0.224, 0.225)
_IMAGENET_MEAN_ARR = np.array(IMAGENET_MEAN, dtype=np.float32)
_IMAGENET_STD_ARR = np.array(IMAGENET_STD, dtype=np.float32)

_MIN_ASPECT_RATIO = 0.4
_MAX_ASPECT_RATIO = 2.5


class VideoPreprocessError(RuntimeError):
    """Lỗi tiền xử lý video có mã lý do an toàn (không chứa đường dẫn hệ thống hay bí mật)."""

    def __init__(
        self,
        reason: str,
        detail: str,
        *,
        dep_unavailable: bool = False,
        timed_out: bool = False,
    ) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.dep_unavailable = dep_unavailable
        self.timed_out = timed_out


@dataclass(frozen=True)
class PreprocessConfig:
    frame_limit: int = 24
    sampling_strategy: SamplingStrategy = "uniform"
    sample_fps: float = 1.0
    frame_interval: int = 1
    max_upload_mb: int = 50
    max_video_seconds: float = 60.0
    max_image_dim: int = 1280
    jpeg_quality: int = 90
    face_margin: float = 0.2
    min_face_size: int = 40
    min_face_laplacian_var: float = 0.0
    max_faces_per_frame: int = 10
    face_input_size: int = 224
    min_faces_required: int = 3
    ffprobe_timeout: float = 10.0
    ffmpeg_timeout: float = 30.0

    @classmethod
    def from_settings(cls, settings: Settings, *, frame_limit: int | None = None) -> PreprocessConfig:
        limit = settings.max_frames if frame_limit is None else min(frame_limit, settings.max_frames)
        return cls(
            frame_limit=max(1, int(limit)),
            sampling_strategy=settings.preprocess_sampling_strategy,
            sample_fps=settings.preprocess_sample_fps,
            frame_interval=settings.preprocess_frame_interval,
            max_upload_mb=settings.max_upload_mb,
            max_video_seconds=settings.max_video_seconds,
            max_image_dim=settings.preprocess_max_image_dim,
            jpeg_quality=settings.preprocess_jpeg_quality,
            face_margin=settings.preprocess_face_margin,
            min_face_size=settings.preprocess_min_face_size,
            min_face_laplacian_var=settings.preprocess_min_face_laplacian_var,
            max_faces_per_frame=settings.preprocess_max_faces_per_frame,
            face_input_size=settings.deepfake_input_size,
            min_faces_required=settings.deepfake_min_faces,
            ffprobe_timeout=settings.ffprobe_timeout,
            ffmpeg_timeout=settings.ffmpeg_timeout,
        )

    @property
    def max_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@dataclass(frozen=True)
class VideoMetadata:
    container: str
    codec: str | None
    duration_s: float
    fps: float
    width: int
    height: int
    total_frames: int
    has_audio: bool


@dataclass(frozen=True)
class FaceBox:
    """Bounding box khuôn mặt trên khung hình đã trích xuất: [x1, y1, x2, y2]."""

    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def width(self) -> int:
        return max(0, self.x2 - self.x1)

    @property
    def height(self) -> int:
        return max(0, self.y2 - self.y1)

    @property
    def area(self) -> int:
        return self.width * self.height


class MultiFaceDetector(Protocol):
    """Giao diện phát hiện nhiều khuôn mặt trên ảnh BGR; trả danh sách bbox sắp theo diện tích giảm dần."""

    def detect_faces(self, bgr: np.ndarray) -> list[FaceBox]: ...


def load_cascade_classifier(cascade_path: Path) -> cv2.CascadeClassifier:
    """Nạp Haar Cascade từ bộ nhớ để hoạt động đúng với đường dẫn Unicode (vd tiếng Việt) trên Windows."""
    try:
        xml_text = cascade_path.read_text(encoding="utf-8")
        fs = cv2.FileStorage(xml_text, cv2.FILE_STORAGE_READ | cv2.FILE_STORAGE_MEMORY)
        try:
            node = fs.getFirstTopLevelNode()
            cascade = cv2.CascadeClassifier()
            if not node.empty():
                cascade.read(node)
            return cascade
        finally:
            fs.release()
    except (OSError, UnicodeDecodeError, cv2.error):
        return cv2.CascadeClassifier()


def read_image_bgr(path: Path) -> np.ndarray | None:
    """Đọc ảnh BGR qua Python I/O + cv2.imdecode để tránh lỗi đường dẫn Unicode của cv2.imread trên Windows."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    try:
        return cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    except cv2.error:
        return None


class OpenCVMultiFaceDetector:
    """Phát hiện nhiều khuôn mặt bằng Haar Cascade tích hợp trong `opencv-python` (CPU thuần, không tải mạng)."""

    def __init__(self, *, min_size: int = 40, max_faces: int = 10) -> None:
        self._min_size = max(16, int(min_size))
        self._max_faces = max(1, int(max_faces))
        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        if not cascade_path.is_file():
            raise VideoPreprocessError(
                "face_detector_unavailable",
                "Thiếu tệp haarcascade_frontalface_default.xml trong gói OpenCV.",
                dep_unavailable=True,
            )
        self._cascade = load_cascade_classifier(cascade_path)
        if self._cascade.empty():
            raise VideoPreprocessError(
                "face_detector_unavailable",
                "Không nạp được bộ phát hiện khuôn mặt OpenCV.",
                dep_unavailable=True,
            )

    def detect_faces(self, bgr: np.ndarray) -> list[FaceBox]:
        if bgr is None or bgr.size == 0:
            return []
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        raw = self._cascade.detectMultiScale(
            gray,
            scaleFactor=1.1,
            minNeighbors=4,
            minSize=(self._min_size, self._min_size),
        )
        if len(raw) == 0:
            return []
        boxes = [FaceBox(int(x), int(y), int(x) + int(w), int(y) + int(h)) for (x, y, w, h) in raw]
        boxes.sort(key=lambda b: b.area, reverse=True)
        return boxes[: self._max_faces]


@dataclass(frozen=True)
class PreprocessResult:
    experiment_id: str
    asset_id: str
    status: PreprocessStatus
    reason: str | None
    output_dir: Path
    metadata_path: Path
    video: VideoMetadata
    total_frames: int
    sampled_frames: int
    faces_detected: int
    valid_faces: int
    face_crops_created: int
    audio_path: str | None
    metadata: dict[str, Any]
    artifacts: tuple[str, ...]


# ---- Hợp đồng chuẩn hóa dữ liệu TV2 -> TV3 ----

def build_tensor_contract(input_size: int) -> dict[str, Any]:
    """Mô tả hợp đồng tensor đầu vào thống nhất giữa TV2 và TV3 (ONNX)."""
    return {
        "input_type": "face_crop",
        "input_size": int(input_size),
        "color_order": "RGB",
        "dtype": "float32",
        "layout": "NCHW",
        "batch_shape": ["N", 3, int(input_size), int(input_size)],
        "normalization": "imagenet",
        "scale": "1/255",
        "mean": list(IMAGENET_MEAN),
        "std": list(IMAGENET_STD),
        "no_face_policy": "skip_and_report_insufficient_data",
    }


def face_bgr_to_tensor(face_bgr: np.ndarray, input_size: int = 224) -> np.ndarray:
    """Chuẩn hóa ảnh mặt BGR uint8 -> tensor NCHW float32 (1, 3, H, W) RGB chuẩn ImageNet (khớp TV3)."""
    if face_bgr is None or face_bgr.ndim != 3 or face_bgr.shape[2] != 3 or face_bgr.size == 0:
        raise ValueError("Ảnh khuôn mặt đầu vào phải là mảng BGR 3 kênh không rỗng.")
    rgb = cv2.cvtColor(face_bgr, cv2.COLOR_BGR2RGB)
    resized = cv2.resize(rgb, (input_size, input_size), interpolation=cv2.INTER_AREA)
    arr = resized.astype(np.float32) / 255.0
    arr = (arr - _IMAGENET_MEAN_ARR) / _IMAGENET_STD_ARR
    return np.transpose(arr, (2, 0, 1))[np.newaxis, ...].astype(np.float32)


def load_face_batch(exp_dir: Path, *, input_size: int = 224) -> np.ndarray:
    """Đọc toàn bộ face crop hợp lệ trong `metadata.json` thành batch tensor (N, 3, H, W) float32 cho TV3."""
    root = exp_dir.resolve()
    meta_file = root / "metadata.json"
    if not meta_file.is_file():
        return np.empty((0, 3, input_size, input_size), dtype=np.float32)
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return np.empty((0, 3, input_size, input_size), dtype=np.float32)
    tensors: list[np.ndarray] = []
    for frame in meta.get("frames") or []:
        for face in frame.get("faces") or []:
            if not face.get("valid") or not isinstance(face.get("path"), str):
                continue
            target = (root / face["path"]).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                continue
            bgr = read_image_bgr(target)
            if bgr is None:
                continue
            tensors.append(face_bgr_to_tensor(bgr, input_size))
    if not tensors:
        return np.empty((0, 3, input_size, input_size), dtype=np.float32)
    return np.concatenate(tensors, axis=0)


# ---- Bước 3.1: Truy xuất tệp an toàn qua storage layer ----

def _validate_video_file(video_path: Path, *, max_bytes: int) -> tuple[str, int]:
    """Kiểm tra tệp tồn tại, đọc được, không rỗng, không vượt dung lượng và đúng magic bytes video."""
    if not video_path.is_file():
        raise VideoPreprocessError("file_missing", "Không tìm thấy tệp video trong thư mục lưu trữ.")
    try:
        size = video_path.stat().st_size
    except OSError as exc:
        raise VideoPreprocessError("file_unreadable", "Không đọc được thông tin tệp video.") from exc
    if size <= 0:
        raise VideoPreprocessError("empty_file", "Tệp video rỗng.")
    if size > max_bytes:
        raise VideoPreprocessError("video_too_large", "Tệp video vượt quá dung lượng tối đa cho phép.")
    try:
        with open(video_path, "rb") as f:
            head = f.read(64)
    except OSError as exc:
        raise VideoPreprocessError("file_unreadable", "Không thể mở đọc tệp video.") from exc
    mime = sniff_mime(head)
    if mime is None:
        raise VideoPreprocessError("unsupported_media", "Định dạng video không được hỗ trợ theo nội dung tệp.")
    return mime, size


def resolve_video_file(storage_dir: Path, file_path: str, *, max_bytes: int) -> tuple[Path, str, int]:
    """Xác thực đường dẫn trong storage, kiểm tra tồn tại, đọc được, dung lượng và magic bytes."""
    try:
        video_path = safe_storage_path(storage_dir, file_path)
    except AppError as exc:
        raise VideoPreprocessError("unsafe_path", "Đường dẫn tệp media không hợp lệ.") from exc
    mime, size = _validate_video_file(video_path, max_bytes=max_bytes)
    return video_path, mime, size


# ---- Bước 3.2: Kiểm tra siêu dữ liệu & khả năng giải mã video ----

def _parse_float(value: Any) -> float | None:
    try:
        val = float(value)
        return val if math.isfinite(val) else None
    except (TypeError, ValueError):
        return None


def _parse_pos_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        val = int(value)
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def _parse_fps(value: Any) -> float | None:
    if not isinstance(value, str) or "/" not in value:
        val = _parse_float(value)
        return round(val, 3) if val and val > 0 else None
    try:
        num_s, den_s = value.split("/", 1)
        num, den = float(num_s), float(den_s)
        if den > 0 and num > 0 and math.isfinite(num / den):
            return round(num / den, 3)
    except ValueError:
        return None
    return None


def _probe_with_ffprobe(video_path: Path, timeout: float) -> VideoMetadata | None:
    exe = shutil.which("ffprobe")
    if exe is None:
        return None
    cmd = [exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(video_path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise VideoPreprocessError("probe_timeout", "Hết thời gian đọc thông tin video bằng ffprobe.", timed_out=True) from exc
    if proc.returncode != 0:
        raise VideoPreprocessError("decode_failed", "Tệp video hỏng hoặc không thể phân tích bằng ffprobe.")
    try:
        data = json.loads(proc.stdout or b"{}")
    except ValueError as exc:
        raise VideoPreprocessError("decode_failed", "Không phân tích được siêu dữ liệu ffprobe.") from exc

    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise VideoPreprocessError("no_video_stream", "Tệp không có luồng hình ảnh (video stream).")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    fmt = data.get("format") or {}
    duration = _parse_float(fmt.get("duration")) or _parse_float(video.get("duration"))
    fps = _parse_fps(video.get("avg_frame_rate")) or _parse_fps(video.get("r_frame_rate"))
    width = _parse_pos_int(video.get("width"))
    height = _parse_pos_int(video.get("height"))
    codec = video.get("codec_name") if isinstance(video.get("codec_name"), str) else None
    container = fmt.get("format_name") if isinstance(fmt.get("format_name"), str) else video_path.suffix.lstrip(".")
    nb_frames = _parse_pos_int(video.get("nb_frames"))

    if duration is None or duration <= 0 or width is None or height is None:
        raise VideoPreprocessError("invalid_video_metadata", "Thiếu thông tin độ dài hoặc kích thước video hợp lệ.")
    if fps is None or fps <= 0:
        fps = round(nb_frames / duration, 3) if nb_frames else 0.0
    total_frames = nb_frames or (max(1, int(round(duration * fps))) if fps > 0 else 0)
    return VideoMetadata(
        container=container or "unknown",
        codec=codec,
        duration_s=round(duration, 3),
        fps=round(fps, 3),
        width=width,
        height=height,
        total_frames=total_frames,
        has_audio=has_audio,
    )


def _probe_with_opencv(video_path: Path) -> VideoMetadata:
    cap = cv2.VideoCapture(str(video_path))
    try:
        if not cap.isOpened():
            raise VideoPreprocessError("decode_failed", "Không mở được tệp video để giải mã.")
        width = _parse_pos_int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
        height = _parse_pos_int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        fps = _parse_float(cap.get(cv2.CAP_PROP_FPS)) or 0.0
        frame_count = _parse_pos_int(round(cap.get(cv2.CAP_PROP_FRAME_COUNT))) or 0
        if width is None or height is None or fps <= 0 or frame_count <= 0:
            raise VideoPreprocessError("invalid_video_metadata", "Không xác định được kích thước, FPS hoặc độ dài video.")
        duration_s = round(frame_count / fps, 3)
        return VideoMetadata(
            container=video_path.suffix.lstrip(".").lower() or "unknown",
            codec=None,
            duration_s=duration_s,
            fps=round(fps, 3),
            width=width,
            height=height,
            total_frames=frame_count,
            has_audio=False,
        )
    finally:
        cap.release()


def probe_video_metadata(video_path: Path, *, ffprobe_timeout: float, max_video_seconds: float) -> VideoMetadata:
    """Thu thập và kiểm tra thông tin video (container, codec, duration, fps, WxH, total_frames, has_audio)."""
    meta = _probe_with_ffprobe(video_path, ffprobe_timeout)
    if meta is None:
        meta = _probe_with_opencv(video_path)
    if not math.isfinite(meta.duration_s) or meta.duration_s <= 0:
        raise VideoPreprocessError("invalid_video_metadata", "Độ dài video không hợp lệ.")
    if meta.duration_s > max_video_seconds:
        raise VideoPreprocessError(
            "video_too_long",
            f"Video vượt giới hạn thời lượng tối đa ({max_video_seconds:g} giây).",
        )
    return meta


# ---- Bước 3.3 & 3.4: Lấy mẫu khung hình, phát hiện & cắt khuôn mặt ----

def plan_sample_indices(
    total_frames: int,
    *,
    fps: float,
    frame_limit: int,
    strategy: SamplingStrategy = "uniform",
    sample_fps: float = 1.0,
    frame_interval: int = 1,
) -> list[int]:
    """Tính tập chỉ số frame (0-based, tăng dần) cần lấy mẫu theo chiến lược cấu hình."""
    limit = max(1, int(frame_limit))
    if total_frames <= 0:
        return [0]
    if strategy == "uniform":
        k = min(limit, total_frames)
        if k == 1 or total_frames == 1:
            return [0]
        return sorted({int(round(i * (total_frames - 1) / (k - 1))) for i in range(k)})
    if strategy == "fps":
        step = max(1, int(round(fps / sample_fps))) if fps > 0 and sample_fps > 0 else 1
        return list(range(0, total_frames, step))[:limit]
    if strategy == "interval":
        step = max(1, int(frame_interval))
        return list(range(0, total_frames, step))[:limit]
    raise VideoPreprocessError("invalid_sampling_strategy", f"Chiến lược lấy mẫu không hỗ trợ: {strategy!r}.")


def _downscale_frame(bgr: np.ndarray, max_dim: int) -> np.ndarray:
    h, w = bgr.shape[:2]
    longest = max(h, w)
    if longest <= max_dim:
        return bgr
    scale = max_dim / float(longest)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    return cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)


def _write_and_verify_jpeg(path: Path, bgr: np.ndarray, quality: int) -> bool:
    try:
        ok, encoded = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
        if not ok or encoded is None or encoded.size == 0:
            return False
        path.write_bytes(encoded.tobytes())
    except (OSError, cv2.error):
        return False
    if not path.is_file() or path.stat().st_size == 0:
        return False
    check = read_image_bgr(path)
    return check is not None and check.size > 0


def _evaluate_and_crop_face(
    bgr: np.ndarray,
    box: FaceBox,
    config: PreprocessConfig,
) -> tuple[bool, str | None, list[int], list[int], np.ndarray | None]:
    """Kiểm tra chất lượng khuôn mặt và cắt vùng có lề; trả (valid, reject_reason, bbox, crop_bbox, crop_bgr)."""
    img_h, img_w = bgr.shape[:2]
    x1 = max(0, min(img_w, int(box.x1)))
    y1 = max(0, min(img_h, int(box.y1)))
    x2 = max(0, min(img_w, int(box.x2)))
    y2 = max(0, min(img_h, int(box.y2)))
    w, h = x2 - x1, y2 - y1
    bbox = [x1, y1, x2, y2]

    pad_x = int(w * config.face_margin)
    pad_y = int(h * config.face_margin)
    cx1 = max(0, x1 - pad_x)
    cy1 = max(0, y1 - pad_y)
    cx2 = min(img_w, x2 + pad_x)
    cy2 = min(img_h, y2 + pad_y)
    crop_bbox = [cx1, cy1, cx2, cy2]

    if w < config.min_face_size or h < config.min_face_size:
        return False, "too_small", bbox, crop_bbox, None
    ratio = w / float(h)
    if ratio < _MIN_ASPECT_RATIO or ratio > _MAX_ASPECT_RATIO:
        return False, "bad_aspect_ratio", bbox, crop_bbox, None

    crop = bgr[cy1:cy2, cx1:cx2]
    if crop.size == 0 or crop.shape[0] < config.min_face_size or crop.shape[1] < config.min_face_size:
        return False, "empty_crop", bbox, crop_bbox, None

    if config.min_face_laplacian_var > 0:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        if sharpness < config.min_face_laplacian_var:
            return False, "too_blurry", bbox, crop_bbox, None

    normalized = cv2.resize(
        crop,
        (config.face_input_size, config.face_input_size),
        interpolation=cv2.INTER_AREA,
    )
    return True, None, bbox, crop_bbox, normalized


def _extract_audio_if_present(
    video_path: Path,
    staging_dir: Path,
    *,
    has_audio: bool,
    timeout: float,
    emit: Callable[..., None] | None,
) -> str | None:
    """Tách âm thanh ra `audio.wav` nếu video có audio và có FFmpeg (SPEC D-03, FR-DF-03)."""
    if not has_audio:
        return None
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        if emit:
            emit("warn", "audio_extract_skipped", "Video có âm thanh nhưng FFmpeg chưa có trên PATH; bỏ qua tách audio.wav.")
        return None
    audio_file = staging_dir / "audio.wav"
    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-i", str(video_path),
        "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
        str(audio_file),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise VideoPreprocessError("audio_extract_timeout", "Hết thời gian tách âm thanh bằng FFmpeg.", timed_out=True) from exc
    if proc.returncode != 0 or not audio_file.is_file() or audio_file.stat().st_size == 0:
        audio_file.unlink(missing_ok=True)
        if emit:
            emit("warn", "audio_extract_failed", "Không tách được luồng âm thanh ra audio.wav (không ảnh hưởng khung hình).")
        return None
    return "audio.wav"


def _check_cli_output(output_dir: Path) -> None:
    """Cho phép thay thế thư mục rỗng hoặc thư mục chỉ chứa kết quả TV2."""
    if output_dir.resolve() != output_dir.parent.resolve() / output_dir.name or not output_dir.is_dir():
        raise VideoPreprocessError("output_in_use", "Thư mục đầu ra phải là thư mục cục bộ.")
    entries = list(output_dir.iterdir())
    if not entries:
        return
    try:
        meta = json.loads((output_dir / "metadata.json").read_text(encoding="utf-8"))
        expected = {"metadata.json"}
        for frame in meta["frames"]:
            expected.add(frame["path"])
            expected.update(face["path"] for face in frame["faces"] if face["valid"])
        if meta.get("audio_path"):
            expected.add(meta["audio_path"])
        if not isinstance(meta["preprocessing"], dict):
            raise ValueError("invalid preprocessing metadata")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise VideoPreprocessError("output_in_use", "Hãy chọn thư mục đầu ra riêng cho TV2.") from exc
    for entry in entries:
        if entry.is_symlink():
            break
        if entry.name in {"frames", "faces"} and entry.is_dir():
            if entry.resolve() != output_dir.resolve() / entry.name or any(
                path.is_symlink() or not path.is_file() or f"{entry.name}/{path.name}" not in expected
                for path in entry.iterdir()
            ):
                break
        elif not entry.is_file() or entry.name not in expected & {"metadata.json", "audio.wav"}:
            break
    else:
        return
    raise VideoPreprocessError("output_in_use", "Thư mục đầu ra chứa tệp ngoài kết quả TV2.")


def _atomic_swap_dir(staging_dir: Path, target_dir: Path, *, protect_existing: bool) -> None:
    """Thay thế thư mục đầu ra an toàn (kể cả trên Windows khi target_dir đã tồn tại từ lần chạy trước)."""
    backup_dir: Path | None = None
    if target_dir.exists() or target_dir.is_symlink():
        if protect_existing:
            _check_cli_output(target_dir.absolute())
        backup_dir = target_dir.parent / f".old_{target_dir.name}_{secrets.token_hex(6)}"
        os.replace(target_dir, backup_dir)
    try:
        if protect_existing and backup_dir is not None:
            _check_cli_output(backup_dir.absolute())
        os.replace(staging_dir, target_dir)
    except BaseException:
        if backup_dir is not None and not target_dir.exists() and not target_dir.is_symlink():
            os.replace(backup_dir, target_dir)
        raise
    else:
        if backup_dir is not None:
            shutil.rmtree(backup_dir, ignore_errors=True)


def _relative_to_root(path: Path, root: Path | None) -> str:
    if root is None:
        return path.as_posix()
    return path.resolve().relative_to(root.resolve()).as_posix()


def preprocess_video_file(
    video_path: Path,
    output_dir: Path,
    *,
    experiment_id: str,
    asset_id: str,
    config: PreprocessConfig,
    storage_root: Path | None = None,
    face_detector: MultiFaceDetector | None = None,
    check_cancel: Callable[[], None] | None = None,
    emit: Callable[..., None] | None = None,
    clean_stale_on_failure: bool = True,
    include_faces: bool = True,
) -> PreprocessResult:
    """Tiền xử lý một tệp video cục bộ đã xác thực vào `output_dir` (dùng chung cho worker và CLI)."""
    check = check_cancel or (lambda: None)
    staging_dir = output_dir.parent / f".tmp_{output_dir.name}_{secrets.token_hex(6)}"
    frames_dir = staging_dir / "frames"
    faces_dir = staging_dir / "faces"

    try:
        check()
        _validate_video_file(video_path, max_bytes=config.max_bytes)
        check()
        video_meta = probe_video_metadata(
            video_path,
            ffprobe_timeout=config.ffprobe_timeout,
            max_video_seconds=config.max_video_seconds,
        )
        detector = None
        if include_faces:
            detector = face_detector or OpenCVMultiFaceDetector(
                min_size=config.min_face_size,
                max_faces=config.max_faces_per_frame,
            )
        frames_dir.mkdir(parents=True, exist_ok=True)
        faces_dir.mkdir(parents=True, exist_ok=True)

        targets = plan_sample_indices(
            video_meta.total_frames,
            fps=video_meta.fps,
            frame_limit=config.frame_limit,
            strategy=config.sampling_strategy,
            sample_fps=config.sample_fps,
            frame_interval=config.frame_interval,
        )
        target_set = set(targets)
        max_target = targets[-1] if targets else 0

        frames_meta: list[dict[str, Any]] = []
        faces_detected = 0
        valid_faces = 0
        face_crops_created = 0
        sampled_frames = 0
        seen_frames = 0

        cap = cv2.VideoCapture(str(video_path))
        try:
            if not cap.isOpened():
                raise VideoPreprocessError("decode_failed", "Không mở được tệp video bằng OpenCV.")
            cap_fps = _parse_float(cap.get(cv2.CAP_PROP_FPS)) or video_meta.fps
            effective_fps = video_meta.fps if video_meta.fps > 0 else (cap_fps if cap_fps > 0 else 1.0)

            while True:
                check()
                if seen_frames > max_target:
                    break
                grabbed = cap.grab()
                if not grabbed:
                    break
                cur_idx = seen_frames
                seen_frames += 1

                if cur_idx not in target_set:
                    continue
                ok, frame_bgr = cap.retrieve()
                if not ok or frame_bgr is None or frame_bgr.size == 0:
                    continue

                pos_msec = _parse_float(cap.get(cv2.CAP_PROP_POS_MSEC))
                if pos_msec is not None and pos_msec > 0 and cur_idx > 0:
                    timestamp_s = round(pos_msec / 1000.0, 3)
                else:
                    timestamp_s = round(cur_idx / effective_fps, 3) if effective_fps > 0 else 0.0

                frame_bgr = _downscale_frame(frame_bgr, config.max_image_dim)
                sampled_frames += 1
                frame_rel = f"frames/{sampled_frames:06d}.jpg"
                frame_out = staging_dir / frame_rel
                if not _write_and_verify_jpeg(frame_out, frame_bgr, config.jpeg_quality):
                    raise VideoPreprocessError("frame_write_failed", "Không ghi hoặc kiểm chứng được tệp khung hình.")

                detected_boxes = detector.detect_faces(frame_bgr)[: config.max_faces_per_frame] if detector else []
                frame_faces: list[dict[str, Any]] = []
                for face_idx, box in enumerate(detected_boxes, start=1):
                    check()
                    faces_detected += 1
                    is_valid, reject_reason, bbox, crop_bbox, crop_img = _evaluate_and_crop_face(frame_bgr, box, config)
                    if is_valid and crop_img is not None:
                        face_rel = f"faces/{sampled_frames:06d}_face_{face_idx:03d}.jpg"
                        face_out = staging_dir / face_rel
                        if not _write_and_verify_jpeg(face_out, crop_img, config.jpeg_quality):
                            raise VideoPreprocessError("face_write_failed", "Không ghi hoặc kiểm chứng được ảnh khuôn mặt.")
                        valid_faces += 1
                        face_crops_created += 1
                        frame_faces.append(
                            {
                                "face_id": face_idx,
                                "path": face_rel,
                                "bbox": bbox,
                                "crop_bbox": crop_bbox,
                                "size": [config.face_input_size, config.face_input_size],
                                "valid": True,
                            }
                        )
                    else:
                        frame_faces.append(
                            {
                                "face_id": face_idx,
                                "path": None,
                                "bbox": bbox,
                                "crop_bbox": crop_bbox,
                                "size": [bbox[2] - bbox[0], bbox[3] - bbox[1]],
                                "valid": False,
                                "reject_reason": reject_reason,
                            }
                        )

                fh, fw = frame_bgr.shape[:2]
                frames_meta.append(
                    {
                        "frame_id": sampled_frames,
                        "source_frame_index": cur_idx,
                        "timestamp_seconds": timestamp_s,
                        "path": frame_rel,
                        "width": int(fw),
                        "height": int(fh),
                        "faces": frame_faces,
                    }
                )
        finally:
            cap.release()

        if sampled_frames == 0:
            raise VideoPreprocessError("no_frames_extracted", "Không trích xuất được khung hình hợp lệ nào từ video.")

        check()
        audio_rel = _extract_audio_if_present(
            video_path,
            staging_dir,
            has_audio=video_meta.has_audio,
            timeout=config.ffmpeg_timeout,
            emit=emit,
        )

        # Kiểm tra điều kiện tối thiểu theo SỐ KHUÔN MẶT HỢP LỆ (valid_faces), không dùng số frame.
        status: PreprocessStatus = "completed"
        reason: str | None = None
        if include_faces and valid_faces < config.min_faces_required:
            status = "insufficient_data"
            reason = "low_face_count" if valid_faces else "no_face"

        total_frames = max(video_meta.total_frames, seen_frames)
        metadata: dict[str, Any] = {
            "experiment_id": experiment_id,
            "asset_id": asset_id,
            "status": status,
            "reason": reason,
            # Các khóa phẳng bắt buộc theo SPEC 9.3 để TV3/DeepfakeService đọc trực tiếp.
            "duration_s": video_meta.duration_s,
            "fps": video_meta.fps,
            "width": video_meta.width,
            "height": video_meta.height,
            "codec": video_meta.codec,
            "container": video_meta.container,
            "frame_count": sampled_frames,
            "has_audio": video_meta.has_audio,
            "audio_path": audio_rel,
            "video": {
                "container": video_meta.container,
                "codec": video_meta.codec,
                "duration_seconds": video_meta.duration_s,
                "fps": video_meta.fps,
                "width": video_meta.width,
                "height": video_meta.height,
                "total_frames": total_frames,
                "has_audio": video_meta.has_audio,
            },
            "preprocessing": {
                "sampling_strategy": config.sampling_strategy,
                "sample_fps": config.sample_fps if config.sampling_strategy == "fps" else None,
                "frame_interval": config.frame_interval if config.sampling_strategy == "interval" else None,
                "frame_limit": config.frame_limit,
                "max_image_dim": config.max_image_dim,
                "face_input_size": config.face_input_size,
                "min_face_size": config.min_face_size,
                "min_faces_required": config.min_faces_required,
                "total_frames": total_frames,
                "sampled_frames": sampled_frames,
                "faces_detected": faces_detected,
                "valid_faces": valid_faces,
                "face_crops_created": face_crops_created,
            },
            "tensor_contract": build_tensor_contract(config.face_input_size),
            "frames": frames_meta,
        }

        meta_staging = staging_dir / "metadata.json"
        meta_staging.write_text(json.dumps(metadata, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

        check()
        _atomic_swap_dir(staging_dir, output_dir, protect_existing=not clean_stale_on_failure)
    except BaseException:
        shutil.rmtree(staging_dir, ignore_errors=True)
        if clean_stale_on_failure and output_dir.exists():
            shutil.rmtree(output_dir, ignore_errors=True)
        raise

    artifacts: list[str] = [_relative_to_root(output_dir / "metadata.json", storage_root)]
    for f_entry in frames_meta:
        artifacts.append(_relative_to_root(output_dir / f_entry["path"], storage_root))
        for face_entry in f_entry["faces"]:
            if face_entry.get("valid") and face_entry.get("path"):
                artifacts.append(_relative_to_root(output_dir / face_entry["path"], storage_root))
    if audio_rel:
        artifacts.append(_relative_to_root(output_dir / audio_rel, storage_root))

    return PreprocessResult(
        experiment_id=experiment_id,
        asset_id=asset_id,
        status=status,
        reason=reason,
        output_dir=output_dir,
        metadata_path=output_dir / "metadata.json",
        video=video_meta,
        total_frames=total_frames,
        sampled_frames=sampled_frames,
        faces_detected=faces_detected,
        valid_faces=valid_faces,
        face_crops_created=face_crops_created,
        audio_path=audio_rel,
        metadata=metadata,
        artifacts=tuple(artifacts),
    )


def preprocess_video(
    ctx: RunContext,
    *,
    asset_id: str,
    file_path: str,
    frame_limit: int,
    face_detector: MultiFaceDetector | None = None,
    include_faces: bool = True,
) -> PreprocessResult:
    """Điểm vào TV2 cho `DeepfakeService`: kiểm tra đường dẫn storage an toàn rồi chạy tiền xử lý vào experiments/<id>/."""
    config = PreprocessConfig.from_settings(ctx.settings, frame_limit=frame_limit)
    if not include_faces:
        config = replace(config, sampling_strategy="uniform")
    storage_root = ctx.storage_dir.resolve()
    experiments_root = storage_root / "experiments"
    experiments_root.mkdir(parents=True, exist_ok=True)
    try:
        output_dir = safe_storage_path(experiments_root, ctx.experiment_id)
    except AppError as exc:
        raise VideoPreprocessError("unsafe_experiment_id", "Định danh experiment không hợp lệ.") from exc

    try:
        video_path, _mime, _size = resolve_video_file(storage_root, file_path, max_bytes=config.max_bytes)
    except BaseException:
        if output_dir.exists():
            shutil.rmtree(output_dir, ignore_errors=True)
        raise
    return preprocess_video_file(
        video_path,
        output_dir,
        experiment_id=ctx.experiment_id,
        asset_id=asset_id,
        config=config,
        storage_root=storage_root,
        face_detector=face_detector,
        check_cancel=ctx.check,
        emit=ctx.emit,
        clean_stale_on_failure=True,
        include_faces=include_faces,
    )
