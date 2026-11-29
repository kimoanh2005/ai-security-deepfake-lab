"""CLI tiền xử lý video (TV2) cho một video lẻ hoặc cả bộ `datasets/demo/MANIFEST.csv`.

Đầu ra tương thích trực tiếp với TV3 (`analyze_experiment_dir` và `scripts/evaluate_deepfake.py`):
    <out-dir>/
    ├─ metadata.json
    ├─ frames/000001.jpg ...
    ├─ faces/000001_face_001.jpg ...
    └─ audio.wav (nếu có)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.deepfake_detector import load_manifest  # noqa: E402
from app.services.video_service import (  # noqa: E402
    OpenCVMultiFaceDetector,
    PreprocessConfig,
    VideoPreprocessError,
    preprocess_video_file,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tiền xử lý video (TV2) tạo frames/, faces/, audio.wav và metadata.json cho TV3.")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--video", type=Path, help="Đường dẫn một tệp video đầu vào.")
    src.add_argument("--manifest", type=Path, help="Tệp MANIFEST.csv để tiền xử lý hàng loạt cho TV3.")
    parser.add_argument("--videos-root", type=Path, default=ROOT / "datasets" / "demo" / "videos",
                        help="Thư mục chứa video tương ứng với cột filename trong MANIFEST.csv.")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "datasets" / "demo" / "extracted",
                        help="Với --video là thư mục đích; với --manifest chứa một thư mục theo đường dẫn filename đầy đủ.")
    parser.add_argument("--frame-limit", type=int, default=24)
    parser.add_argument("--strategy", choices=("uniform", "fps", "interval"), default="uniform")
    parser.add_argument("--sample-fps", type=float, default=1.0)
    parser.add_argument("--frame-interval", type=int, default=1)
    parser.add_argument("--max-image-dim", type=int, default=1280)
    parser.add_argument("--input-size", type=int, default=224)
    parser.add_argument("--min-faces", type=int, default=3)
    parser.add_argument("--max-video-seconds", type=float, default=60.0)
    args = parser.parse_args(argv)

    config = PreprocessConfig(
        frame_limit=args.frame_limit,
        sampling_strategy=args.strategy,
        sample_fps=args.sample_fps,
        frame_interval=args.frame_interval,
        max_image_dim=args.max_image_dim,
        face_input_size=args.input_size,
        min_faces_required=args.min_faces,
        max_video_seconds=args.max_video_seconds,
    )
    detector = OpenCVMultiFaceDetector(min_size=config.min_face_size, max_faces=config.max_faces_per_frame)

    if args.video is not None:
        try:
            res = preprocess_video_file(
                args.video,
                args.out_dir,
                experiment_id=args.out_dir.name,
                asset_id=args.video.stem,
                config=config,
                face_detector=detector,
                clean_stale_on_failure=False,
            )
        except VideoPreprocessError as exc:
            print(f"[LOI] {exc.reason}: {exc.detail}", file=sys.stderr)
            return 1
        print(
            f"[OK] status={res.status} reason={res.reason} frames={res.sampled_frames}/{res.total_frames} "
            f"faces={res.valid_faces}/{res.faces_detected} audio={res.audio_path} -> {res.output_dir}"
        )
        return 0

    items = load_manifest(args.manifest)
    failed = 0
    videos_root = args.videos_root.resolve()
    output_root = args.out_dir.resolve()
    for item in items:
        filename = Path(item.filename)
        video_file = (videos_root / filename).resolve()
        target_dir = output_root / filename
        if (filename.anchor or not filename.parts or ".." in filename.parts
                or not video_file.is_relative_to(videos_root) or target_dir.resolve() != target_dir):
            print(f"[BO QUA] Đường dẫn không an toàn: {item.filename}", file=sys.stderr)
            failed += 1
            continue
        try:
            res = preprocess_video_file(
                video_file,
                target_dir,
                experiment_id=f"batch_{filename.as_posix()}",
                asset_id=item.filename,
                config=config,
                face_detector=detector,
                clean_stale_on_failure=False,
            )
            print(
                f"[OK] {item.filename}: status={res.status} frames={res.sampled_frames} "
                f"valid_faces={res.valid_faces}/{res.faces_detected}"
            )
        except VideoPreprocessError as exc:
            print(f"[LOI] {item.filename}: {exc.reason} ({exc.detail})", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
