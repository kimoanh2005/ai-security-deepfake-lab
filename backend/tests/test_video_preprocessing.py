"""Kiểm thử toàn diện TV2 (Video Preprocessing) & tích hợp end-to-end TV1 -> TV2 -> TV3."""
from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import Lab
from app.seed import ensure_labs
from app.services.base import JobCancelled, MediaRef, RunContext
from app.services.deepfake_detector import (
    OnnxDeepfakeScorer,
    _preprocess_face,
    analyze_experiment_dir,
    clear_scorer_cache,
)
from app.services.guard import run_guard
from app.services.labs.deepfake import DeepfakeService
from app.services.video_service import (
    FaceBox,
    PreprocessConfig,
    VideoPreprocessError,
    face_bgr_to_tensor,
    load_face_batch,
    plan_sample_indices,
    preprocess_video,
    preprocess_video_file,
)

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="cần ffmpeg để sinh video test nhỏ")

UPLOAD_FIELDS = {"label": "synthetic", "source": "tv2 unit test", "consent_ref": "CONSENT-TV2-TEST", "technique": "faceswap"}


# ---- Tiện ích sinh video & mô hình ONNX thật gọn nhẹ cho kiểm thử ----

def _make_mp4(path: Path, *, seconds: float = 1.5, fps: int = 10, size: str = "320x240", with_audio: bool = False) -> Path:
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate={fps}:duration={seconds}"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "mpeg4", str(path)]
    subprocess.run(cmd, check=True)
    return path


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        byte = val & 0x7F
        val >>= 7
        if val:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _pb_varint(field_num: int, val: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(val)


def _pb_bytes(field_num: int, data: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(data)) + data


def _write_minimal_onnx(path: Path, input_size: int = 224) -> str:
    """Sinh tệp ONNX hợp lệ (opset 13: ReduceMean trên axes=[1,2,3], đầu vào [1,3,H,W] -> đầu ra [1]) và trả SHA-256."""
    def _dim(v: int) -> bytes:
        return _pb_bytes(1, _pb_varint(1, v))

    def _value_info(name: str, dims: list[int]) -> bytes:
        shape = b"".join(_dim(d) for d in dims)
        tensor_type = _pb_varint(1, 1) + _pb_bytes(2, shape)  # elem_type=FLOAT(1)
        type_proto = _pb_bytes(1, tensor_type)
        return _pb_bytes(1, name.encode()) + _pb_bytes(2, type_proto)

    attr_axes = (
        _pb_bytes(1, b"axes")
        + _pb_varint(7, 1) + _pb_varint(7, 2) + _pb_varint(7, 3)
        + _pb_varint(20, 7)  # INTS
    )
    attr_keepdims = _pb_bytes(1, b"keepdims") + _pb_varint(3, 0) + _pb_varint(20, 2)  # INT
    node = (
        _pb_bytes(1, b"input")
        + _pb_bytes(2, b"output")
        + _pb_bytes(4, b"ReduceMean")
        + _pb_bytes(5, attr_axes)
        + _pb_bytes(5, attr_keepdims)
    )
    graph = (
        _pb_bytes(1, node)
        + _pb_bytes(2, b"tv2_tv3_test_graph")
        + _pb_bytes(11, _value_info("input", [1, 3, input_size, input_size]))
        + _pb_bytes(12, _value_info("output", [1]))
    )
    opset = _pb_bytes(1, b"") + _pb_varint(2, 13)
    model = _pb_varint(1, 7) + _pb_bytes(7, graph) + _pb_bytes(8, opset)
    path.write_bytes(model)
    return hashlib.sha256(model).hexdigest()


class _FixedFaceDetector:
    """Bộ phát hiện mặt giả xác định cho unit/integration test (hỗ trợ nhiều mặt & mặt không đạt chất lượng)."""

    def __init__(self, boxes: list[FaceBox]) -> None:
        self._boxes = list(boxes)

    def detect_faces(self, bgr: np.ndarray) -> list[FaceBox]:
        return list(self._boxes)


class _PerFrameFaceDetector:
    """Trả danh sách khuôn mặt theo số thứ tự khung hình (để test thiếu số lượng mặt so với số frame)."""

    def __init__(self, boxes_by_call: list[list[FaceBox]]) -> None:
        self._calls = list(boxes_by_call)
        self._idx = 0

    def detect_faces(self, bgr: np.ndarray) -> list[FaceBox]:
        if self._idx >= len(self._calls):
            return []
        res = self._calls[self._idx]
        self._idx += 1
        return list(res)


def _make_settings(storage_dir: Path, **over) -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret="pytest-secret-0123456789abcdef",
        storage_dir=str(storage_dir),
        **over,
    )


@pytest.fixture(scope="module")
def sample_mp4_audio(tmp_path_factory) -> Path:
    return _make_mp4(tmp_path_factory.mktemp("tv2_vid") / "clip_audio.mp4", seconds=1.5, fps=10, size="320x240", with_audio=True)


@pytest.fixture(scope="module")
def sample_mp4_silent(tmp_path_factory) -> Path:
    return _make_mp4(tmp_path_factory.mktemp("tv2_vid") / "clip_silent.mp4", seconds=1.2, fps=10, size="320x240", with_audio=False)


# ---- 1. Quy tắc phụ thuộc SPEC 5.4 ----

def test_video_service_respects_layer_boundaries():
    src = Path(__file__).resolve().parents[1] / "app" / "services" / "video_service.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    forbidden = ("app.api", "app.models", "app.jobs")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden), alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(forbidden), node.module


# ---- 2. Chiến lược lấy mẫu khung hình ----

def test_plan_sample_indices_strategies():
    assert plan_sample_indices(100, fps=25.0, frame_limit=5, strategy="uniform") == [0, 25, 50, 74, 99]
    assert plan_sample_indices(10, fps=10.0, frame_limit=1, strategy="uniform") == [0]
    assert plan_sample_indices(30, fps=10.0, frame_limit=5, strategy="fps", sample_fps=2.0) == [0, 5, 10, 15, 20]
    assert plan_sample_indices(30, fps=10.0, frame_limit=4, strategy="interval", frame_interval=3) == [0, 3, 6, 9]


# ---- 3. Video MP4 hợp lệ có khuôn mặt & âm thanh ----

def test_valid_mp4_with_face_and_audio(tmp_path: Path, sample_mp4_audio: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    stored_name = "a1b2c3d4e5f60718293a4b5c6d7e8f90.mp4"
    shutil.copy2(sample_mp4_audio, storage / stored_name)

    settings = _make_settings(storage, deepfake_min_faces=3, deepfake_input_size=224)
    ctx = RunContext(settings, "exp_valid1", storage, timeout_seconds=30.0)
    detector = _FixedFaceDetector([FaceBox(80, 40, 200, 160)])

    res = preprocess_video(ctx, asset_id="med_valid1", file_path=stored_name, frame_limit=5, face_detector=detector)
    assert res.status == "completed" and res.reason is None
    assert res.sampled_frames == 5 and res.total_frames >= 10
    assert res.faces_detected == 5 and res.valid_faces == 5 and res.face_crops_created == 5
    assert res.video.has_audio is True and res.audio_path == "audio.wav"
    assert (res.output_dir / "audio.wav").is_file() and (res.output_dir / "audio.wav").stat().st_size > 0
    assert res.metadata_path.is_file()

    meta = json.loads(res.metadata_path.read_text(encoding="utf-8"))
    # Khóa phẳng SPEC 9.3 khớp TV3
    assert meta["duration_s"] > 1.0 and meta["width"] == 320 and meta["height"] == 240
    assert meta["frame_count"] == 5 and meta["has_audio"] is True
    # Khóa cấu trúc TV2
    assert meta["experiment_id"] == "exp_valid1" and meta["asset_id"] == "med_valid1"
    assert meta["preprocessing"]["valid_faces"] == 5
    assert meta["tensor_contract"]["color_order"] == "RGB"
    assert meta["tensor_contract"]["dtype"] == "float32"
    assert meta["tensor_contract"]["layout"] == "NCHW"
    assert len(meta["frames"]) == 5

    timestamps = [f["timestamp_seconds"] for f in meta["frames"]]
    assert timestamps == sorted(timestamps) and timestamps[-1] > 0
    for f in meta["frames"]:
        frame_img = cv2.imread(str(res.output_dir / f["path"]))
        assert frame_img is not None and frame_img.shape[:2] == (240, 320)
        assert len(f["faces"]) == 1 and f["faces"][0]["valid"] is True
        assert f["faces"][0]["bbox"] == [80, 40, 200, 160]
        crop_img = cv2.imread(str(res.output_dir / f["faces"][0]["path"]))
        assert crop_img is not None and crop_img.shape == (224, 224, 3)


# ---- 4. Nhiều khuôn mặt trong cùng khung hình + lọc mặt kém chất lượng ----

def test_multi_face_per_frame_and_valid_vs_detected_counts(tmp_path: Path, sample_mp4_silent: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    stored_name = "11111111111111112222222222222222.mp4"
    shutil.copy2(sample_mp4_silent, storage / stored_name)

    settings = _make_settings(storage, preprocess_min_face_size=40, deepfake_min_faces=3)
    ctx = RunContext(settings, "exp_multi", storage, timeout_seconds=30.0)
    # 2 mặt hợp lệ + 1 mặt quá nhỏ (20x20 < 40) trong CÙNG mỗi khung hình
    detector = _FixedFaceDetector([
        FaceBox(20, 20, 120, 120),
        FaceBox(160, 40, 260, 140),
        FaceBox(5, 5, 25, 25),
    ])

    res = preprocess_video(ctx, asset_id="med_multi", file_path=stored_name, frame_limit=4, face_detector=detector)
    assert res.status == "completed"
    assert res.sampled_frames == 4
    assert res.faces_detected == 12
    assert res.valid_faces == 8
    assert res.face_crops_created == 8
    assert res.video.has_audio is False and res.audio_path is None

    frame0 = res.metadata["frames"][0]
    assert len(frame0["faces"]) == 3
    assert [f["valid"] for f in frame0["faces"]] == [True, True, False]
    assert frame0["faces"][0]["path"] == "faces/000001_face_001.jpg"
    assert frame0["faces"][1]["path"] == "faces/000001_face_002.jpg"
    assert frame0["faces"][2]["path"] is None and frame0["faces"][2]["reject_reason"] == "too_small"


# ---- 5. Video không có khuôn mặt (OpenCV Haar Cascade thật) ----

def test_video_without_faces_returns_insufficient_data(tmp_path: Path, sample_mp4_silent: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    stored_name = "33333333333333334444444444444444.mp4"
    shutil.copy2(sample_mp4_silent, storage / stored_name)

    settings = _make_settings(storage, deepfake_min_faces=3)
    ctx = RunContext(settings, "exp_noface", storage, timeout_seconds=30.0)

    # Dùng OpenCVMultiFaceDetector thật trên video testsrc (không có mặt người)
    res = preprocess_video(ctx, asset_id="med_noface", file_path=stored_name, frame_limit=4)
    assert res.status == "insufficient_data" and res.reason == "no_face"
    assert res.sampled_frames == 4 and res.faces_detected == 0 and res.valid_faces == 0
    assert load_face_batch(res.output_dir, input_size=224).shape == (0, 3, 224, 224)


# ---- 6. Có khuôn mặt nhưng không đủ tối thiểu (không nhầm với số frame) ----

def test_low_face_count_uses_valid_faces_not_frame_count(tmp_path: Path, sample_mp4_silent: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    stored_name = "55555555555555556666666666666666.mp4"
    shutil.copy2(sample_mp4_silent, storage / stored_name)

    settings = _make_settings(storage, deepfake_min_faces=3, preprocess_min_face_size=40)
    # 6 khung hình: 2 khung hình có mặt hợp lệ + 1 khung hình mặt quá nhỏ (20x20) -> valid_faces=2 < 3 dù sampled_frames=6
    det = _PerFrameFaceDetector([
        [FaceBox(60, 40, 160, 140)],
        [FaceBox(60, 40, 160, 140)],
        [FaceBox(10, 10, 30, 30)],
        [], [], [],
    ])
    ctx = RunContext(
        settings,
        "exp_lowface",
        storage,
        timeout_seconds=30.0,
        media_assets={"med_low": MediaRef("med_low", stored_name)},
    )
    model_path = tmp_path / "tiny.onnx"
    sha = _write_minimal_onnx(model_path)
    settings_real = _make_settings(
        storage,
        deepfake_min_faces=3,
        preprocess_min_face_size=40,
        deepfake_model_path=str(model_path),
        deepfake_model_name="tiny-test-onnx",
        deepfake_model_sha256=sha,
    )
    clear_scorer_cache()
    ctx_real = RunContext(
        settings_real,
        "exp_lowface",
        storage,
        timeout_seconds=30.0,
        media_assets={"med_low": MediaRef("med_low", stored_name)},
    )
    svc = DeepfakeService(preprocess_face_detector=det)
    result = svc.run(ctx_real, svc.validate({"asset_id": "med_low", "frame_limit": 6}, settings_real))
    assert result.metrics["sampled_frames"] == 6
    assert result.metrics["valid_faces"] == 2
    assert result.metrics["preprocess_status"] == "insufficient_data"
    assert result.metrics["verdict"] == "insufficient_data"
    assert result.metrics["quality"] == "low_face_count"
    assert result.metrics["suspicion_score"] is None
    assert run_guard(result, "real", settings_real).passed


# ---- 7. Video hỏng, không đọc được, đường dẫn độc hại, asset không tồn tại ----

def test_corrupt_unsupported_missing_and_unsafe_paths_fail_cleanly(tmp_path: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / "corrupt.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128)
    (storage / "renamed.mp4").write_text("not a video", encoding="utf-8")
    (storage / "empty.mp4").write_bytes(b"")

    settings = _make_settings(storage)
    cases = [
        ("corrupt.mp4", "decode_failed"),
        ("renamed.mp4", "unsupported_media"),
        ("empty.mp4", "empty_file"),
        ("missing.mp4", "file_missing"),
        ("../outside.mp4", "unsafe_path"),
        ("sub/video.mp4", "unsafe_path"),
    ]
    for idx, (fname, expected_reason) in enumerate(cases):
        ctx = RunContext(settings, f"exp_bad_{idx}", storage, timeout_seconds=15.0)
        with pytest.raises(VideoPreprocessError) as exc:
            preprocess_video(ctx, asset_id=f"med_bad_{idx}", file_path=fname, frame_limit=4)
        assert exc.value.reason == expected_reason
        assert not (storage / "experiments" / f"exp_bad_{idx}").exists()

    # Không còn thư mục tạm .tmp_* sót lại
    exp_root = storage / "experiments"
    if exp_root.exists():
        assert not [p for p in exp_root.iterdir() if p.name.startswith(".tmp_")]


def test_missing_asset_id_fails_service(tmp_path: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    settings = _make_settings(storage)
    ctx = RunContext(settings, "exp_noasset", storage, timeout_seconds=15.0, media_assets={})
    svc = DeepfakeService()
    with pytest.raises(VideoPreprocessError) as exc:
        svc.run(ctx, svc.validate({"asset_id": "med_notfound"}, settings))
    assert exc.value.reason == "asset_not_found"
    assert any(e["event_type"] == "preprocess_failed" and e["data"]["reason"] == "asset_not_found" for e in ctx.events)


# ---- 8. Vượt giới hạn cấu hình & giảm kích thước ảnh tối đa ----

def test_video_limits_and_max_image_dim(tmp_path: Path, sample_mp4_silent: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    stored_name = "77777777777777778888888888888888.mp4"
    shutil.copy2(sample_mp4_silent, storage / stored_name)

    # Quá thời lượng
    s_long = _make_settings(storage, max_video_seconds=0.5)
    with pytest.raises(VideoPreprocessError) as exc_long:
        preprocess_video(RunContext(s_long, "exp_long", storage, 15.0), asset_id="med_l", file_path=stored_name, frame_limit=4)
    assert exc_long.value.reason == "video_too_long"

    # Quá dung lượng (giới hạn nhỏ hơn kích thước tệp thực tế)
    cfg_small = PreprocessConfig(max_upload_mb=1)
    big_file = tmp_path / "big.mp4"
    big_file.write_bytes(sample_mp4_silent.read_bytes() + b"\x00" * (1024 * 1024 + 16))
    with pytest.raises(VideoPreprocessError) as exc_big:
        preprocess_video_file(big_file, tmp_path / "out_big", experiment_id="exp_big", asset_id="med_b", config=cfg_small)
    assert exc_big.value.reason == "video_too_large"

    # Downscale ảnh khung hình theo preprocess_max_image_dim
    s_dim = _make_settings(storage, preprocess_max_image_dim=160)
    res = preprocess_video(
        RunContext(s_dim, "exp_dim", storage, 15.0),
        asset_id="med_d",
        file_path=stored_name,
        frame_limit=3,
        face_detector=_FixedFaceDetector([]),
    )
    f0 = res.metadata["frames"][0]
    assert f0["width"] == 160 and f0["height"] == 120


# ---- 9. Không trích xuất được frame nào ----

def test_zero_frames_extracted_fails_cleanly(tmp_path: Path, sample_mp4_silent: Path, monkeypatch):
    class _EmptyCap:
        def isOpened(self):
            return True
        def get(self, _prop):
            return 10.0
        def grab(self):
            return False
        def release(self):
            pass

    monkeypatch.setattr("app.services.video_service.cv2.VideoCapture", lambda _p: _EmptyCap())
    out_dir = tmp_path / "exp_zero"
    with pytest.raises(VideoPreprocessError) as exc:
        preprocess_video_file(
            sample_mp4_silent,
            out_dir,
            experiment_id="exp_zero",
            asset_id="med_zero",
            config=PreprocessConfig(frame_limit=4),
            face_detector=_FixedFaceDetector([]),
        )
    assert exc.value.reason == "no_frames_extracted"
    assert not out_dir.exists()


# ---- 10. Worker retry an toàn & hủy timeout ----

def test_worker_retry_cleans_stale_data_and_handles_failure(tmp_path: Path, sample_mp4_silent: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    stored_name = "9999999999999999aaaaaaaaaaaaaaaa.mp4"
    shutil.copy2(sample_mp4_silent, storage / stored_name)

    exp_dir = storage / "experiments" / "exp_retry"
    (exp_dir / "frames").mkdir(parents=True)
    (exp_dir / "faces").mkdir(parents=True)
    (exp_dir / "frames" / "000099.jpg").write_bytes(b"stale-frame")
    (exp_dir / "faces" / "000099_face_001.jpg").write_bytes(b"stale-face")
    (exp_dir / "metadata.json").write_text('{"stale": true}', encoding="utf-8")

    settings = _make_settings(storage, deepfake_min_faces=2)
    ctx = RunContext(settings, "exp_retry", storage, timeout_seconds=30.0)
    res = preprocess_video(
        ctx,
        asset_id="med_retry",
        file_path=stored_name,
        frame_limit=3,
        face_detector=_FixedFaceDetector([FaceBox(60, 40, 160, 140)]),
    )
    assert res.sampled_frames == 3
    assert not (exp_dir / "frames" / "000099.jpg").exists()
    assert not (exp_dir / "faces" / "000099_face_001.jpg").exists()
    assert sorted(p.name for p in (exp_dir / "frames").iterdir()) == ["000001.jpg", "000002.jpg", "000003.jpg"]
    assert "stale" not in json.loads((exp_dir / "metadata.json").read_text(encoding="utf-8"))

    short_limit = _make_settings(storage, max_video_seconds=1.0)
    expired_video_ctx = RunContext(short_limit, "exp_retry", storage, timeout_seconds=30.0)
    with pytest.raises(VideoPreprocessError) as exc:
        preprocess_video(expired_video_ctx, asset_id="med_retry", file_path=stored_name, frame_limit=3)
    assert exc.value.reason == "video_too_long"
    assert not exp_dir.exists()

    # Nếu lần retry sau thất bại (tệp đã bị xóa), thư mục kết quả cũ cũng bị dọn, không để dữ liệu lỗi thời
    exp_dir.mkdir()
    (exp_dir / "metadata.json").write_text('{"stale": true}', encoding="utf-8")
    (storage / stored_name).unlink()
    with pytest.raises(VideoPreprocessError) as exc:
        preprocess_video(ctx, asset_id="med_retry", file_path=stored_name, frame_limit=3)
    assert exc.value.reason == "file_missing"
    assert not exp_dir.exists()


def test_timeout_cancellation_cleans_staging(tmp_path: Path, sample_mp4_silent: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    stored_name = "bbbbbbbbbbbbbbbbcccccccccccccccc.mp4"
    shutil.copy2(sample_mp4_silent, storage / stored_name)
    settings = _make_settings(storage)
    ctx = RunContext(settings, "exp_timeout", storage, timeout_seconds=-1.0)
    with pytest.raises(JobCancelled):
        preprocess_video(ctx, asset_id="med_t", file_path=stored_name, frame_limit=4)
    assert not (storage / "experiments" / "exp_timeout").exists()


# ---- 11. Tương thích hợp đồng đầu vào TV2 -> TV3 & chạy ONNX thật ----

def test_tv2_tensor_contract_matches_tv3_and_runs_real_onnx_scorer(tmp_path: Path, sample_mp4_audio: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    stored_name = "ddddddddddddddddeeeeeeeeeeeeeeee.mp4"
    shutil.copy2(sample_mp4_audio, storage / stored_name)

    settings = _make_settings(storage, deepfake_min_faces=3, deepfake_input_size=224)
    ctx = RunContext(settings, "exp_contract", storage, timeout_seconds=30.0)
    res = preprocess_video(
        ctx,
        asset_id="med_c",
        file_path=stored_name,
        frame_limit=4,
        face_detector=_FixedFaceDetector([FaceBox(50, 30, 170, 150)]),
    )

    sample_face = cv2.imread(str(res.output_dir / "faces" / "000001_face_001.jpg"))
    t_tv2 = face_bgr_to_tensor(sample_face, 224)
    t_tv3 = _preprocess_face(sample_face, 224)
    assert t_tv2.shape == (1, 3, 224, 224) and t_tv2.dtype == np.float32
    assert np.array_equal(t_tv2, t_tv3)

    batch = load_face_batch(res.output_dir, input_size=224)
    assert batch.shape == (4, 3, 224, 224) and batch.dtype == np.float32

    model_path = tmp_path / "detector.onnx"
    sha = _write_minimal_onnx(model_path, input_size=224)
    scorer = OnnxDeepfakeScorer(model_path, model_name="real-onnx-smoke", expected_sha256=sha, input_size=224)
    assert scorer.backend == "onnxruntime"

    # TV3 đọc trực tiếp face crops của TV2 (face_detector=None -> không chạy lại Haar Cascade)
    outcome = analyze_experiment_dir(res.output_dir, ctx, frame_limit=4, scorer=scorer)
    assert outcome.frames_analyzed == 4
    assert outcome.faces_detected == 4
    assert outcome.verdict in ("suspected", "not_detected")
    assert outcome.suspicion_score is not None and 0.0 <= outcome.suspicion_score <= 1.0
    assert any(a.endswith("faces/000001_face_001.jpg") for a in outcome.artifacts)
    assert any(a.endswith("metadata.json") for a in outcome.artifacts)


# ---- 12. Tích hợp end-to-end qua FastAPI + Orchestrator (upload -> experiment -> TV2 -> TV3) ----

def test_e2e_api_upload_to_tv2_and_tv3_pipeline(client, app, settings, make_user, login, tmp_path: Path, sample_mp4_audio: Path):
    with app.state.session_factory() as db:
        ensure_labs(db)
    admin_h = login(*make_user("admin@tv2.local", "admin-pass-123", role="admin"))
    user_h = login(*make_user("user@tv2.local", "user-pass-123", role="user"))

    # 1. Upload video thật qua TV1 (/api/v1/media-assets)
    up = client.post(
        "/api/v1/media-assets",
        headers=user_h,
        data=UPLOAD_FIELDS,
        files={"file": ("demo.mp4", sample_mp4_audio.read_bytes(), "video/mp4")},
    )
    assert up.status_code == 201, up.text
    asset_id = up.json()["id"]

    # Gắn bộ phát hiện mặt xác định cho test end-to-end trên video lavfi (không ảnh hưởng production)
    app.state.orchestrator._services = {
        **app.state.orchestrator._services,
        "deepfake": DeepfakeService(preprocess_face_detector=_FixedFaceDetector([FaceBox(60, 40, 180, 160)])),
    }

    # 2. Chạy experiment ở chế độ chưa có ONNX (FR-DF-04): TV2 chạy thật, TV3 planned -> result_kind=planned
    r1 = client.post(
        "/api/v1/labs/deepfake/experiments",
        headers=user_h,
        json={"asset_id": asset_id, "frame_limit": 4},
    )
    assert r1.status_code == 202, r1.text
    exp1_id = r1.json()["id"]
    assert app.state.orchestrator.wait_idle(15)

    exp1 = client.get(f"/api/v1/experiments/{exp1_id}", headers=user_h).json()
    assert exp1["state"] == "done" and exp1["result_kind"] == "planned"
    assert [c["kind"] for c in exp1["result"]["components"]] == ["real", "planned"]
    assert exp1["result"]["metrics"]["detector"] == "not_integrated"
    assert exp1["result"]["metrics"]["preprocess_status"] == "completed"
    assert exp1["result"]["metrics"]["valid_faces"] == 4
    assert not {"verdict", "suspicion_score"} & set(exp1["result"]["metrics"])
    assert (settings.storage_path / "experiments" / exp1_id / "metadata.json").is_file()
    assert (settings.storage_path / "experiments" / exp1_id / "faces" / "000001_face_001.jpg").is_file()
    assert (settings.storage_path / "experiments" / exp1_id / "audio.wav").is_file()

    # 3. Cấu hình mô hình ONNX thật + admin nâng trần Lab lên `real` -> chạy TV2 + TV3 thật end-to-end!
    model_path = tmp_path / "e2e_detector.onnx"
    sha = _write_minimal_onnx(model_path, input_size=224)
    clear_scorer_cache()
    settings.deepfake_model_path = str(model_path)
    settings.deepfake_model_name = "e2e-onnx-v1"
    settings.deepfake_model_sha256 = sha
    assert client.patch("/api/v1/labs/deepfake", headers=admin_h, json={"status": "real"}).status_code == 200

    r2 = client.post(
        "/api/v1/labs/deepfake/experiments",
        headers=user_h,
        json={"asset_id": asset_id, "frame_limit": 4},
    )
    assert r2.status_code == 202, r2.text
    exp2_id = r2.json()["id"]
    assert app.state.orchestrator.wait_idle(15)

    exp2 = client.get(f"/api/v1/experiments/{exp2_id}", headers=user_h).json()
    assert exp2["state"] == "done" and exp2["result_kind"] == "real"
    assert [c["kind"] for c in exp2["result"]["components"]] == ["real", "real"]
    m2 = exp2["result"]["metrics"]
    assert m2["detector"] == "e2e-onnx-v1" and m2["verdict"] in ("suspected", "not_detected")
    assert m2["suspicion_score"] is not None and m2["faces_detected"] == 4 and m2["valid_faces"] == 4
    assert m2["has_audio"] is True

    events2 = client.get(f"/api/v1/experiments/{exp2_id}/events", headers=user_h).json()["items"]
    ev_types = [e["event_type"] for e in events2]
    assert "frame_extracted" in ev_types and "detector_completed" in ev_types and ev_types[-1] == "job_finished"

    report2 = client.get(f"/api/v1/experiments/{exp2_id}/report", headers=user_h)
    assert report2.status_code == 200 and "e2e-onnx-v1" in report2.text

    # 4. Asset ID không tồn tại -> job failed sạch sẽ, không đánh dấu done và không lộ đường dẫn máy chủ
    r3 = client.post(
        "/api/v1/labs/deepfake/experiments",
        headers=user_h,
        json={"asset_id": "med_khongtontai", "frame_limit": 4},
    )
    assert r3.status_code == 202
    exp3_id = r3.json()["id"]
    assert app.state.orchestrator.wait_idle(15)

    exp3 = client.get(f"/api/v1/experiments/{exp3_id}", headers=user_h).json()
    assert exp3["state"] == "failed" and exp3["result"] is None
    events3 = client.get(f"/api/v1/experiments/{exp3_id}/events", headers=user_h).json()["items"]
    assert any(e["event_type"] == "preprocess_failed" and e["data"]["reason"] == "asset_not_found" for e in events3)
    assert str(settings.storage_path) not in json.dumps(events3)


# ---- 13. CLI scripts/preprocess_video.py ----

def test_cli_preprocess_video_single(tmp_path: Path, sample_mp4_audio: Path):
    script = Path(__file__).resolve().parents[2] / "scripts" / "preprocess_video.py"
    out_dir = tmp_path / "cli_out"
    cmd = [sys.executable, str(script), "--video", str(sample_mp4_audio), "--out-dir", str(out_dir), "--frame-limit", "3"]
    proc = subprocess.run(cmd, capture_output=True, encoding="utf-8", check=False)
    assert proc.returncode == 0, proc.stderr
    meta = json.loads((out_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["preprocessing"]["sampled_frames"] == 3
    assert (out_dir / "frames" / "000001.jpg").is_file()
    assert (out_dir / "audio.wav").is_file()

    rerun = subprocess.run(cmd + ["--frame-limit", "2"], capture_output=True, encoding="utf-8", check=False)
    assert rerun.returncode == 0, rerun.stderr
    assert not (out_dir / "frames" / "000003.jpg").exists()

    notes = out_dir / "frames" / "notes.txt"
    notes.write_text("keep me", encoding="utf-8")
    refused = subprocess.run(cmd, capture_output=True, encoding="utf-8", check=False)
    assert refused.returncode == 1 and "output_in_use" in refused.stderr
    assert notes.read_text(encoding="utf-8") == "keep me"
    failed = subprocess.run(cmd + ["--max-video-seconds", "1"], capture_output=True, encoding="utf-8", check=False)
    assert failed.returncode == 1 and "video_too_long" in failed.stderr
    assert notes.read_text(encoding="utf-8") == "keep me"


def test_batch_preprocessing_and_evaluation_keep_same_stem_samples_separate(tmp_path, sample_mp4_audio, sample_mp4_silent):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    videos = tmp_path / "videos"
    output = tmp_path / "results"
    samples = {"a/clip.mp4": sample_mp4_audio, "b/clip.mp4": sample_mp4_silent}
    for name, source in samples.items():
        target = videos / name
        target.parent.mkdir(parents=True)
        shutil.copy2(source, target)
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("filename,label,source,consent_ref\na/clip.mp4,original,test,a\nb/clip.mp4,synthetic,test,b\n", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(scripts / "preprocess_video.py"), "--manifest", str(manifest),
         "--videos-root", str(videos), "--out-dir", str(output), "--frame-limit", "2"],
        capture_output=True, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for name in samples:
        meta = json.loads((output / name / "metadata.json").read_text(encoding="utf-8"))
        assert meta["asset_id"] == name
    assert (output / "a/clip.mp4/audio.wav").is_file()
    assert not (output / "b/clip.mp4/audio.wav").exists()

    # An old stem-only result must neither take precedence nor supply an ambiguous sample.
    shutil.copytree(output / "a/clip.mp4", output / "clip")
    shutil.rmtree(output / "b/clip.mp4")
    model_path = tmp_path / "detector.onnx"
    _write_minimal_onnx(model_path)
    csv_path = tmp_path / "results.csv"
    proc = subprocess.run(
        [sys.executable, str(scripts / "evaluate_deepfake.py"), "--manifest", str(manifest),
         "--frames-root", str(output), "--model-path", str(model_path),
         "--out-csv", str(csv_path), "--out-report", str(tmp_path / "report.md")],
        capture_output=True, encoding="utf-8", errors="replace", check=False,
    )
    assert proc.returncode == 0, proc.stderr
    rows = csv_path.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 2 and rows[1].startswith("a/clip.mp4,")
