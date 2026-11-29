from typing import Literal

import cv2
import numpy as np
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import Settings
from app.core.errors import AppError
from app.core.openapi import problem_responses
from app.core.query import reject_unknown_query
from app.core.ratelimit import control_limit, heavy_limit
from app.deps import get_db, get_settings_dep
from app.models import Lab
from app.services.deepfake_detector import (
    FIXED_WARNING,
    ModelLoadError,
    OpenCVFaceDetector,
    get_cached_scorer,
)
from app.services.generated_decisions import generated_decision
from app.services.generated_media import configured_image_scorer

router = APIRouter(tags=["labs"], dependencies=[Depends(control_limit)])
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
IMAGE_TYPES = ("image/jpeg", "image/png")
JPEG_FRAME_MARKERS = (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF)
JPEG_STANDALONE_MARKERS = (0x01, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7)


def _image_size(data: bytearray, content_type: str) -> tuple[int, int]:
    # Read the dimensions before OpenCV allocates the decoded image.
    if content_type == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")

    if content_type == "image/jpeg" and data.startswith(b"\xff\xd8"):
        offset = 2
        while offset + 1 < len(data) and data[offset] == 0xFF:
            while offset < len(data) and data[offset] == 0xFF:
                offset += 1
            if offset >= len(data):
                break
            marker = data[offset]
            offset += 1
            if marker in JPEG_STANDALONE_MARKERS:
                continue
            if marker in (0, 0xD8, 0xD9, 0xDA):
                break
            if offset + 2 > len(data):
                break
            length = int.from_bytes(data[offset:offset + 2], "big")
            if length < 2 or offset + length > len(data):
                break
            if marker in JPEG_FRAME_MARKERS and length >= 8:
                height = int.from_bytes(data[offset + 3:offset + 5], "big")
                width = int.from_bytes(data[offset + 5:offset + 7], "big")
                return width, height
            offset += length

    raise AppError(422, "INVALID_IMAGE", "Tệp ảnh JPG hoặc PNG không hợp lệ.")


def _deepfake_lab(db: Session = Depends(get_db)) -> Lab:
    lab = db.scalar(select(Lab).where(Lab.code == "deepfake"))
    if lab is None or not lab.enabled:
        raise AppError(409, "LAB_DISABLED", "Lab Deepfake đang tắt.")
    return lab


def _require_real_ceiling(lab_status: str) -> None:
    if lab_status != "real":
        raise AppError(
            409,
            "STATE_CONFLICT",
            "Lab Deepfake chưa ở trạng thái 'real'. Quản trị viên cần phê duyệt qua PATCH /api/v1/labs/deepfake.",
        )


def _analyze(data: bytearray, content_type: str, settings: Settings, analysis: str, lab_status: str) -> dict:
    width, height = _image_size(data, content_type)
    if width < 1 or height < 1:
        raise AppError(422, "INVALID_IMAGE", "Kích thước ảnh không hợp lệ.")
    if width * height > MAX_IMAGE_PIXELS:
        raise AppError(413, "FILE_TOO_LARGE", "Ảnh vượt quá 25 triệu điểm ảnh.")

    try:
        image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    except cv2.error as exc:
        raise AppError(422, "INVALID_IMAGE", "Không giải mã được tệp ảnh.") from exc
    if image is None:
        raise AppError(422, "INVALID_IMAGE", "Không giải mã được tệp ảnh.")

    if analysis == "ai_generated":
        try:
            scorer = configured_image_scorer(settings)
            if scorer is None:
                return {
                    "status": "model_not_configured", "suspicion_score": None,
                    "verdict": "inconclusive", "decision_reason": "model_not_configured",
                    "warning": FIXED_WARNING,
                }
            _require_real_ceiling(lab_status)
            score = scorer.score(image)
            return {
                "status": "scored", "suspicion_score": score, "model": scorer.name,
                **generated_decision(settings, scorer.sha256, score, "image"),
                "warning": FIXED_WARNING,
            }
        except ModelLoadError as exc:
            raise AppError(503, "DEP_UNAVAILABLE", str(exc)) from exc

    height, width = image.shape[:2]
    scale = 1600 / max(width, height)
    if scale < 1:
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
    try:
        face = OpenCVFaceDetector().extract_face(image)
    except ModelLoadError as exc:
        raise AppError(503, "DEP_UNAVAILABLE", str(exc)) from exc
    if face is None:
        return {"status": "no_face", "suspicion_score": None, "warning": FIXED_WARNING}

    model_file = settings.deepfake_model_file
    if model_file is None:
        return {"status": "model_not_configured", "suspicion_score": None, "warning": FIXED_WARNING}

    _require_real_ceiling(lab_status)
    try:
        scorer = get_cached_scorer(
            model_file,
            model_name=settings.deepfake_model_name,
            expected_sha256=settings.deepfake_model_sha256,
            input_size=settings.deepfake_input_size,
            output_mode=settings.deepfake_output_mode,
        )
        score = scorer.score_face(face)
    except (ModelLoadError, ValueError, RuntimeError, cv2.error) as exc:
        raise AppError(503, "DEP_UNAVAILABLE", "Không nạp hoặc suy luận được mô hình Deepfake. Hãy kiểm tra cấu hình ONNX.") from exc
    return {"status": "scored", "suspicion_score": score, "warning": FIXED_WARNING}


@router.post(
    "/labs/deepfake/image-analyses",
    operation_id="analyze_deepfake_image",
    dependencies=[Depends(heavy_limit)],
    responses=problem_responses({
        409: "LAB_DISABLED: Lab Deepfake đang tắt; STATE_CONFLICT: Lab chưa ở trạng thái 'real' khi chấm điểm bằng mô hình thật.",
        413: "FILE_TOO_LARGE: dữ liệu ảnh vượt quá 10 MB hoặc 25 triệu điểm ảnh.",
        415: "UNSUPPORTED_MEDIA: Content-Type phải là image/jpeg hoặc image/png.",
        422: "VALIDATION_ERROR: tham số truy vấn không hợp lệ; INVALID_IMAGE: tệp ảnh JPG/PNG hỏng hoặc không hợp lệ.",
        503: "DEP_UNAVAILABLE: không nạp hoặc suy luận được mô hình / bộ phát hiện khuôn mặt.",
    }),
    openapi_extra={"requestBody": {"required": True, "content": {
        media_type: {"schema": {"type": "string", "format": "binary"}} for media_type in IMAGE_TYPES
    }}},
)
async def analyze_image(
    request: Request,
    response: Response,
    analysis: Literal["face", "ai_generated"] = "face",
    lab: Lab = Depends(_deepfake_lab),
    settings: Settings = Depends(get_settings_dep),
):
    reject_unknown_query(request, {"analysis"})
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in IMAGE_TYPES:
        raise AppError(415, "UNSUPPORTED_MEDIA", "Chỉ hỗ trợ tệp JPG hoặc PNG.")

    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_IMAGE_BYTES:
            raise AppError(413, "FILE_TOO_LARGE", "Tệp ảnh vượt quá 10 MB.")
        data.extend(chunk)

    response.headers["Cache-Control"] = "no-store"
    return await run_in_threadpool(_analyze, data, content_type, settings, analysis, lab.status)
