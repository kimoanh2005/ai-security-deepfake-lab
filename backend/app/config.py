from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[1]  # thư mục backend/
GeneratedModelProfile = Literal["vit", "detector_v2", "detectra"]
DeepfakeOutputMode = Literal["logit", "probability"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    jwt_secret: str = Field(min_length=16)  # bắt buộc, thiếu hoặc quá ngắn là báo lỗi ngay
    jwt_expire_minutes: int = Field(default=60, ge=1)
    login_rate_limit_per_minute: int = Field(default=10, ge=1)  # số lần thử đăng nhập/phút/IP
    # Giới hạn tần suất API điều khiển (FR-SEC): đếm theo người dùng, cửa sổ trượt 60 giây, trong bộ nhớ (1 tiến trình).
    api_rate_limit_per_minute: int = Field(default=120, ge=1)    # mọi request đã xác thực tới labs/experiments/media-assets
    heavy_rate_limit_per_minute: int = Field(default=10, ge=1)   # thao tác tốn tài nguyên: tạo experiment, tải tệp lên
    max_queued_jobs: int = Field(default=20, ge=1)               # trần số job đang chờ trong hàng đợi (không tính job đang chạy)
    db_path: str = "./storage/lab.db"
    storage_dir: str = "./storage"
    cors_origins: str = "http://localhost:5173"
    # Ollama chạy trên Google Colab (SPEC D-18): địa chỉ đường hầm HTTPS, đổi mỗi phiên Colab, không commit.
    ollama_url: str = ""
    ollama_api_key: str = ""             # token gửi kèm lời gọi; không ghi log
    ollama_allowed_hosts: str = "trycloudflare.com,ngrok-free.app"
    ollama_model: str = ""
    ollama_connect_timeout: float = 5.0
    ollama_read_timeout: float = 120.0
    # Sandbox /sandbox/echo (T-12, FR-API-01): đối tượng bị thử của Lab API Security, tách khỏi /api/v1.
    sandbox_token: str = ""              # token Lab nội bộ; để trống = tự sinh ngẫu nhiên mỗi lần khởi động (không ghi log)
    sandbox_base_url: str = "http://127.0.0.1:8000"  # đích CỐ ĐỊNH Lab gọi tới; chỉ loopback (chống SSRF)
    sandbox_window_seconds: int = Field(default=10, ge=1, le=3600)  # cửa sổ trượt khi bật rate limit
    sandbox_max_requests: int = Field(default=20, ge=1, le=100000)  # số request/cửa sổ khi bật rate limit
    max_api_lab_requests: int = Field(default=100, ge=1)  # trần số request mỗi lần chạy Lab API (FR-API-04); service phải kiểm
    # Trần cứng cho Lab (SPEC 10.5): giá trị khởi đầu, cần đo trên máy thật.
    max_upload_mb: int = Field(default=50, ge=1)              # dung lượng tối đa một tệp tải lên (FR-DF-01)
    max_video_seconds: float = Field(default=60.0, gt=0)      # độ dài tối đa video tải lên
    ffprobe_timeout: float = Field(default=10.0, gt=0)        # giây; quá hạn coi như tệp không đọc được
    ffmpeg_timeout: float = Field(default=30.0, gt=0)         # giây; quá hạn tách âm thanh FFmpeg (TV2, D-03)
    max_frames: int = Field(default=24, ge=1)                 # số khung hình tối đa mỗi video (Deepfake)
    # Cấu hình tiền xử lý video (TV2, SPEC 9.3, FR-DF-03). Mọi tham số tập trung tại đây, tránh hard-code.
    preprocess_sampling_strategy: Literal["uniform", "fps", "interval"] = "uniform"
    preprocess_sample_fps: float = Field(default=1.0, gt=0, le=60.0)       # dùng khi strategy=fps
    preprocess_frame_interval: int = Field(default=1, ge=1)                # dùng khi strategy=interval
    preprocess_max_image_dim: int = Field(default=1280, ge=64, le=4096)    # cạnh dài tối đa của ảnh khung hình
    preprocess_jpeg_quality: int = Field(default=90, ge=50, le=100)        # chất lượng JPEG khi lưu frame/face
    preprocess_face_margin: float = Field(default=0.2, ge=0.0, le=1.0)     # lề mở rộng quanh bbox mặt (khớp TV3)
    preprocess_min_face_size: int = Field(default=40, ge=16, le=1024)      # kích thước tối thiểu (px) của mặt hợp lệ
    preprocess_min_face_laplacian_var: float = Field(default=0.0, ge=0.0)  # ngưỡng sắc nét Laplacian (0 = tắt lọc mờ)
    preprocess_max_faces_per_frame: int = Field(default=10, ge=1, le=50)   # số mặt tối đa xử lý trên mỗi khung hình
    # Cấu hình detector Deepfake (TV3, FR-DF-04/05). Để trống deepfake_model_path = chưa tích hợp (not_integrated).
    deepfake_model_path: str = ""                           # đường dẫn tệp .onnx cục bộ (không commit lên Git)
    deepfake_model_name: str = ""                           # tên & phiên bản mô hình hiển thị trong kết quả
    deepfake_model_sha256: str = ""                         # SHA-256 kỳ vọng của tệp trọng số (kiểm toàn vẹn Cổng 2)
    deepfake_threshold: float = Field(default=0.5, ge=0.0, le=1.0)  # ngưỡng phân loại suspected / not_detected
    deepfake_min_faces: int = Field(default=3, ge=1)        # số khung hình có mặt tối thiểu; thiếu → insufficient_data
    deepfake_input_size: int = Field(default=224, ge=32, le=1024)   # kích thước ảnh đầu vào của mô hình ONNX
    deepfake_output_mode: DeepfakeOutputMode = "logit"      # logit (mặc định, áp sigmoid/softmax) | probability (đã chuẩn hóa [0,1])
    ai_image_model_path: str = ""
    ai_image_model_sha256: str = ""
    ai_image_model_profile: GeneratedModelProfile = "vit"
    ai_decision_profile_path: str = ""
    max_pi_calls: int = Field(default=60, ge=1)               # số lần gọi mô hình tối đa mỗi experiment (FR-PI-09)
    max_events_per_experiment: int = Field(default=200, ge=1)  # chống một Lab lỗi vòng lặp làm phình CSDL
    max_result_bytes: int = Field(default=262144, ge=1024)    # kích thước tối đa result (G7), 256 KiB
    # Thời gian tối đa một job (giây), FR-EXP-05. Giá trị khởi đầu, cần đo trên máy thật.
    # Mỗi Lab có biến riêng JOB_TIMEOUT_<LAB> (viết hoa); thiếu thì dùng JOB_TIMEOUT_DEFAULT.
    job_timeout_default: float = Field(default=120.0, gt=0)
    job_timeout_deepfake: float | None = Field(default=None, gt=0)
    job_timeout_prompt_injection: float | None = Field(default=None, gt=0)
    job_timeout_api_lab: float | None = Field(default=None, gt=0)
    job_timeout_poisoning: float | None = Field(default=None, gt=0)

    @field_validator("jwt_secret")
    @classmethod
    def _reject_placeholder_secret(cls, v: str) -> str:
        if v.lower().startswith(("change", "your", "secret", "replace", "<")):
            raise ValueError("JWT_SECRET đang là giá trị mẫu; hãy đặt chuỗi ngẫu nhiên dài (vd: python -c \"import secrets;print(secrets.token_urlsafe(48))\")")
        return v

    @field_validator("sandbox_base_url")
    @classmethod
    def _sandbox_must_be_loopback(cls, v: str) -> str:
        parts = urlsplit(v.strip())
        if parts.scheme not in ("http", "https") or parts.hostname not in ("127.0.0.1", "localhost", "::1") or parts.username or parts.password or parts.path not in ("", "/"):
            raise ValueError("SANDBOX_BASE_URL chỉ được trỏ tới loopback (127.0.0.1/localhost), ví dụ http://127.0.0.1:8000")
        return v.strip().rstrip("/")

    def job_timeout_for(self, lab_code: str) -> float:
        """Timeout (giây) của một job thuộc Lab `lab_code`; Lab chưa có biến riêng dùng giá trị mặc định."""
        return getattr(self, f"job_timeout_{lab_code}", None) or self.job_timeout_default

    @property
    def db_file(self) -> Path:
        return (BASE_DIR / self.db_path).resolve()

    @property
    def storage_path(self) -> Path:
        return (BASE_DIR / self.storage_dir).resolve()

    @property
    def deepfake_model_file(self) -> Path | None:
        raw = self.deepfake_model_path.strip()
        if not raw:
            return None
        p = Path(raw)
        return p.resolve() if p.is_absolute() else (BASE_DIR / p).resolve()

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    """Đọc cấu hình lười (lần gọi đầu), để test dựng Settings riêng mà không cần .env."""
    return Settings()
