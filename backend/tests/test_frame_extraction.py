"""Tiền xử lý video của Lab Deepfake: frame_extractor + đường chạy qua API (orchestrator tra asset_id)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import Experiment, LabResult as LabResultRow, MediaAsset
from app.services.frame_extractor import ExtractionError, extract_frames, probe_meta

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="cần ffmpeg để sinh video thử")

API = "/api/v1"
FIELDS = {"label": "synthetic", "source": "unit test", "consent_ref": "CONSENT-1", "technique": "faceswap"}


def make_video(path: Path, seconds: float = 2, audio: bool = False) -> Path:
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=64x48:rate=10:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac"]
    subprocess.run([*cmd, "-c:v", "mpeg4", str(path)], check=True)
    return path


def _settings() -> Settings:
    return Settings(_env_file=None, jwt_secret="pytest-secret-0123456789abcdef")


def test_probe_meta(tmp_path):
    meta = probe_meta(make_video(tmp_path / "a.mp4", audio=True), 10)
    assert (meta.width, meta.height, meta.has_audio) == (64, 48, True)
    assert 1.5 < meta.duration_s < 2.5
    assert not probe_meta(make_video(tmp_path / "b.mp4"), 10).has_audio


def test_extract_frames_spread_and_metadata(tmp_path):
    exp = tmp_path / "exp"
    meta, count = extract_frames(make_video(tmp_path / "a.mp4", seconds=3), exp, 5, 20)
    frames = sorted((exp / "frames").glob("*.jpg"))
    assert count == len(frames) and 1 <= count <= 5
    assert frames[0].name == "000001.jpg"
    md = json.loads((exp / "metadata.json").read_text(encoding="utf-8"))
    assert md["frame_count"] == count and set(md) == {
        "duration_s", "fps", "width", "height", "codec", "frame_count", "has_audio"}


def test_extract_frames_very_short_video_gets_first_frame(tmp_path):
    _, count = extract_frames(make_video(tmp_path / "a.mp4", seconds=0.1), tmp_path / "exp", 8, 20)
    assert count >= 1


def test_extract_frames_clears_old_frames(tmp_path):
    exp = tmp_path / "exp"
    (exp / "frames").mkdir(parents=True)
    (exp / "frames" / "000099.jpg").write_bytes(b"old")
    extract_frames(make_video(tmp_path / "a.mp4"), exp, 2, 20)
    assert not (exp / "frames" / "000099.jpg").exists()


def test_extract_frames_rejects_broken_or_missing_video(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video at all")
    with pytest.raises(ExtractionError):
        extract_frames(bad, tmp_path / "e1", 3, 20)
    with pytest.raises(ExtractionError):
        extract_frames(tmp_path / "missing.mp4", tmp_path / "e2", 3, 20)


# ---- đường chạy qua API ----

@pytest.fixture()
def user_h(make_user, login):
    return login(*make_user())


@pytest.fixture()
def seeded_lab(app):
    from app.seed import ensure_labs

    with app.state.session_factory() as db:
        ensure_labs(db)


def _upload(client, headers, path: Path) -> str:
    r = client.post(f"{API}/media-assets", headers=headers, data=FIELDS,
                    files={"file": ("clip.mp4", path.read_bytes(), "video/mp4")})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_deepfake_experiment_extracts_real_frames(client, app, user_h, seeded_lab, tmp_path, settings):
    asset = _upload(client, user_h, make_video(tmp_path / "a.mp4", seconds=2))
    r = client.post(f"{API}/labs/deepfake/experiments", json={"asset_id": asset, "frame_limit": 4}, headers=user_h)
    assert r.status_code == 202, r.text
    exp_id = r.json()["id"]
    assert app.state.orchestrator.wait_idle(60)
    with app.state.session_factory() as db:
        exp = db.get(Experiment, exp_id)
        assert exp.state == "done", exp.error_code
        res = db.scalar(select(LabResultRow).where(LabResultRow.experiment_id == exp_id))
        assert res.guard_passed == 1 and res.result_kind == "planned"
        text = json.dumps(res.result_data)
    events = client.get(f"{API}/experiments/{exp_id}/events", headers=user_h).json()["items"]
    assert any(event["event_type"] == "frames_extracted" for event in events)
    assert "not_integrated" in text
    assert "suspicion_score" not in text and "probability" not in text
    exp_dir = settings.storage_path / "experiments" / exp_id
    assert (exp_dir / "metadata.json").is_file() and list((exp_dir / "frames").glob("*.jpg"))


def test_unknown_asset_is_rejected_at_submit(client, user_h, seeded_lab):
    r = client.post(f"{API}/labs/deepfake/experiments", json={"asset_id": "med_doesnotexist"}, headers=user_h)
    assert r.status_code == 422
    assert r.json()["errors"][0]["field"] == "asset_id"


def test_asset_deleted_after_queueing_fails_job(app, seeded_lab, make_user):
    from app.models import Lab, User

    make_user()
    with app.state.session_factory() as db:
        user = db.scalar(select(User))
        lab = db.scalar(select(Lab).where(Lab.code == "deepfake"))
        exp = Experiment(user_id=user.id, lab_id=lab.id, state="queued",
                         input_data={"asset_id": "med_gone", "frame_limit": 3})
        db.add(exp)
        db.commit()
        exp_id = exp.id
    app.state.orchestrator._process(exp_id)  # media không còn trong CSDL → failed, không rơi về bản khung
    with app.state.session_factory() as db:
        exp = db.get(Experiment, exp_id)
        assert exp.state == "failed" and exp.error_code == "INTERNAL_ERROR"
