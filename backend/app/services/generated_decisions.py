"""Áp dụng các ngưỡng đã đánh giá cho đúng mô hình và loại dữ liệu."""
import logging
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.config import BASE_DIR, GeneratedModelProfile, Settings

log = logging.getLogger(__name__)


class DecisionBand(BaseModel):
    original_max: float | None = Field(default=None, ge=0, le=1)
    synthetic_min: float | None = Field(default=None, ge=0, le=1)
    frame_count: int | None = Field(default=None, ge=2)

    @model_validator(mode="after")
    def ordered(self):
        if self.original_max is None and self.synthetic_min is None:
            raise ValueError("Cần ít nhất một ngưỡng đã được kiểm tra.")
        if self.original_max is not None and self.synthetic_min is not None and self.original_max >= self.synthetic_min:
            raise ValueError("Ngưỡng ảnh thật phải nhỏ hơn ngưỡng AI.")
        return self


class DecisionProfile(BaseModel):
    model_config = ConfigDict(protected_namespaces=("model_validate", "model_dump"))

    model_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    preprocessing: GeneratedModelProfile
    image: DecisionBand | None = None
    video: DecisionBand | None = None

    @model_validator(mode="after")
    def video_frame_count(self):
        if self.image is not None and self.image.frame_count is not None:
            raise ValueError("Ngưỡng ảnh không dùng số khung hình.")
        if self.video is not None and self.video.frame_count is None:
            raise ValueError("Cấu hình ngưỡng video phải ghi số khung hình dùng khi đánh giá.")
        return self


@lru_cache(maxsize=8)
def _parse_profile_cached(path: Path, mtime_ns: int, size: int) -> DecisionProfile:
    # Khóa cache gồm (path, mtime_ns, size) nên tệp cập nhật được tự nạp lại và không giữ bản lỗi.
    _ = (mtime_ns, size)
    return DecisionProfile.model_validate_json(path.read_bytes())


def _load_profile(path: Path) -> DecisionProfile | None:
    try:
        st = path.stat()
        return _parse_profile_cached(path, st.st_mtime_ns, st.st_size)
    except (OSError, ValidationError):
        log.warning("Không đọc được cấu hình ngưỡng nội dung tạo sinh.")
        return None


def generated_decision(
    settings: Settings,
    model_sha256: str,
    score: float,
    modality: Literal["image", "video"],
    *,
    frame_count: int | None = None,
) -> dict[str, str]:
    path = settings.ai_decision_profile_path.strip()
    profile = _load_profile((BASE_DIR / path).resolve()) if path else None
    if profile is None or profile.model_sha256 != model_sha256 or profile.preprocessing != settings.ai_image_model_profile:
        return {"verdict": "inconclusive", "decision_reason": "thresholds_unavailable"}

    band = profile.image if modality == "image" else profile.video
    if band is None or band.frame_count != frame_count:
        return {"verdict": "inconclusive", "decision_reason": "thresholds_unavailable"}
    if band.original_max is not None and score <= band.original_max:
        return {"verdict": "likely_original", "decision_reason": "below_original_threshold"}
    if band.synthetic_min is not None and score >= band.synthetic_min:
        return {"verdict": "likely_ai_generated", "decision_reason": "above_ai_threshold"}
    reason = "outside_validated_range" if band.original_max is None or band.synthetic_min is None else "between_thresholds"
    return {"verdict": "inconclusive", "decision_reason": reason}
