# AI Security & Deepfake Lab

Ứng dụng học tập về AI Security và Deepfake, gồm backend FastAPI và frontend React/Vite. Frontend có đăng nhập, Dashboard, bốn Lab, biểu mẫu gọi API, trạng thái tải/lỗi, lịch sử phiên, nhật ký và tải báo cáo. Deepfake hỗ trợ tải video có khai báo căn cứ sử dụng và gửi tiền xử lý; detector chỉ chạy khi backend được cấu hình mô hình được phê duyệt. Prompt Injection cần Ollama; API Security chỉ gửi request đến sandbox cục bộ. Data Poisoning chạy mô phỏng an toàn trên dữ liệu tổng hợp tạo trong bộ nhớ; không dùng dataset, tệp hay mục tiêu bên ngoài.

## Yêu cầu

- Windows 10/11, PowerShell
- Python 3.10–3.12
- Node.js 20.19+ hoặc 22.12+
- npm đi kèm Node.js
- FFmpeg và FFprobe trong `PATH` để tải/tiền xử lý video Deepfake

Không cần khóa API hay tài khoản dịch vụ trả phí để khởi động phần cốt lõi.

## Cài đặt lần đầu

Mở hai cửa sổ PowerShell tại thư mục dự án `ai_security_lab` (thư mục chứa `backend`, `frontend`, `docs`).

### 1. Cài backend

Trong cửa sổ thứ nhất:

```powershell
Set-Location .\backend
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Nếu máy đã cài Python 3.11 hoặc 3.12 thay vì 3.10, thay `py -3.10` bằng `py -3.11` hoặc `py -3.12`. Có thể gọi Python trong virtual environment trực tiếp như trên, không cần thay đổi Execution Policy của PowerShell.

Tạo tệp cấu hình và khởi tạo CSDL (vẫn trong `backend`):

```powershell
Copy-Item .env.example .env
# Mở .env, điền JWT_SECRET (chuỗi ngẫu nhiên >= 16 ký tự), ví dụ sinh bằng:
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
.\.venv\Scripts\python.exe -m alembic upgrade head
```

Nạp dữ liệu khởi tạo (4 Lab + tài khoản admin/user). Mật khẩu lấy từ `SEED_*_PASSWORD` trong `.env`; nếu để trống, lệnh sẽ in mật khẩu ngẫu nhiên MỘT LẦN, hãy lưu lại. Chạy lại nhiều lần vẫn an toàn:

```powershell
.\.venv\Scripts\python.exe -m app.seed
```

Chạy test: `.\.venv\Scripts\python.exe -m pytest -q` (dùng CSDL tạm, không đụng `lab.db`).

`.env` không được commit. Nếu đã chạy migration bản cũ trước đó, xóa `backend/storage/lab.db*` rồi chạy lại `alembic upgrade head` (các migration 0001/0002 đã được chỉnh sửa trước khi hợp nhất).

### 2. Cài frontend

Trong cửa sổ PowerShell thứ hai:

```powershell
Set-Location .\frontend
npm ci
```

Nếu thư mục dự án không có `package-lock.json`, chạy `npm install` thay cho `npm ci`.

## Chạy ứng dụng

### Backend

Từ cửa sổ backend, đang ở `backend`:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Hoặc chạy một lệnh từ thư mục dự án (tự chạy `alembic upgrade head`, seed rồi khởi động uvicorn):

```powershell
.\scripts\start.ps1            # thêm -Reload khi phát triển, -NoSeed để bỏ qua seed, -Port 8001 để đổi cổng
```

- API: <http://127.0.0.1:8000>
- Kiểm tra sức khỏe (DB, worker, FFmpeg, Ollama trên Colab; không cần token): <http://127.0.0.1:8000/api/v1/health>
- Tài liệu API Swagger: <http://127.0.0.1:8000/docs>
- Kiểm tra danh sách Lab: <http://127.0.0.1:8000/api/v1/labs>

Nếu `/api/v1/health` báo `ffmpeg: down`, hãy cài FFmpeg (bao gồm `ffmpeg.exe` và `ffprobe.exe`), thêm thư mục `bin` vào `PATH`, rồi mở lại terminal và khởi động backend. Tải/tiền xử lý video cần phụ thuộc này. Prompt Injection cần cấu hình Ollama; các Lab khác vẫn có thể mở khi Ollama chưa cấu hình.

### Lab Prompt Injection với Ollama trên Colab

1. Chạy các ô notebook Colab (cài Ollama, tạo model `security-bot`, mở tunnel `cloudflared`) và copy link `https://….trycloudflare.com`.
2. Trong `backend\.env`: `OLLAMA_URL=<link>`, `OLLAMA_MODEL=security-bot`, `JOB_TIMEOUT_PROMPT_INJECTION=900`. Link **đổi mỗi lần** chạy lại ô tunnel; sửa `.env` rồi khởi động lại backend.
3. Kiểm tra <http://127.0.0.1:8000/api/v1/health>: phần `ollama` phải là `up`.
4. Đăng nhập trên web, mở Lab Prompt Injection, chọn ca cần chạy rồi dùng phần kết quả để chấm tay các lượt cần xem xét. API/payload chi tiết: `docs/integration.md` mục 13.

Mật khẩu admin do `seed` in MỘT LẦN nếu `SEED_ADMIN_PASSWORD` để trống; muốn đặt lại, điền `SEED_ADMIN_PASSWORD` trong `.env` rồi xóa `backend/storage/lab.db*` và chạy lại `scripts\start.ps1`.

### Frontend

Từ cửa sổ frontend, đang ở `frontend`:

```powershell
npm run dev
```

Mở địa chỉ được in ra bởi Vite, thông thường <http://localhost:5173>. Frontend chuyển tiếp đường dẫn `/api` sang backend ở `http://127.0.0.1:8000`; hãy để cả hai cửa sổ đang chạy. Dừng từng dịch vụ bằng `Ctrl+C`.

## Hướng dẫn sử dụng

1. Khởi động backend và frontend theo hướng dẫn trên, mở <http://localhost:5173>.
2. Đăng nhập bằng tài khoản đã seed. Nếu chưa có tài khoản user, đặt `SEED_USER_EMAIL` và `SEED_USER_PASSWORD` (ít nhất 8 ký tự) trong `backend\.env`, rồi từ `backend` chạy:

   ```powershell
   .\.venv\Scripts\python.exe -m app.seed
   ```

   Dùng email mới nếu tài khoản đã tồn tại; seed không thay đổi mật khẩu của tài khoản cũ.
3. Dashboard hiển thị danh sách Lab và số phiên từ API. Chọn Lab ở thanh bên hoặc thẻ Lab để mở chức năng.
4. **Deepfake:** chỉ tải video có quyền sử dụng; khai báo nguồn, nhãn và căn cứ đồng ý. Chọn video đã tải để chạy phân tích. Nếu không cấu hình detector, backend sẽ ghi rõ chỉ tiền xử lý hoặc chưa tích hợp mô hình.
5. **Prompt Injection:** cấu hình Ollama theo mục tiếp theo; chọn ca, nhánh baseline/phòng thủ và số lần lặp. Kết quả được lưu ở backend; các lượt chưa đủ cơ sở cần người dùng chấm tay.
6. **API Security:** chọn số request nhỏ và xác nhận đây là thử nghiệm trong sandbox cục bộ. Đích được backend cố định; giao diện không nhận URL đích tùy ý.
7. Mở **Lịch sử hoạt động** hoặc lịch sử trong từng Lab để xem trạng thái, kết quả, chỉ số, giới hạn và nhật ký. Phiên đã kết thúc có thể tải thành báo cáo Markdown.
8. **Data Poisoning** tạo dữ liệu phân loại tổng hợp, chia train/test, đổi nhãn ngẫu nhiên chỉ trên train và so sánh hai mô hình trên cùng test set sạch. Mô phỏng giới hạn 100–2.000 mẫu và tỷ lệ nhiễm 5–50%; kết quả được gắn nhãn `simulated`, không đại diện cho dữ liệu hay mô hình thực tế.

Các nhãn `real`, `simulated` và `planned` do backend trả về. Đọc thành phần, giới hạn và nhật ký trước khi diễn giải; nhãn `simulated` không đồng nghĩa mọi thành phần đều là mô phỏng.

## Kiểm tra nhanh

Với backend đang chạy, gọi API trực tiếp trong PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/
Invoke-RestMethod http://127.0.0.1:8000/api/v1/labs
```

Sau đó mở frontend và kiểm tra:

1. Đăng nhập thành công; thử sai mật khẩu để xác nhận lỗi được báo, đăng xuất rồi đăng nhập lại.
2. Dashboard tải đủ 4 Lab và số phiên; chuyển trang bằng sidebar, dùng refresh; tắt backend để kiểm tra trạng thái lỗi rồi bật lại.
3. Kiểm tra Deepfake: thiếu nguồn/căn cứ thì không gửi; tải video được phép sử dụng, chạy phân tích, xem nhãn, metrics, giới hạn và nhật ký. Không có mô hình thì không xuất hiện kết luận detector.
4. Khi Ollama `up`, chạy Prompt Injection với `PI-05` và `PI-12` ở baseline/phòng thủ; xem các lượt, chấm tay, xác nhận phiên và ASR được cập nhật.
5. Chạy API Security với số request thấp (ví dụ `5`); xác nhận chỉ gọi sandbox cục bộ và xem số request/HTTP/độ trễ do backend trả về.
6. Mở lịch sử toàn cục và lịch sử theo Lab; chọn phiên, xem chi tiết và nhật ký; tải báo cáo Markdown khi phiên kết thúc.
7. Chạy Data Poisoning với cấu hình mặc định; xác nhận kết quả ghi rõ dữ liệu tổng hợp và `simulated`.
8. Thu nhỏ cửa sổ để kiểm tra điều hướng, biểu mẫu, kết quả và bảng lịch sử trên màn hình nhỏ.
9. Khi kiểm thử Deepfake, chỉ dùng dữ liệu được phép; khi kiểm thử API Security, không gửi request đến hệ thống bên ngoài.

Lệnh kiểm tra frontend:

```powershell
Set-Location .\frontend
npm run build
npm run lint
```

## Kịch bản demo gợi ý (7–10 phút)

1. **Mở đầu (1 phút):** mục tiêu giáo dục, sandbox có kiểm soát, không thử lên hệ thống bên ngoài.
2. **Dashboard (1 phút):** đăng nhập, chỉ ra bốn Lab, trạng thái kết nối và số phiên được tải từ API; giải thích `real`/`simulated`/`planned`.
3. **API Security (1–2 phút):** chạy `burst-30` trên sandbox loopback để so sánh bật/tắt rate limiting; xem HTTP 200/429, độ trễ và giới hạn. Chỉ chạy số lượng nhỏ đã định trước.
4. **Prompt Injection (2 phút):** khi Ollama đã `up`, chạy `PI-05` và `PI-12` qua hai nhánh; mở nội dung phản hồi, chấm các lượt cần xem xét và nêu vì sao ASR có thể chưa đủ dữ liệu. Nếu Ollama không sẵn sàng, trình bày trạng thái phụ thuộc thay vì giả lập kết quả.
5. **Deepfake (2 phút):** dùng video mẫu có quyền sử dụng, cho xem metadata/tiền xử lý; giải thích detector chỉ có kết quả nếu mô hình được cấu hình và kiểm tra. Không dùng điểm mô hình như kết luận xác thực danh tính.
6. **Lịch sử và báo cáo (1 phút):** lọc phiên, xem nhật ký/giới hạn và tải báo cáo Markdown.
7. **Kết luận (1 phút):** trình bày giới hạn của bốn Lab, đặc biệt Data Poisoning chỉ là mô phỏng dữ liệu tổng hợp, không phải đánh giá trên dataset thật.

Gợi ý slide: (1) mục tiêu và nguyên tắc an toàn; (2) kiến trúc React–FastAPI–SQLite; (3) Dashboard và bốn trạng thái Lab; (4) demo API Security; (5) demo Prompt Injection; (6) Deepfake, đồng thuận và giới hạn detector; (7) lịch sử/QA/kết luận.

## Phạm vi hiện tại và phối hợp tích hợp

Frontend sử dụng các endpoint hiện có: `GET /api/v1/labs`, đăng nhập và hồ sơ, `GET/POST /api/v1/experiments`, `POST/GET /api/v1/media-assets`, nhật ký, báo cáo và Prompt Injection prompt-runs. Data Poisoning dùng cùng API experiment với các trường `sample_count`, `poison_rate`, `random_seed`; chỉ admin có thể bật/tắt Lab. Mọi chỉ số/kết quả trong UI lấy từ API, không được thay bằng dữ liệu mẫu tĩnh. Hợp đồng chi tiết và giới hạn nằm trong `docs/api-contract.md` và `docs/integration.md`.
