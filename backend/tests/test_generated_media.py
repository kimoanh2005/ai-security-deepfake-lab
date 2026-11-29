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


def test_score_video_frames_unconfigured_includes_metadata_and_no_verdict(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(generated_media, "configured_image_scorer", lambda settings: None)
    ctx = RunContext(settings, "exp_unconf", tmp_path, 10)
    meta = {"duration_s": 4.2, "fps": 25.0, "width": 640, "height": 480, "codec": "h264", "has_audio": False}
    result = generated_media.score_video_frames(ctx, [tmp_path / "000001.jpg"], meta, [], asset_id="med_abc")
    assert result.result_kind == "planned"
    assert result.metrics["asset_id"] == "med_abc"
    assert result.metrics["duration_s"] == 4.2
    assert result.metrics["detector"] == "not_integrated"
    assert "verdict" not in result.metrics
    assert run_guard(result, "simulated", settings).passed


def test_score_video_frames_no_valid_frames_raises_runtime_error(settings, tmp_path, monkeypatch):
    import pytest

    scorer = Mock()
    scorer.name = "test-model"
    scorer.sha256 = "0" * 64
    monkeypatch.setattr(generated_media, "configured_image_scorer", lambda settings: scorer)
    bad = tmp_path / "000001.jpg"
    bad.write_bytes(b"not an image")
    ctx = RunContext(settings, "exp_badframe", tmp_path, 10)
    with pytest.raises(RuntimeError, match="khung hình"):
        generated_media.score_video_frames(ctx, [bad], {}, [])


def test_decision_profile_cache_reloads_when_file_created_or_updated(settings, tmp_path):
    digest = "a" * 64
    profile_path = tmp_path / "dynamic-thresholds.json"
    settings.ai_decision_profile_path = str(profile_path)

    # Tệp chưa tồn tại: không cache vĩnh viễn None
    assert generated_decision(settings, digest, 0.1, "image")["decision_reason"] == "thresholds_unavailable"

    p1 = DecisionProfile(model_sha256=digest, preprocessing="vit", image=DecisionBand(original_max=0.2, synthetic_min=0.8))
    profile_path.write_text(p1.model_dump_json(), encoding="utf-8")
    assert generated_decision(settings, digest, 0.3, "image")["verdict"] == "inconclusive"

    # Cập nhật ngưỡng mới trên cùng đường dẫn -> tự nạp lại
    p2 = DecisionProfile(model_sha256=digest, preprocessing="vit", image=DecisionBand(original_max=0.45, synthetic_min=0.85))
    profile_path.write_text(p2.model_dump_json() + "\n", encoding="utf-8")
    assert generated_decision(settings, digest, 0.3, "image")["verdict"] == "likely_original"


def test_calibrate_fit_band_boundary_scores_and_creates_parent_dir(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
    sys.path.insert(0, str(scripts_dir))
    import calibrate_generated_media as cal

    # Điểm synthetic = 0.0 không được đẩy original_max < 0
    band_zero = cal.fit_band({"original": [0.1] * 20, "synthetic": [0.0] + [0.9] * 19}, 0.05)
    assert band_zero.original_max is None and band_zero.synthetic_min is not None

    # Tất cả original = 1.0 không được đẩy synthetic_min > 1
    band_one = cal.fit_band({"original": [1.0] * 20, "synthetic": [0.5] * 20}, 0.05)
    assert band_one.synthetic_min is None and band_one.original_max is not None

    # CLI tự tạo thư mục cha cho --output
    csv_file = tmp_path / "scores.csv"
    rows = ["split,label,score"]
    for split in ("validation", "test"):
        rows += [f"{split},original,0.1"] * 20
        rows += [f"{split},synthetic,0.9"] * 20
    csv_file.write_text("\n".join(rows) + "\n", encoding="utf-8")
    out_file = tmp_path / "nested" / "models" / "decisions.json"
    proc = subprocess.run(
        [
            sys.executable, str(scripts_dir / "calibrate_generated_media.py"),
            "--scores", str(csv_file),
            "--output", str(out_file),
            "--model-sha256", "b" * 64,
            "--preprocessing", "vit",
            "--modality", "image",
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert out_file.is_file()
