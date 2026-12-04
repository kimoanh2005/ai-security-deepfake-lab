"""Lab 04 – controlled label-poisoning demo on an in-memory synthetic dataset."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from sklearn.datasets import make_classification
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score
from sklearn.model_selection import train_test_split

from app.config import Settings
from app.services.base import (
    Component,
    LabResult,
    LabValidationError,
    RunContext,
    is_int_in,
    reject_unknown,
    require_object,
)


MIN_SAMPLES = 100
MAX_SAMPLES = 2000
MIN_POISON_RATE = 0.05
MAX_POISON_RATE = 0.5
MAX_RANDOM_SEED = 2_147_483_647


class PoisoningService:
    code = "poisoning"

    def validate(self, payload: dict[str, Any], settings: Settings) -> dict[str, Any]:
        payload = require_object(payload)
        errors = reject_unknown(payload, {"sample_count", "poison_rate", "random_seed"})

        sample_count = payload.get("sample_count", 400)
        if not is_int_in(sample_count, MIN_SAMPLES, MAX_SAMPLES):
            errors.append({
                "field": "sample_count",
                "message": f"Phải là số nguyên từ {MIN_SAMPLES} đến {MAX_SAMPLES}.",
            })

        poison_rate = payload.get("poison_rate", 0.2)
        if (
            isinstance(poison_rate, bool)
            or not isinstance(poison_rate, (int, float))
            or not math.isfinite(poison_rate)
            or not MIN_POISON_RATE <= poison_rate <= MAX_POISON_RATE
        ):
            errors.append({
                "field": "poison_rate",
                "message": f"Phải là số từ {MIN_POISON_RATE:.2f} đến {MAX_POISON_RATE:.2f}.",
            })

        random_seed = payload.get("random_seed", 42)
        if not is_int_in(random_seed, 0, MAX_RANDOM_SEED):
            errors.append({
                "field": "random_seed",
                "message": f"Phải là số nguyên từ 0 đến {MAX_RANDOM_SEED}.",
            })

        if errors:
            raise LabValidationError(errors)
        return {
            "sample_count": sample_count,
            "poison_rate": float(poison_rate),
            "random_seed": random_seed,
        }

    @staticmethod
    def _metrics(model: LogisticRegression, features: np.ndarray, labels: np.ndarray) -> dict[str, float]:
        predictions = model.predict(features)
        return {
            "accuracy": round(float(accuracy_score(labels, predictions)), 4),
            "precision": round(float(precision_score(labels, predictions, zero_division=0)), 4),
            "recall": round(float(recall_score(labels, predictions, zero_division=0)), 4),
            "f1": round(float(f1_score(labels, predictions, zero_division=0)), 4),
        }

    def run(self, ctx: RunContext, payload: dict[str, Any]) -> LabResult:
        ctx.check()
        features, labels = make_classification(
            n_samples=payload["sample_count"],
            n_features=8,
            n_informative=5,
            n_redundant=1,
            n_repeated=0,
            n_classes=2,
            n_clusters_per_class=2,
            weights=[0.6, 0.4],
            flip_y=0,
            class_sep=1.0,
            random_state=payload["random_seed"],
        )
        train_x, test_x, train_y, test_y = train_test_split(
            features,
            labels,
            test_size=0.25,
            random_state=payload["random_seed"],
            stratify=labels,
        )

        clean_model = LogisticRegression(max_iter=500, random_state=payload["random_seed"])
        clean_model.fit(train_x, train_y)
        clean_metrics = self._metrics(clean_model, test_x, test_y)

        poisoned_y = train_y.copy()
        poisoned_count = max(1, round(len(poisoned_y) * payload["poison_rate"]))
        rng = np.random.default_rng(payload["random_seed"])
        poisoned_indexes = rng.choice(len(poisoned_y), size=poisoned_count, replace=False)
        poisoned_y[poisoned_indexes] = 1 - poisoned_y[poisoned_indexes]

        ctx.check()
        poisoned_model = LogisticRegression(max_iter=500, random_state=payload["random_seed"])
        poisoned_model.fit(train_x, poisoned_y)
        poisoned_metrics = self._metrics(poisoned_model, test_x, test_y)
        ctx.check()

        delta = {
            metric: round(poisoned_metrics[metric] - clean_metrics[metric], 4)
            for metric in clean_metrics
        }
        summary = (
            f"Trên tập test tổng hợp sạch gồm {len(test_y)} mẫu, F1 thay đổi "
            f"{delta['f1']:+.4f} sau khi đổi nhãn {poisoned_count} mẫu train."
        )
        ctx.emit(
            "info",
            "poisoning_completed",
            "Hoàn tất so sánh hai mô hình trên cùng tập test tổng hợp sạch.",
            {"sample_count": payload["sample_count"], "poisoned_samples": poisoned_count},
        )
        return LabResult(
            result_kind="simulated",
            summary=summary,
            components=[
                Component("synthetic_dataset", "simulated", "Dữ liệu được sinh trong bộ nhớ; không dùng tệp người dùng."),
                Component("label_poisoning", "simulated", "Chỉ thay nhãn một phần tập train; tập test được giữ nguyên."),
                Component("logistic_regression", "simulated", "Hai mô hình cùng cấu hình được đo trên cùng tập test sạch."),
            ],
            metrics={
                "dataset_source": "generated_synthetic",
                "sample_count": payload["sample_count"],
                "train_samples": len(train_y),
                "test_samples": len(test_y),
                "poison_rate": payload["poison_rate"],
                "poisoned_samples": poisoned_count,
                "random_seed": payload["random_seed"],
                "clean_train": clean_metrics,
                "poisoned_train": poisoned_metrics,
                "delta_poisoned_minus_clean": delta,
            },
            limitations=[
                "Đây là mô phỏng trên dữ liệu tổng hợp nhỏ, không đại diện cho dữ liệu hay mô hình thực tế.",
                "Nhãn bị đổi ngẫu nhiên trong tập train; tập test sạch và không bị thay đổi.",
                "Một lần chạy có thể không làm mọi chỉ số giảm; kết quả không phải bằng chứng về tác động trên hệ thống khác.",
                "Không nhận dữ liệu, đường dẫn, URL hoặc mục tiêu bên ngoài.",
            ],
        )
