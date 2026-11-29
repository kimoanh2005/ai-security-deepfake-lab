"""Fit verdict thresholds on validation scores and check them on a separate test split."""
import argparse
import csv
import json
import math
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import get_args

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import GeneratedModelProfile
from app.services.generated_decisions import DecisionBand, DecisionProfile


def load_scores(path: Path) -> dict[str, dict[str, list[float]]]:
    splits = {split: {label: [] for label in ("original", "synthetic")} for split in ("validation", "test")}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            score = float(row["score"])
            if not math.isfinite(score) or not 0 <= score <= 1:
                raise ValueError("score must be finite and between 0 and 1")
            splits[row["split"]][row["label"]].append(score)
    if any(len(scores) < 20 for classes in splits.values() for scores in classes.values()):
        raise ValueError("at least 20 items of each class per split are required")
    return splits


def measure(classes: dict[str, list[float]], band: DecisionBand) -> dict:
    originals, synthetics = classes["original"], classes["synthetic"]
    hits_original = sum(band.original_max is not None and score <= band.original_max for score in originals)
    hits_ai = sum(band.synthetic_min is not None and score >= band.synthetic_min for score in synthetics)
    false_ai = sum(band.synthetic_min is not None and score >= band.synthetic_min for score in originals)
    false_original = sum(band.original_max is not None and score <= band.original_max for score in synthetics)
    return {
        "original_count": len(originals), "synthetic_count": len(synthetics),
        "correct_original": hits_original, "correct_ai": hits_ai,
        "false_ai": false_ai, "false_original": false_original,
        "false_ai_rate": false_ai / len(originals), "false_original_rate": false_original / len(synthetics),
        "ai_precision": hits_ai / (hits_ai + false_ai) if hits_ai + false_ai else 0,
        "original_precision": hits_original / (hits_original + false_original) if hits_original + false_original else 0,
        "inconclusive": len(originals) + len(synthetics) - hits_original - hits_ai - false_ai - false_original,
    }


def fit_band(validation: dict[str, list[float]], max_error: float, frame_count: int | None = None) -> DecisionBand:
    originals, synthetics = sorted(validation["original"]), sorted(validation["synthetic"])
    # Keep the original threshold below every known synthetic in validation.
    original_max: float | None = math.nextafter(synthetics[0], -1.0) if synthetics[0] > 0.0 else None
    ai_index = len(originals) - math.floor(len(originals) * max_error) - 1
    ai_edge = originals[ai_index]
    candidate_min = max(
        (ai_edge + originals[min(len(originals) - 1, ai_index + 1)]) / 2,
        math.nextafter(ai_edge, 2.0),
    )
    synthetic_min: float | None = candidate_min if candidate_min <= 1.0 else None
    if original_max is not None and synthetic_min is not None and original_max >= synthetic_min:
        middle = (original_max + synthetic_min) / 2
        original_max, synthetic_min = math.nextafter(middle, 0.0), math.nextafter(middle, 1.0)
    if original_max is None and synthetic_min is None:
        raise ValueError("cannot fit valid decision thresholds within [0, 1]")
    return DecisionBand(original_max=original_max, synthetic_min=synthetic_min, frame_count=frame_count)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scores", type=Path, required=True, help="CSV with split,label,score")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model-sha256", required=True)
    parser.add_argument("--preprocessing", choices=get_args(GeneratedModelProfile), required=True)
    parser.add_argument("--modality", choices=("image", "video"), required=True)
    parser.add_argument("--frame-count", type=int)
    parser.add_argument("--max-error", type=float, default=0.10)
    args = parser.parse_args()
    if not 0 < args.max_error <= 0.25 or ((args.modality == "video") != (args.frame_count is not None)):
        parser.error("use max-error in (0, 0.25] and provide frame-count only for video")

    try:
        splits = load_scores(args.scores)
        band = fit_band(splits["validation"], args.max_error / 2, args.frame_count)
    except (KeyError, OSError, ValueError) as exc:
        parser.error(str(exc))
    stats = {split: measure(classes, band) for split, classes in splits.items()}
    accepted = {
        label: all(
            metrics[f"false_{label}_rate"] <= args.max_error
            and metrics[f"correct_{label}"] >= 3
            and metrics[f"{label}_precision"] >= 0.8
            for metrics in stats.values()
        )
        for label in ("original", "ai")
    }
    print(json.dumps({"passed": any(accepted.values()), "accepted": accepted, "candidate_thresholds": band.model_dump(), **stats}, indent=2))
    if not any(accepted.values()):
        return 1

    band = DecisionBand(
        original_max=band.original_max if accepted["original"] else None,
        synthetic_min=band.synthetic_min if accepted["ai"] else None,
        frame_count=args.frame_count,
    )

    profile = DecisionProfile(model_sha256=args.model_sha256, preprocessing=args.preprocessing, **{args.modality: band})
    if args.output.exists():
        current = DecisionProfile.model_validate_json(args.output.read_bytes())
        if (profile.model_sha256, profile.preprocessing) != (current.model_sha256, current.preprocessing):
            parser.error("existing profile belongs to another model or preprocessing pipeline")
        profile = current.model_copy(update={args.modality: band})
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent, delete=False) as temporary:
        pending = Path(temporary.name)
        temporary.write(profile.model_dump_json(indent=2, exclude_none=True) + "\n")
    try:
        pending.replace(args.output)
    finally:
        pending.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
