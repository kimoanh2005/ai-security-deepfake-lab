# Tiền xử lý Video — Hợp đồng & Hướng dẫn TV2

| | |
|---|---|
| **Phụ trách** | TV2 — Video Preprocessing (Lab 01 Deepfake) |
| **Liên kết đặc tả** | `docs/spec/spec.md` (FR-DF-01/03/04/05/06, D-03, mục 5.4, 9.3, 10.1), `docs/integration.md`, `docs/deepfake-evaluation.md` |
| **Mã nguồn chính** | `backend/app/services/video_service.py`, `backend/app/services/labs/deepfake.py`, `backend/app/jobs/orchestrator.py`, `scripts/preprocess_video.py` |

---

## 1. Luồng xử lý TV1 → TV2 → TV3

```text
POST /api/v1/media-assets (TV1)
  └─ kiểm magic bytes, dung lượng, thời lượng -> lưu storage/<32hex>.<ext> + bảng media_assets
        │
POST /api/v1/labs/deepfake/experiments { asset_id, frame_limit }
        │
Orchestrator worker (TV1)
  └─ tra MediaAsset theo asset_id -> truyền MediaRef qua RunContext.media_assets (service không chạm DB)
        │
TV2 — app/services/video_service.py
  ├─ safe_storage_path(storage_dir, file_path) + kiểm tồn tại, đọc được, kích thước, magic bytes
  ├─ probe_video_metadata() (ffprobe không shell=True, fallback OpenCV) + kiểm max_video_seconds
  ├─ trích frame theo luồng (O(1) RAM, luôn cap.release(), kiểm ctx.check())
  ├─ phát hiện nhiều khuôn mặt (OpenCV Haar Cascade), kiểm chất lượng & cắt face crop 224×224
  ├─ tách audio.wav bằng FFmpeg nếu video có luồng âm thanh (SPEC D-03, MVP không phân tích)
  └─ ghi nguyên tử (.tmp_* -> experiments/<experiment_id>/) + metadata.json
        │
TV3 — app/services/deepfake_detector.py
  └─ đọc thẳng face crops hợp lệ từ metadata.json -> chuẩn hóa RGB float32 ImageNet NCHW -> ONNX
```

---

## 2. Cấu trúc thư mục bàn giao TV2 → TV3 (khớp SPEC 9.3)

```text
storage/experiments/<experiment_id>/
├─ metadata.json
├─ frames/
│  ├─ 000001.jpg
│  └─ 000002.jpg
├─ faces/
│  ├─ 000001_face_001.jpg
│  ├─ 000001_face_002.jpg
│  └─ 000002_face_001.jpg
└─ audio.wav                  (chỉ tạo khi video có âm thanh và FFmpeg sẵn có — D-03)
```

---

## 3. Hợp đồng `metadata.json` & chuẩn hóa tensor cho TV3

`metadata.json` giữ đồng thời **các khóa phẳng bắt buộc của SPEC 9.3** (`duration_s`, `fps`, `width`, `height`, `codec`, `frame_count`, `has_audio`) và các khối chi tiết của TV2 (`video`, `preprocessing`, `tensor_contract`, `frames`):

```json
{
  "experiment_id": "exp_...",
  "asset_id": "med_...",
  "status": "completed",
  "reason": null,
  "duration_s": 5.0,
  "fps": 25.0,
  "width": 640,
  "height": 480,
  "codec": "h264",
  "container": "mov,mp4,m4a,3gp,3g2,mj2",
  "frame_count": 24,
  "has_audio": true,
  "audio_path": "audio.wav",
  "video": {
    "container": "mov,mp4,m4a,3gp,3g2,mj2",
    "codec": "h264",
    "duration_seconds": 5.0,
    "fps": 25.0,
    "width": 640,
    "height": 480,
    "total_frames": 125,
    "has_audio": true
  },
  "preprocessing": {
    "sampling_strategy": "uniform",
    "sample_fps": null,
    "frame_interval": null,
    "frame_limit": 24,
    "max_image_dim": 1280,
    "face_input_size": 224,
    "min_face_size": 40,
    "min_faces_required": 3,
    "total_frames": 125,
    "sampled_frames": 24,
    "faces_detected": 25,
    "valid_faces": 24,
    "face_crops_created": 24
  },
  "tensor_contract": {
    "input_type": "face_crop",
    "input_size": 224,
    "color_order": "RGB",
    "dtype": "float32",
    "layout": "NCHW",
    "batch_shape": ["N", 3, 224, 224],
    "normalization": "imagenet",
    "scale": "1/255",
    "mean": [0.485, 0.456, 0.406],
    "std": [0.229, 0.224, 0.225],
    "no_face_policy": "skip_and_report_insufficient_data"
  },
  "frames": [
    {
      "frame_id": 1,
      "source_frame_index": 0,
      "timestamp_seconds": 0.0,
      "path": "frames/000001.jpg",
      "width": 640,
      "height": 480,
      "faces": [
        {
          "face_id": 1,
          "path": "faces/000001_face_001.jpg",
          "bbox": [120, 80, 350, 310],
          "crop_bbox": [74, 34, 396, 356],
          "size": [224, 224],
          "valid": true
        }
      ]
    }
  ]
}
```

### Quy tắc đồng bộ với TV3

- **Đầu vào TV3:** ảnh cắt khuôn mặt (`faces/*.jpg`) đã căn lề (`margin=0.2`) và chuẩn kích thước `DEEPFAKE_INPUT_SIZE × DEEPFAKE_INPUT_SIZE` (mặc định `224×224`).
- **Hàm dùng chung:** `face_bgr_to_tensor()` và `load_face_batch()` trong `app/services/video_service.py` dùng chung trực tiếp bởi TV3 (`deepfake_detector._preprocess_face`) → đảm bảo cùng thứ tự màu RGB, `float32`, chia `255.0`, chuẩn hóa ImageNet `(mean, std)` và layout `NCHW`.
- **Phân biệt đại lượng:** kiểm tra ngưỡng tối thiểu luôn dựa trên `valid_faces >= DEEPFAKE_MIN_FACES`, không bao giờ dùng `sampled_frames` hay `total_frames`.

---

## 4. Trạng thái xử lý & ngoại lệ

| Tình huống | Trạng thái TV2 | Hành vi pipeline |
|---|---|---|
| Hợp lệ, `valid_faces >= min_faces` | `completed` | Bàn giao TV3 (Mode 2 `planned` nếu chưa có ONNX, Mode 3 `real` nếu có ONNX) |
| Có frame nhưng `valid_faces == 0` | `insufficient_data` (`no_face`) | Vẫn lưu `frames/` và `metadata.json`; TV3 trả `verdict="insufficient_data"`, `suspicion_score=null` |
| Có mặt nhưng `0 < valid_faces < min_faces` | `insufficient_data` (`low_face_count`) | Lưu `frames/`, `faces/`, `metadata.json`; TV3 trả `verdict="insufficient_data"`, `suspicion_score=null` |
| `asset_id` không tồn tại khi gửi yêu cầu | HTTP `422 VALIDATION_ERROR` | Báo lỗi ở trường `asset_id` trước khi xếp hàng |
| Bản ghi media bị xóa sau khi xếp hàng, tệp thiếu hoặc đường dẫn không hợp lệ | Experiment `state="failed"` | TV2 dọn kết quả tạm khi lỗi phát sinh trong tiền xử lý |
| Video hỏng / sai magic bytes / không giải mã được / 0 frame | `failed` (`unsupported_media`, `decode_failed`, `no_frames_extracted`) | Dọn thư mục tạm; experiment `state="failed"` |
| Vượt dung lượng / thời lượng cấu hình | `failed` (`video_too_large`, `video_too_long`) | Dọn thư mục tạm; experiment `state="failed"` |
| Worker chạy lại cùng `experiment_id` | An toàn | Ghi vào `.tmp_*` rồi thay thế nguyên tử; dữ liệu cũ không bao giờ bị trộn |

---

## 5. Cấu hình (`.env` / `app/config.py`)

| Biến | Mặc định | Giải thích |
|---|---|---|
| `MAX_UPLOAD_MB` | `50` | Dung lượng tối đa video (MB) |
| `MAX_VIDEO_SECONDS` | `60` | Thời lượng tối đa video (giây) |
| `FFPROBE_TIMEOUT` | `10` | Timeout lệnh `ffprobe` (giây) |
| `FFMPEG_TIMEOUT` | `30` | Timeout lệnh `ffmpeg` tách `audio.wav` (giây) |
| `MAX_FRAMES` | `24` | Số frame tối đa trích mỗi video |
| `PREPROCESS_SAMPLING_STRATEGY` | `uniform` | `uniform` (đều toàn video) \| `fps` \| `interval` |
| `PREPROCESS_SAMPLE_FPS` | `1.0` | Số frame/giây khi chiến lược là `fps` |
| `PREPROCESS_FRAME_INTERVAL` | `1` | Bước nhảy frame khi chiến lược là `interval` |
| `PREPROCESS_MAX_IMAGE_DIM` | `1280` | Cạnh dài tối đa của ảnh khung hình (giữ tỉ lệ) |
| `PREPROCESS_JPEG_QUALITY` | `90` | Chất lượng nén JPEG (`50..100`) |
| `PREPROCESS_FACE_MARGIN` | `0.2` | Tỷ lệ mở rộng biên bbox mặt (khớp TV3) |
| `PREPROCESS_MIN_FACE_SIZE` | `40` | Kích thước tối thiểu (px) để khuôn mặt hợp lệ |
| `PREPROCESS_MIN_FACE_LAPLACIAN_VAR` | `0` | Ngưỡng độ nét Laplacian (`0` = tắt lọc mờ) |
| `PREPROCESS_MAX_FACES_PER_FRAME` | `10` | Số khuôn mặt tối đa xử lý trên mỗi khung hình |
| `DEEPFAKE_INPUT_SIZE` | `224` | Kích thước face crop đầu vào ONNX (đồng bộ TV3) |
| `DEEPFAKE_MIN_FACES` | `3` | Số khuôn mặt hợp lệ tối thiểu (đồng bộ TV3) |

---

## 6. Cách chạy tiền xử lý

### Chạy trong pipeline backend (end-to-end)
1. Tải video qua `POST /api/v1/media-assets` (kèm `label`, `source`, `consent_ref`) → nhận `asset_id` (`med_...`).
2. Tạo experiment: `POST /api/v1/labs/deepfake/experiments` với `{"asset_id": "med_...", "frame_limit": 24}`.
3. Worker tự chạy TV2 → ghi `storage/experiments/<experiment_id>/` → chuyển sang TV3.

### Chạy độc lập qua CLI (phục vụ đánh giá TV3)

Với `--video`, chọn thư mục đầu ra riêng cho TV2. CLI có thể ghi lại kết quả trong thư mục rỗng hoặc thư mục chỉ chứa kết quả TV2 đã khai báo trong `metadata.json`. Nếu có tệp khác hoặc lần chạy mới thất bại, CLI giữ lại nội dung hiện có.

Với `--manifest`, mỗi mẫu dùng đường dẫn đầy đủ trong cột `filename`, gồm cả thư mục con và đuôi tệp. Ví dụ, kết quả của `a/clip.mp4` nằm tại `extracted/a/clip.mp4/frames/`.

```powershell
# Tiền xử lý một video lẻ
backend\.venv\Scripts\python.exe scripts\preprocess_video.py `
  --video path\to\sample.mp4 `
  --out-dir datasets\demo\extracted\sample `
  --frame-limit 24

# Tiền xử lý hàng loạt theo MANIFEST.csv rồi đánh giá bằng TV3
backend\.venv\Scripts\python.exe scripts\preprocess_video.py `
  --manifest datasets\demo\MANIFEST.csv `
  --videos-root datasets\demo\videos `
  --out-dir datasets\demo\extracted
```

### Chạy bộ kiểm thử TV2
```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest tests/test_video_preprocessing.py tests/test_deepfake_detector.py -v
```
