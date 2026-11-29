# Hướng dẫn & Báo cáo Mô hình Deepfake (TV3)

| | |
|---|---|
| **Phụ trách** | TV3 — AI Deepfake: mô hình & đánh giá |
| **Liên kết đặc tả** | `docs/spec/spec.md` (FR-DF-02, FR-DF-04, FR-DF-05, FR-DF-06, mục 6 & 9.3), `docs/integration.md` |
| **Mã nguồn chính** | `backend/app/services/deepfake_detector.py`, `backend/app/services/labs/deepfake.py`, `scripts/evaluate_deepfake.py` |

---

## 1. Kiến trúc dịch vụ detector (TV2 → TV3 → TV1)

```text
storage/experiments/<experiment_id>/     (TV2 bàn giao)
├─ metadata.json
├─ frames/000001.jpg ...
└─ audio.wav (không phân tích ở MVP - D-03)
          │
          ▼
app/services/deepfake_detector.py        (TV3)
├─ verify_model_sha256()                 kiểm toàn vẹn trọng số (Cổng 2)
├─ OpenCVFaceDetector                    cắt vùng khuôn mặt lớn nhất
├─ OnnxDeepfakeScorer                    chạy ONNX (onnxruntime hoặc cv2.dnn)
├─ aggregate_frame_scores()              trung vị điểm các khung hình có mặt
└─ classify_score()                      suspected | not_detected | insufficient_data
          │
          ▼
app/services/labs/deepfake.py            (LabService)
└─ Trả LabResult → result_guard (G1–G7) → SQLite (TV1)
```

## 2. Ba trạng thái vận hành trung thực

| Điều kiện | `components` | `result_kind` | `metrics` |
|---|---|---|---|
| Chưa có `frames/` từ TV2 (stub) | `pipeline: simulated` | `simulated` | `detector: "not_integrated"`, không có `suspicion_score`/`verdict` |
| Có `frames/` từ TV2, `DEEPFAKE_MODEL_PATH` rỗng (FR-DF-04) | `preprocess: real`, `detector: planned` | `planned` | `detector: "not_integrated"`, `frames_extracted`, không có `suspicion_score`/`verdict` |
| Có `frames/` từ TV2 + tệp `.onnx` hợp lệ (FR-DF-05) | `preprocess: real`, `detector: real` | `real` *(cần admin nâng `labs.status`)* | `suspicion_score`, `threshold`, `verdict`, `frames_analyzed`, `faces_detected`, `quality`, `inference_ms` |

- Tuyệt đối **không** đặt khóa `probability`, `accuracy`, `confidence_pct` ở cấp trên cùng của `metrics` (luật **G4**).
- Mọi kết quả luôn kèm cảnh báo cố định **FR-DF-06**: *"Không phải kết luận chắc chắn về danh tính hoặc sự thật của video."*

## 3. Cách kích hoạt mô hình ONNX trên máy cục bộ

1. Tải tệp trọng số mô hình phân loại mặt Deepfake định dạng `.onnx` (đầu vào NCHW `1×3×224×224` chuẩn ImageNet RGB, đầu ra 1 logit/score hoặc 2 logits `[original, synthetic]`), lưu vào `backend/models/deepfake.onnx` (thư mục/đuôi `.onnx` đã được `.gitignore` loại trừ, không commit).
2. Tính mã SHA-256 của tệp trọng số:
   ```powershell
   Get-FileHash backend\models\deepfake.onnx -Algorithm SHA256
   ```
3. Điền vào `backend/.env`:
   ```env
   DEEPFAKE_MODEL_PATH=./models/deepfake.onnx
   DEEPFAKE_MODEL_NAME=efficientnet-b0-ffpp-v1
   DEEPFAKE_MODEL_SHA256=<chuỗi 64 ký tự hex chữ thường>
   DEEPFAKE_THRESHOLD=0.5
   DEEPFAKE_MIN_FACES=3
   DEEPFAKE_INPUT_SIZE=224
   DEEPFAKE_OUTPUT_MODE=logit
   ```
   *(Đặt `DEEPFAKE_OUTPUT_MODE=probability` nếu tệp `.onnx` đã có sẵn lớp Sigmoid/Softmax ở đầu ra cuối; mặc định `logit` áp sigmoid/softmax ổn định số học).*
4. Sau khi có báo cáo đánh giá FPR/FNR/Precision bên dưới, `admin` nâng trần Lab:
   `PATCH /api/v1/labs/deepfake` với `{"status": "real"}`.

## 4. Quy trình đánh giá bộ test thật/giả (FPR / FNR / Precision)

1. Điền danh sách mẫu vào `datasets/demo/MANIFEST.csv` (bắt buộc đủ `filename`, `label`, `source`, `consent_ref`).
2. Dùng CLI tiền xử lý của TV2 để trích khung hình vào `datasets/demo/extracted/<filename>/frames/`. Giữ nguyên thư mục con và đuôi tệp trong cột `filename`. TV3 chỉ dùng thư mục cũ theo tên gốc khi tên đó là duy nhất trong manifest.
3. Chạy lệnh đánh giá:
   ```powershell
   backend\.venv\Scripts\python.exe scripts\evaluate_deepfake.py `
     --manifest datasets\demo\MANIFEST.csv `
     --frames-root datasets\demo\extracted `
     --model-path backend\models\deepfake.onnx `
     --model-name "efficientnet-b0-ffpp-v1" `
     --model-sha256 "<sha256>" `
     --threshold 0.5 `
     --out-report docs\deepfake-evaluation-report.md `
     --out-csv datasets\demo\results.csv
   ```
4. Nộp `datasets/demo/results.csv` và `docs/deepfake-evaluation-report.md` kèm kết quả khảo sát ngưỡng.

## 5. Ghi chú khi chưa tích hợp (MỞ-6 / FR-DF-04)

Nếu chốt phương án chưa tích hợp mô hình do giới hạn phần cứng hoặc chất lượng mô hình chưa đạt trên bộ test thật/giả:
- Để trống `DEEPFAKE_MODEL_PATH` trong `.env`.
- Giữ trần `labs.status = "simulated"` (kết quả khi có khung hình từ TV2 sẽ tự trả `result_kind = "planned"`, `detector = "not_integrated"`, qua cổng `result_guard` hợp lệ).
- Xuất báo cáo ghi chú chính thức bằng cờ `--not-integrated` của `scripts/evaluate_deepfake.py`.

## 6. Thử chế độ phát hiện nội dung tạo sinh

Backend hỗ trợ `analysis=ai_generated` cho ảnh và `"analysis": "ai_generated"` cho video. Chế độ này dùng mô hình ảnh ViT trên toàn khung hình và hoạt động với nội dung không có khuôn mặt. Các API tiếp tục dùng JWT và giới hạn tải lên của Lab.

### Trọng số cho bản thử nghiệm

Lưu `model_quantized.onnx` từ [bản xuất ONNX của ai-image-detect-distilled](https://huggingface.co/onnx-community/ai-image-detect-distilled-ONNX/blob/7f067e2/onnx/model_quantized.onnx) vào `backend/models/ai-image.onnx`. Mô hình nhận RGB `float32` dạng `[1,3,224,224]` với mean/std `0.5` và trả `logits` theo thứ tự `[fake, real]`. Điền vào `backend/.env` rồi khởi động lại backend.

```dotenv
AI_IMAGE_MODEL_PATH=./models/ai-image.onnx
AI_IMAGE_MODEL_SHA256=2851ac1386acd399576a205efce6d9e10e4167363317b74fa8259065a9ee7540
```

### Gửi ảnh qua PowerShell

Dùng token từ `POST /api/v1/auth/login`. Để chấm điểm bằng mô hình thật, quản trị viên cần nâng trần Lab bằng `PATCH /api/v1/labs/deepfake` với `{"status": "real"}` (nếu chưa nâng sẽ trả `409 STATE_CONFLICT`). Mọi phản hồi đều kèm trường `warning` theo FR-DF-06. Đổi `image/jpeg` thành `image/png` khi thử PNG.

```powershell
$api = 'http://127.0.0.1:8000/api/v1'
$headers = @{ Authorization = "Bearer $token" }
Invoke-RestMethod -Method Post -Uri "$api/labs/deepfake/image-analyses?analysis=ai_generated" `
  -Headers $headers -ContentType 'image/jpeg' -InFile 'C:\Videos\anh-thu.jpg'
```

### Gửi video qua worker hiện có

Để upload video, `ffprobe` phải có trong `PATH` của backend. Với bản [FFmpeg portable 9.0.2](https://github.com/GyanD/codexffmpeg/releases/tag/9.0.2) giải nén trong `backend/storage/tools`, chạy từ thư mục gốc.

```powershell
$env:Path = (Resolve-Path '.\backend\storage\tools\ffmpeg-9.0.2-essentials_build\bin').Path + ';' + $env:Path
.\scripts\start.ps1
```

Lab cần có `status: "real"` để cổng kiểm tra kết quả cho phép lưu điểm thật. Quản trị viên thiết lập trạng thái bằng `PATCH /api/v1/labs/deepfake` sau khi chấp thuận mô hình. Điền nguồn và tham chiếu quyền sử dụng trước khi tải video. Dùng `synthetic` cho mẫu được xác nhận là tạo sinh và `original` cho mẫu gốc.

```powershell
$video = 'C:\Videos\video-thu.mp4'
$source = Read-Host 'Nguồn video'
$consent = Read-Host 'Tham chiếu quyền sử dụng'
$asset = curl.exe --fail --silent --show-error -H "Authorization: $($headers.Authorization)" `
  -F "file=@$video" --form-string 'label=original' `
  --form-string "source=$source" --form-string "consent_ref=$consent" `
  "$api/media-assets" | ConvertFrom-Json
if (-not $asset.id) { throw 'Upload video thất bại.' }

$run = Invoke-RestMethod -Method Post -Uri "$api/labs/deepfake/experiments" `
  -Headers $headers -ContentType 'application/json' -Body (@{
    asset_id = $asset.id
    frame_limit = 8
    analysis = 'ai_generated'
  } | ConvertTo-Json)

Invoke-RestMethod -Uri "$api/experiments/$($run.id)" -Headers $headers | ConvertTo-Json -Depth 10
```

Khi `state` là `done`, xem `result.metrics.frame_scores` để đối chiếu điểm theo thời gian. `result.metrics.suspicion_score` là trung vị các điểm theo khung hình. Bản thử video lấy khung hình đều theo thời lượng và phân tích tín hiệu hình ảnh tĩnh. Kết luận video cần bộ ngưỡng được đánh giá riêng.

### Kết luận thật, AI và chưa đủ bằng chứng

Mô hình [Detectra/OpenFake](https://huggingface.co/s-gehring/detectra-openfake) dùng `AI_IMAGE_MODEL_PROFILE=detectra` với tệp ONNX từ phiên bản đã kiểm SHA-256. Trọng số được phát hành theo giấy phép CC BY-NC 4.0. Cấu hình này dùng được cho bản thử phi thương mại.

```dotenv
AI_IMAGE_MODEL_PATH=./models/detectra.onnx
AI_IMAGE_MODEL_SHA256=b5bd0fd699469b721b00f6a5626a2616b2b0a34283eece124d90451147ab7fc6
AI_IMAGE_MODEL_PROFILE=detectra
AI_DECISION_PROFILE_PATH=./models/generated-decisions.json
```

Đọc `verdict` và `decision_reason` trong kết quả ảnh hoặc `result.metrics` của video.

| `verdict` | Ý nghĩa |
|---|---|
| `likely_original` | Điểm nằm trong vùng nghiêng về mẫu gốc. |
| `likely_ai_generated` | Điểm nằm trong vùng nghiêng về ảnh hoặc video tạo sinh. |
| `inconclusive` | Điểm rơi giữa hai ngưỡng hoặc chưa có ngưỡng phù hợp với mô hình và loại tệp. |

Tạo hồ sơ ngưỡng từ tệp CSV `split,label,score`. Dùng `validation` để chọn ngưỡng và `test` để kiểm tra trên các mẫu độc lập. Nhãn hợp lệ là `original` và `synthetic`. Mỗi lớp trên mỗi tập cần tối thiểu 20 tệp. Với video, dùng điểm tổng hợp của từng video và chuyển thêm `--frame-count` khớp số khung hình đã phân tích.

```powershell
$modelSha = (Get-FileHash .\backend\models\detectra.onnx).Hash.ToLowerInvariant()
.\backend\.venv\Scripts\python.exe .\scripts\calibrate_generated_media.py `
  --scores .\backend\storage\scores.csv `
  --modality image --preprocessing detectra `
  --model-sha256 $modelSha `
  --output .\backend\models\generated-decisions.json
```

Script đặt ngưỡng mẫu gốc dưới mọi điểm AI đã biết ở tập validation và chỉ lưu từng ngưỡng đạt giới hạn lỗi trên cả hai tập. Khi đạt, đặt `AI_DECISION_PROFILE_PATH=./models/generated-decisions.json` trong `backend/.env` và khởi động lại. API áp dụng hồ sơ theo SHA-256 của trọng số, cách tiền xử lý và loại tệp. Hồ sơ video còn phải khớp số khung hình.

Trong thử nghiệm Detectra, ngưỡng mẫu gốc là `0.066067` và ngưỡng tạo sinh là `0.685717` (giá trị hiển thị đã làm tròn). Trên 92 mẫu kiểm tra từ [Synthbuster-Plus](https://huggingface.co/datasets/marco-willi/synthbuster-plus), có 58 nhãn đúng, 4 ảnh thật bị gắn nhãn AI và 30 ảnh chưa đủ bằng chứng. Ảnh thật trong mẫu thử đến từ RAISE. Kết quả còn phụ thuộc nguồn ảnh, cách nén và công cụ tạo ảnh.

Với video 8 khung hình, trên 52 clip kiểm tra từ [DeepAction](https://huggingface.co/datasets/faridlab/deepaction_v1), ngưỡng mẫu gốc nhận đúng 15/26 video thật và không gắn nhãn gốc cho 26 video tạo sinh. Ngưỡng AI thử nghiệm gắn nhầm 4/26 video thật, vượt mức lỗi 10%. Hồ sơ chỉ bật ngưỡng mẫu gốc cho video. Các video ngoài vùng này trả `inconclusive` cùng điểm theo thời gian.
