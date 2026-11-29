from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from sqlalchemy import select

from app.api.v1 import image_analyses
from app.models import Lab
from app.services.deepfake_detector import FIXED_WARNING, ModelLoadError
from tests.test_experiments_api import h, seeded  # noqa: F401

URL = "/api/v1/labs/deepfake/image-analyses"
BLANK = np.zeros((80, 80, 3), dtype=np.uint8)


def _set_deepfake_status(app, status: str) -> None:
    with app.state.session_factory() as db:
        db.scalar(select(Lab).where(Lab.code == "deepfake")).status = status
        db.commit()


@pytest.mark.parametrize(("extension", "content_type"), [(".jpg", "image/jpeg"), (".png", "image/png")])
def test_upload_encoded_image(client, h, extension, content_type):
    image = cv2.imencode(extension, BLANK)[1].tobytes()
    assert client.post(URL, content=image).status_code == 401
    headers = {**h, "Content-Type": content_type}
    response = client.post(URL, headers=headers, content=image)
    assert response.status_code == 200
    assert response.json() == {"status": "no_face", "suspicion_score": None, "warning": FIXED_WARNING}


def test_rejects_invalid_unknown_query_and_oversized_images(client, h, monkeypatch):
    assert client.post(f"{URL}?foo=1", headers={**h, "Content-Type": "image/png"}, content=b"x").status_code == 422
    assert client.post(URL, headers=h, content=b"text").status_code == 415
    headers = {**h, "Content-Type": "image/png"}
    assert client.post(URL, headers=headers, content=b"text").status_code == 422

    image = cv2.imencode(".png", BLANK)[1].tobytes()
    monkeypatch.setattr(image_analyses, "MAX_IMAGE_PIXELS", 79 * 80)
    assert client.post(URL, headers=headers, content=image).status_code == 413
    monkeypatch.setattr(image_analyses, "MAX_IMAGE_BYTES", len(image) - 1)
    assert client.post(URL, headers=headers, content=image).status_code == 413


def test_scores_only_with_configured_model_and_real_ceiling(client, app, h, settings, monkeypatch):
    monkeypatch.setattr(image_analyses.OpenCVFaceDetector, "extract_face", lambda self, image: BLANK)
    headers = {**h, "Content-Type": "image/png"}
    image = cv2.imencode(".png", BLANK)[1].tobytes()
    response = client.post(URL, headers=headers, content=image)
    assert response.status_code == 200
    assert response.json() == {"status": "model_not_configured", "suspicion_score": None, "warning": FIXED_WARNING}

    scorer = Mock()
    scorer.score_face.return_value = 0.42
    monkeypatch.setattr(image_analyses, "get_cached_scorer", lambda *args, **kwargs: scorer)
    settings.deepfake_model_path = "models/test.onnx"

    # Lab đang ở trần `simulated` → từ chối chấm điểm thật bằng 409 STATE_CONFLICT (SPEC G2)
    blocked = client.post(URL, headers=headers, content=image)
    assert blocked.status_code == 409 and blocked.json()["code"] == "STATE_CONFLICT"

    _set_deepfake_status(app, "real")
    response = client.post(URL, headers=headers, content=image)
    assert response.status_code == 200
    assert response.json() == {"status": "scored", "suspicion_score": 0.42, "warning": FIXED_WARNING}
    scorer.score_face.assert_called_once_with(BLANK)


def test_scores_full_image_without_a_face(client, app, h, monkeypatch):
    scorer = Mock(name="image_scorer")
    scorer.name = "test-image-model"
    scorer.sha256 = "0" * 64
    scorer.score.return_value = 0.7
    monkeypatch.setattr(image_analyses, "configured_image_scorer", lambda settings: scorer)
    monkeypatch.setattr(image_analyses.OpenCVFaceDetector, "extract_face", Mock(side_effect=AssertionError))
    headers = {**h, "Content-Type": "image/png"}
    image = cv2.imencode(".png", BLANK)[1].tobytes()

    # Chưa nâng trần `real` → 409 STATE_CONFLICT
    blocked = client.post(f"{URL}?analysis=ai_generated", headers=headers, content=image)
    assert blocked.status_code == 409 and blocked.json()["code"] == "STATE_CONFLICT"

    _set_deepfake_status(app, "real")
    response = client.post(f"{URL}?analysis=ai_generated", headers=headers, content=image)
    assert response.status_code == 200
    assert response.json() == {
        "status": "scored", "suspicion_score": 0.7, "model": "test-image-model",
        "verdict": "inconclusive", "decision_reason": "thresholds_unavailable",
        "warning": FIXED_WARNING,
    }
    assert np.array_equal(scorer.score.call_args.args[0], BLANK)


def test_face_detector_or_scorer_error_returns_503(client, app, h, settings, monkeypatch):
    headers = {**h, "Content-Type": "image/png"}
    image = cv2.imencode(".png", BLANK)[1].tobytes()

    monkeypatch.setattr(image_analyses, "OpenCVFaceDetector", Mock(side_effect=ModelLoadError("cascade lỗi")))
    r = client.post(URL, headers=headers, content=image)
    assert r.status_code == 503 and r.json()["code"] == "DEP_UNAVAILABLE"

    monkeypatch.undo()
    monkeypatch.setattr(image_analyses.OpenCVFaceDetector, "extract_face", lambda self, img: BLANK)
    bad_scorer = Mock()
    bad_scorer.score_face.side_effect = ValueError("bad output")
    monkeypatch.setattr(image_analyses, "get_cached_scorer", lambda *args, **kwargs: bad_scorer)
    settings.deepfake_model_path = "models/test.onnx"
    _set_deepfake_status(app, "real")
    r2 = client.post(URL, headers=headers, content=image)
    assert r2.status_code == 503 and r2.json()["code"] == "DEP_UNAVAILABLE"


def test_jpeg_parser_skips_standalone_markers():
    # SOI + TEM (0x01) + RST0 (0xD0) + SOF0 (width=320, height=240)
    sof0 = b"\xff\xc0\x00\x11\x08" + (240).to_bytes(2, "big") + (320).to_bytes(2, "big") + b"\x00" * 10
    data = bytearray(b"\xff\xd8\xff\x01\xff\xd0" + sof0)
    assert image_analyses._image_size(data, "image/jpeg") == (320, 240)
