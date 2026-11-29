from unittest.mock import Mock

import cv2
import numpy as np

from app.services import generated_media
from app.services.base import RunContext
from app.services.generated_decisions import DecisionBand, DecisionProfile, generated_decision
from app.services.guard import run_guard


def test_video_frame_scores_preserve_timestamps_and_pass_result_guard(settings, tmp_path, monkeypatch):
    scorer = Mock()
    scorer.name = "test-model"
    scorer.sha256 = "0" * 64
    scorer.score.side_effect = [0.2, 0.8]
    monkeypatch.setattr(generated_media, "configured_image_scorer", lambda settings: scorer)
    paths = [tmp_path / "000001.jpg", tmp_path / "000002.jpg"]
    encoded = cv2.imencode(".jpg", np.zeros((64, 64, 3), dtype=np.uint8))[1].tobytes()
    for path in paths:
        path.write_bytes(encoded)
    metadata = {"frames": [
        {"path": "frames/000001.jpg", "timestamp_seconds": 0.0},
        {"path": "frames/000002.jpg", "timestamp_seconds": 5.0},
    ]}
    profile = DecisionProfile(
        model_sha256=scorer.sha256, preprocessing="vit",
        video=DecisionBand(original_max=0.2, frame_count=2),
    )
    profile_path = tmp_path / "video-thresholds.json"
    profile_path.write_text(profile.model_dump_json(), encoding="utf-8")
    settings.ai_decision_profile_path = str(profile_path)
    ctx = RunContext(settings, "exp_test", tmp_path, 10)
    result = generated_media.score_video_frames(ctx, paths, metadata, [])
    assert run_guard(result, "real", settings).passed
    assert result.metrics["suspicion_score"] == 0.5
    assert result.metrics["verdict"] == "inconclusive"
    assert result.metrics["decision_reason"] == "outside_validated_range"
    assert result.metrics["frame_scores"] == [
        {"timestamp_s": 0.0, "suspicion_score": 0.2},
        {"timestamp_s": 5.0, "suspicion_score": 0.8},
    ]


def test_decisions_require_matching_model_and_modality(settings, tmp_path):
    digest = "0" * 64
    image = DecisionBand(original_max=0.2, synthetic_min=0.8)
    video = DecisionBand(original_max=0.3, synthetic_min=0.9, frame_count=24)
    profile = DecisionProfile(model_sha256=digest, preprocessing="vit", image=image, video=video)
    profile_path = tmp_path / "thresholds.json"
    profile_path.write_text(profile.model_dump_json(), encoding="utf-8")
    settings.ai_decision_profile_path = str(profile_path)

    assert generated_decision(settings, digest, 0.2, "image")["verdict"] == "likely_original"
    assert generated_decision(settings, digest, 0.8, "image")["verdict"] == "likely_ai_generated"
    assert generated_decision(settings, digest, 0.5, "image")["decision_reason"] == "between_thresholds"
    assert generated_decision(settings, "1" * 64, 0.95, "image")["decision_reason"] == "thresholds_unavailable"
    assert generated_decision(settings, digest, 0.95, "video", frame_count=6)["verdict"] == "inconclusive"
    assert generated_decision(settings, digest, 0.95, "video", frame_count=24)["verdict"] == "likely_ai_generated"


def test_detector_v2_uses_ai_output_directly():
    scorer = generated_media.GeneratedImageScorer.__new__(generated_media.GeneratedImageScorer)
    scorer.profile = "detector_v2"
    scorer.session = Mock()
    scorer.session.run.return_value = [np.array([[0.15, 0.85]], dtype=np.float32)]
    assert scorer.score(np.zeros((80, 120, 3), dtype=np.uint8)) == 0.85
    outputs, inputs = scorer.session.run.call_args.args
    assert outputs == ["probabilities"]
    assert inputs["pixel_values"].shape == (1, 3, 192, 192)


def test_detectra_scores_single_logit_with_its_input_size():
    scorer = generated_media.GeneratedImageScorer.__new__(generated_media.GeneratedImageScorer)
    scorer.profile = "detectra"
    scorer.session = Mock()
    scorer.session.run.return_value = [np.array([[0.0]], dtype=np.float32)]
    assert scorer.score(np.zeros((80, 120, 3), dtype=np.uint8)) == 0.548175
    outputs, inputs = scorer.session.run.call_args.args
    assert outputs == ["logits"]
    assert inputs["pixel_values"].shape == (1, 3, 384, 384)
