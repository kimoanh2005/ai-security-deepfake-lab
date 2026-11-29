from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from app.api.v1 import image_analyses
from tests.test_experiments_api import h, seeded  # noqa: F401

URL = "/api/v1/labs/deepfake/image-analyses"
BLANK = np.zeros((80, 80, 3), dtype=np.uint8)


@pytest.mark.parametrize(("extension", "content_type"), [(".jpg", "image/jpeg"), (".png", "image/png")])
def test_upload_encoded_image(client, h, extension, content_type):
    image = cv2.imencode(extension, BLANK)[1].tobytes()
    assert client.post(URL, content=image).status_code == 401
    headers = {**h, "Content-Type": content_type}
    response = client.post(URL, headers=headers, content=image)
    assert response.status_code == 200
    assert response.json() == {"status": "no_face", "suspicion_score": None}


def test_rejects_invalid_and_oversized_images(client, h, monkeypatch):
    assert client.post(URL, headers=h, content=b"text").status_code == 415
    headers = {**h, "Content-Type": "image/png"}
    assert client.post(URL, headers=headers, content=b"text").status_code == 422

    image = cv2.imencode(".png", BLANK)[1].tobytes()
    monkeypatch.setattr(image_analyses, "MAX_IMAGE_PIXELS", 79 * 80)
    assert client.post(URL, headers=headers, content=image).status_code == 413
    monkeypatch.setattr(image_analyses, "MAX_IMAGE_BYTES", len(image) - 1)
    assert client.post(URL, headers=headers, content=image).status_code == 413


def test_scores_only_with_configured_model(client, h, settings, monkeypatch):
    monkeypatch.setattr(image_analyses.OpenCVFaceDetector, "extract_face", lambda self, image: BLANK)
    headers = {**h, "Content-Type": "image/png"}
    image = cv2.imencode(".png", BLANK)[1].tobytes()
    response = client.post(URL, headers=headers, content=image)
    assert response.status_code == 200
    assert response.json() == {"status": "model_not_configured", "suspicion_score": None}

    scorer = Mock()
    scorer.score_face.return_value = 0.42
    monkeypatch.setattr(image_analyses, "get_cached_scorer", lambda *args, **kwargs: scorer)
    settings.deepfake_model_path = "models/test.onnx"
    response = client.post(URL, headers=headers, content=image)
    assert response.status_code == 200
    assert response.json() == {"status": "scored", "suspicion_score": 0.42}
    scorer.score_face.assert_called_once_with(BLANK)


def test_scores_full_image_without_a_face(client, h, monkeypatch):
    scorer = Mock(name="image_scorer")
    scorer.name = "test-image-model"
    scorer.score.return_value = 0.7
    monkeypatch.setattr(image_analyses, "configured_image_scorer", lambda settings: scorer)
    monkeypatch.setattr(image_analyses.OpenCVFaceDetector, "extract_face", Mock(side_effect=AssertionError))
    headers = {**h, "Content-Type": "image/png"}
    image = cv2.imencode(".png", BLANK)[1].tobytes()
    response = client.post(f"{URL}?analysis=ai_generated", headers=headers, content=image)
    assert response.status_code == 200
    assert response.json() == {
        "status": "scored", "suspicion_score": 0.7, "model": "test-image-model",
        "verdict": "inconclusive", "decision_reason": "thresholds_unavailable",
    }
    assert np.array_equal(scorer.score.call_args.args[0], BLANK)
