"""Chấm điểm ảnh và khung hình bằng mô hình phát hiện ảnh tạo sinh."""
from functools import lru_cache
from pathlib import Path
from statistics import median

import cv2
import numpy as np

from app.config import BASE_DIR, Settings
from app.services.base import Component, LabResult, LabRunError, RunContext
from app.services.deepfake_detector import FIXED_WARNING, ModelLoadError, verify_model_sha256
from app.services.generated_decisions import generated_decision

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


class GeneratedImageScorer:
    def __init__(self, path: Path, sha256: str, profile: str = "vit") -> None:
        self.sha256 = verify_model_sha256(path, sha256)
        self.name = path.stem
        self.profile = profile
        try:
            import onnxruntime as ort

            self.session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        except Exception as exc:
            raise ModelLoadError("Không nạp được mô hình ảnh tạo sinh.") from exc

    def _prepare(self, bgr: np.ndarray) -> tuple[np.ndarray, str]:
        if self.profile != "vit":
            height, width = bgr.shape[:2]
            side = min(height, width)
            top, left = (height - side) // 2, (width - side) // 2
            crop = bgr[top:top + side, left:left + side]
            if self.profile == "detectra":
                resized = cv2.resize(crop, (440, 440), interpolation=cv2.INTER_LINEAR)
                rgb = cv2.cvtColor(resized[28:412, 28:412], cv2.COLOR_BGR2RGB)
                return (rgb.astype(np.float32) / 255 - IMAGENET_MEAN) / IMAGENET_STD, "logits"

            resized = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_LANCZOS4)
            ok, encoded = cv2.imencode(".jpg", resized, [cv2.IMWRITE_JPEG_QUALITY, 95])
            if not ok:
                raise ModelLoadError("Không chuẩn hóa được ảnh cho detector_v2.")
            decoded = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
            if decoded is None:
                raise ModelLoadError("Không giải mã lại được ảnh đã chuẩn hóa cho detector_v2.")
            rgb = cv2.cvtColor(cv2.resize(decoded, (192, 192), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2RGB)
            return (rgb.astype(np.float32) / 255 - IMAGENET_MEAN) / IMAGENET_STD, "probabilities"

        rgb = cv2.cvtColor(cv2.resize(bgr, (224, 224), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2RGB)
        return rgb.astype(np.float32) / 127.5 - 1, "logits"

    def score(self, bgr: np.ndarray) -> float:
        rgb, output_name = self._prepare(bgr)
        tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None])
        try:
            (output,) = self.session.run([output_name], {"pixel_values": tensor})
        except Exception as exc:
            raise ModelLoadError("Mô hình không nhận đầu vào ảnh theo định dạng đã cấu hình.") from exc
        if self.profile == "detectra":
            if output.shape != (1, 1) or not np.isfinite(output).all():
                raise ModelLoadError("Mô hình Detectra phải trả một logit hữu hạn.")
            logit = 0.552 * float(output[0, 0]) + 0.1933
            return round(float(1 / (1 + np.exp(-np.clip(logit, -60.0, 60.0)))), 6)

        if output.shape != (1, 2) or not np.isfinite(output).all():
            raise ModelLoadError("Mô hình phải trả hai điểm hữu hạn.")
        if output_name == "probabilities":
            if np.any((output < 0) | (output > 1)) or not np.isclose(output.sum(), 1, atol=1e-4):
                raise ModelLoadError("Mô hình detector_v2 phải trả hai điểm chuẩn hóa [real, AI].")
            return round(float(output[0, 1]), 6)
        logits = output[0].astype(np.float64)
        exp = np.exp(logits - logits.max())
        return round(float(exp[0] / exp.sum()), 6)


@lru_cache(maxsize=2)
def _load_scorer(path: Path, sha256: str, profile: str) -> GeneratedImageScorer:
    return GeneratedImageScorer(path, sha256, profile)


def configured_image_scorer(settings: Settings) -> GeneratedImageScorer | None:
    path = settings.ai_image_model_path.strip()
    if not path:
        return None
    return _load_scorer((BASE_DIR / path).resolve(), settings.ai_image_model_sha256, settings.ai_image_model_profile)


def score_video_frames(
    ctx: RunContext,
    paths: list[Path],
    metadata: dict,
    artifacts: list[str],
    *,
    asset_id: str | None = None,
) -> LabResult:
    limitations = [
        FIXED_WARNING,
        "Điểm dựa trên các khung hình lấy mẫu. Phương pháp có thể bỏ sót các đoạn ngắn.",
        "Kết quả phản ánh mô hình ảnh tạo sinh chạy trên từng khung hình.",
        "Phạm vi phân tích gồm hình ảnh tĩnh, chưa đánh giá chuyển động hoặc âm thanh.",
    ]
    preprocess = Component("preprocess", "real", f"Đã trích {len(paths)} khung hình.")
    metrics: dict = {"analysis": "ai_generated", "method": "frame_sampling", "frames_extracted": len(paths)}
    if asset_id:
        metrics["asset_id"] = asset_id
    for key in ("duration_s", "fps", "width", "height", "codec", "has_audio"):
        if key in metadata:
            metrics[key] = metadata[key]
    try:
        scorer = configured_image_scorer(ctx.settings)
        if scorer is None:
            return LabResult(
                result_kind="planned",
                summary="Đã trích khung hình. Cần cấu hình mô hình ảnh tạo sinh để chấm điểm.",
                components=[preprocess, Component("detector", "planned", "Chưa cấu hình mô hình.")],
                metrics={
                    **metrics, "detector": "not_integrated",
                    "decision_reason": "model_not_configured",
                },
                limitations=limitations,
                artifacts=artifacts,
            )

        frames = metadata.get("frames")
        timestamps = {
            item["path"]: item["timestamp_seconds"]
            for item in (frames if isinstance(frames, list) else [])
            if isinstance(item, dict) and isinstance(item.get("path"), str) and "timestamp_seconds" in item
        }
        scores = []
        for path in paths:
            ctx.check()
            frame = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is not None:
                scores.append({"timestamp_s": timestamps.get(f"frames/{path.name}"), "suspicion_score": scorer.score(frame)})
            ctx.check()
    except ModelLoadError as exc:
        raise LabRunError("DEP_UNAVAILABLE", str(exc)) from exc

    if not scores:
        raise RuntimeError("Không có khung hình hợp lệ để chấm điểm.")
    score = round(median(row["suspicion_score"] for row in scores), 6)
    decision = generated_decision(ctx.settings, scorer.sha256, score, "video", frame_count=len(scores))
    ctx.emit("info", "detector_completed", f"Đã chấm điểm {len(scores)} khung hình toàn cảnh.")
    return LabResult(
        result_kind="real",
        summary=f"Đã chấm điểm {len(scores)} khung hình toàn cảnh bằng mô hình ảnh tạo sinh.",
        components=[preprocess, Component("detector", "real", scorer.name)],
        metrics={
            **metrics,
            "detector": scorer.name,
            "model_sha256": scorer.sha256[:12],
            "frames_analyzed": len(scores),
            "suspicion_score": score,
            **decision,
            "frame_scores": scores,
        },
        limitations=limitations,
        artifacts=artifacts,
    )
