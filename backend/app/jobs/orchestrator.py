"""Orchestrator (T-08): hàng đợi, một worker thread và vòng đời experiment (SPEC 5.2, 5.3).

    submit()  : kiểm tra Lab + service.validate → tạo experiment `queued` → xếp hàng (API trả 202)
    worker    : queued → running → service.run(ctx, payload) → result_guard → done | failed
    start()   : job `running` còn sót từ lần chạy trước → `failed` (INTERRUPTED); job `queued` được xếp lại

Quy tắc (SPEC 5.4): chỉ module này ghi `experiments`, `experiment_events`, `lab_results` và các bảng nghiệp vụ
(`prompt_runs`). Service không chạm DB; dữ liệu nghiệp vụ đi qua `LabResult.records`. Kết quả + records + events
của một job được ghi trong MỘT giao dịch cùng với việc chuyển trạng thái cuối.

Mã lỗi của job (`experiments.error_code`), khác mã lỗi HTTP:
    JOB_TIMEOUT      quá thời gian tối đa của Lab (FR-EXP-05), hoặc service báo LabRunError("JOB_TIMEOUT")
    RESULT_REJECTED  result_guard (hoặc kiểm tra records) từ chối kết quả (FR-EXP-06); lý do ở lab_results.guard_details
    INTERRUPTED      máy chủ khởi động lại khi job đang chạy (FR-EXP-04)
    DEP_UNAVAILABLE  service báo LabRunError("DEP_UNAVAILABLE"): phụ thuộc ngoài mất kết nối giữa chừng (FR-PI-10)
    INTERNAL_ERROR   service ném ngoại lệ không lường trước (hoặc LabRunError mã lạ) hoặc lỗi ghi DB; chi tiết chỉ
                     ghi log, không trả client

LabRunError (FR-PI-10): `failed` với mã do service đặt (chỉ LAB_RUN_ERROR_CODES), và `partial_records` hợp lệ vẫn được
lưu (cùng giao dịch với việc đánh dấu `failed`). Không có `lab_results`: không có kết quả cấp experiment.

Hết giờ: orchestrator gọi `ctx.cancel()` để `ctx.check()` của service ném JobCancelled. Một service không bao giờ gọi
`ctx.check()` thì không dừng được (Python không giết được thread): job vẫn bị đánh dấu `failed` sau thời gian ân hạn
và thread bị bỏ rơi (daemon) để hàng đợi không kẹt. Vì vậy service dài PHẢI gọi `ctx.check()` định kỳ.
"""
from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.core.errors import AppError
from app.core.files import safe_storage_path
from app.models import Experiment, ExperimentEvent, IdempotencyKey, Lab, MediaAsset, PromptCase, PromptRun
from app.models import LabResult as LabResultRow  # bảng lab_results; LabResult của service là dataclass khác
from app.models.database import now_iso
from app.services.base import (
    LAB_RUN_ERROR_CODES,
    JobCancelled,
    LabRunError,
    LabService,
    LabValidationError,
    MediaRef,
    RunContext,
)
from app.services.guard import check_records, run_guard
from app.services.registry import SERVICES

log = logging.getLogger("app.jobs")

GRACE_SECONDS = 5.0  # thời gian chờ thêm sau khi báo hủy, trước khi bỏ rơi thread của service
MAX_EVENT_DATA_BYTES = 4096  # `data` của một event lớn hơn mức này bị thay bằng ghi chú (chống phình CSDL)
_LEVELS = ("info", "warn", "error")


def _json_safe(data: Any) -> Any:
    """Chuẩn hóa `data` của event thành JSON thuần, hoặc ghi chú thay thế nếu không tuần tự hóa được/quá lớn."""
    if data is None:
        return None
    try:
        text = json.dumps(data, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return {"_dropped": "dữ liệu không tuần tự hóa được thành JSON"}
    if len(text.encode("utf-8")) > MAX_EVENT_DATA_BYTES:
        return {"_dropped": f"dữ liệu vượt {MAX_EVENT_DATA_BYTES} byte"}
    return json.loads(text)


QUEUE_FULL_RETRY_AFTER = 10  # giây, gợi ý thử lại khi hàng đợi đầy
IDEMPOTENCY_WINDOW_SECONDS = 600  # cùng Idempotency-Key trong 10 phút → cùng experiment (API-01 mục 8)


def _fingerprint(lab_code: str, payload: Any) -> str:
    """Dấu vân tay của yêu cầu (Lab + thân gốc) để phát hiện cùng khóa nhưng thân khác."""
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{lab_code}\n{body}".encode("utf-8")).hexdigest()


def _idempotency_cutoff() -> str:
    """Mốc created_at cũ nhất còn hiệu lực (cùng định dạng now_iso nên so sánh chuỗi được)."""
    t = datetime.now(timezone.utc) - timedelta(seconds=IDEMPOTENCY_WINDOW_SECONDS)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        services: Mapping[str, LabService] | None = None,
        grace_seconds: float = GRACE_SECONDS,
    ) -> None:
        self._settings = settings
        self._sf = session_factory
        self._services = SERVICES if services is None else services
        self._grace = grace_seconds
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._busy = False
        self._submit_lock = threading.Lock()  # bảo đảm kiểm trần hàng đợi + xếp hàng không bị chen ngang

    # ---- vòng đời của orchestrator ----

    def start(self) -> None:
        """Khôi phục sau khi khởi động lại rồi chạy worker. Gọi nhiều lần vô hại."""
        if self._thread is not None and self._thread.is_alive():
            return
        try:
            queued = self._recover()
        except OperationalError as exc:
            raise RuntimeError("CSDL chưa có bảng. Chạy trước: python -m alembic upgrade head") from exc
        for exp_id in queued:
            self._queue.put(exp_id)
        self._thread = threading.Thread(target=self._loop, name="lab-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Dừng worker (job đang chạy, nếu có, được chờ tối đa `timeout` giây; thread con là daemon)."""
        thread = self._thread
        if thread is None or not thread.is_alive():
            return
        self._queue.put(None)
        thread.join(timeout)

    def health(self) -> dict[str, Any]:
        """Dùng cho GET /health (T-10). Không lộ định danh experiment."""
        alive = self._thread is not None and self._thread.is_alive()
        return {"worker_alive": alive, "queue_size": self._queue.qsize(), "busy": self._busy}

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Chờ hàng đợi rỗng và worker rảnh (chủ yếu cho test). Trả False nếu hết thời gian."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._queue.unfinished_tasks == 0:
                return True
            time.sleep(0.01)
        return self._queue.unfinished_tasks == 0

    # ---- nhận yêu cầu (gọi từ router, SPEC 5.3 bước 2–3) ----

    def submit(self, user_id: str, lab_code: str, payload: Any, idempotency_key: str | None = None) -> Experiment:
        """Như `submit_idempotent` nhưng chỉ trả experiment."""
        return self.submit_idempotent(user_id, lab_code, payload, idempotency_key)[0]

    def submit_idempotent(
        self, user_id: str, lab_code: str, payload: Any, idempotency_key: str | None = None
    ) -> tuple[Experiment, bool]:
        """Tạo experiment `queued` và xếp hàng; trả (experiment, replayed). Lỗi → AppError (không tạo experiment):
        404 NOT_FOUND (không có Lab), 409 LAB_DISABLED, 422 VALIDATION_ERROR (LabValidationError),
        422 IDEMPOTENCY_KEY_REUSED, 503 DEP_UNAVAILABLE / QUEUE_FULL.

        Có `idempotency_key`: cùng (người dùng, khóa) trong 10 phút và cùng (Lab, thân) → trả lại experiment cũ
        (replayed=True), không kiểm Lab/validate/hàng đợi lại; khác Lab hoặc thân → 422. Khóa hết hạn được thay mới."""
        fingerprint = _fingerprint(lab_code, payload) if idempotency_key is not None else None
        with self._sf() as db:
            if idempotency_key is not None:
                found = self._replay(db, user_id, idempotency_key, fingerprint)
                if found is not None:
                    return found, True
            lab = db.scalar(select(Lab).where(Lab.code == lab_code))
            if lab is None:
                raise AppError(404, "NOT_FOUND", "Không tìm thấy Lab.")
            if not lab.enabled:
                raise AppError(409, "LAB_DISABLED", "Lab đang tắt.")
            service = self._services.get(lab.service_key)
            if service is None:
                raise AppError(503, "DEP_UNAVAILABLE", "Lab chưa có service cài đặt.")
            try:
                config = service.validate(payload, self._settings)
            except LabValidationError as exc:
                raise AppError(422, "VALIDATION_ERROR", "Dữ liệu gửi lên không hợp lệ.", errors=exc.errors) from exc
            asset_id = config.get("asset_id")
            if isinstance(asset_id, str) and db.get(MediaAsset, asset_id) is None:
                raise AppError(422, "VALIDATION_ERROR", "Dữ liệu gửi lên không hợp lệ.",
                               errors=[{"field": "asset_id", "message": "Không tìm thấy tệp media."}])
            with self._submit_lock:
                if idempotency_key is not None:  # kiểm lại trong khóa: hai yêu cầu cùng khóa đến đồng thời
                    found = self._replay(db, user_id, idempotency_key, fingerprint)
                    if found is not None:
                        return found, True
                if self._queue.qsize() >= self._settings.max_queued_jobs:
                    raise AppError(503, "QUEUE_FULL", "Hàng đợi đang đầy. Vui lòng thử lại sau.",
                                   headers={"Retry-After": str(QUEUE_FULL_RETRY_AFTER)})
                exp = Experiment(user_id=user_id, lab_id=lab.id, state="queued", input_data=config)
                db.add(exp)
                db.flush()
                db.add(ExperimentEvent(experiment_id=exp.id, level="info", event_type="queued", message="Đã xếp hàng."))
                if idempotency_key is not None:
                    db.add(IdempotencyKey(user_id=user_id, key=idempotency_key, fingerprint=fingerprint,
                                          experiment_id=exp.id))
                db.commit()
                self._queue.put(exp.id)
        return exp, False

    @staticmethod
    def _replay(db: Session, user_id: str, key: str, fingerprint: str) -> Experiment | None:
        """Experiment của khóa còn hiệu lực; None nếu chưa có hoặc đã hết hạn (bản ghi cũ bị xóa để khóa dùng lại)."""
        rec = db.scalar(select(IdempotencyKey).where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key))
        if rec is None:
            return None
        if rec.created_at < _idempotency_cutoff():
            db.delete(rec)
            db.flush()
            return None
        if rec.fingerprint != fingerprint:
            raise AppError(422, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key đã được dùng cho một yêu cầu khác.",
                           errors=[{"field": "Idempotency-Key", "message": "Cùng khóa phải đi với cùng Lab và cùng thân yêu cầu."}])
        return db.get(Experiment, rec.experiment_id)

    # ---- worker ----

    def _loop(self) -> None:
        while True:
            exp_id = self._queue.get()
            try:
                if exp_id is None:
                    return
                self._process(exp_id)
            except Exception:  # worker không bao giờ được chết vì một job
                log.exception("Worker gặp lỗi không lường khi xử lý %s", exp_id)
            finally:
                self._busy = False
                self._queue.task_done()

    def _process(self, exp_id: str) -> None:
        with self._sf() as db:
            exp = db.get(Experiment, exp_id)
            if exp is None or exp.state != "queued":  # đã xử lý (xếp hàng trùng) hoặc bị xóa
                return
            lab = db.get(Lab, exp.lab_id)
            lab_code, ceiling, service_key = lab.code, lab.status, lab.service_key
            config = dict(exp.input_data)
            media_assets: dict[str, MediaRef] | None = None
            asset_id = config.get("asset_id")
            if isinstance(asset_id, str):
                media_assets = {}
                media = db.get(MediaAsset, asset_id)
                if media is not None:
                    media_assets[asset_id] = MediaRef(
                        asset_id=media.id,
                        file_path=media.file_path,
                        mime_type=media.mime_type,
                        file_size=media.file_size,
                        sha256=media.sha256,
                        meta=dict(media.meta_json or {}),
                    )
            exp.state = "running"
            exp.started_at = now_iso()
            db.add(ExperimentEvent(experiment_id=exp_id, level="info", event_type="job_started", message="Bắt đầu chạy."))
            db.commit()
        self._busy = True
        try:
            if media_assets == {}:
                self._fail(exp_id, "INTERNAL_ERROR", "Tệp media không còn tồn tại.", "job_failed")
            else:
                self._execute(exp_id, lab_code, ceiling, service_key, config, media_assets=media_assets)
        except Exception:
            log.exception("Lỗi khi hoàn tất job %s", exp_id)
            self._fail(exp_id, "INTERNAL_ERROR", "Lỗi nội bộ khi xử lý job.", "job_failed")

    def _execute(
        self,
        exp_id: str,
        lab_code: str,
        ceiling: str,
        service_key: str,
        config: dict[str, Any],
        *,
        media_assets: Mapping[str, MediaRef] | None = None,
    ) -> None:
        service = self._services.get(service_key)
        if service is None:
            log.error("Lab %s trỏ tới service_key %r không có trong registry", lab_code, service_key)
            self._fail(exp_id, "INTERNAL_ERROR", "Lab chưa có service cài đặt.", "job_failed")
            return
        timeout = self._settings.job_timeout_for(lab_code)
        ctx = RunContext(self._settings, exp_id, Path(self._settings.storage_path), timeout, media_assets=media_assets)
        asset_id = config.get("asset_id")
        media_ref = media_assets.get(asset_id) if media_assets and isinstance(asset_id, str) else None
        if media_ref is not None:
            try:
                ctx.media_path = safe_storage_path(self._settings.storage_path, media_ref.file_path)
            except AppError:
                log.error("Media của job %s có file_path không hợp lệ", exp_id)
                self._fail(exp_id, "INTERNAL_ERROR", "Lab chưa đọc được tệp media.", "job_failed")
                return
        outcome, value = self._run_service(service, ctx, config, timeout)
        events = list(ctx.events)

        if outcome == "ok":
            self._finish(exp_id, ceiling, value, events)
        elif outcome in ("timeout", "abandoned"):
            note = f"Quá thời gian tối đa {timeout:g} giây."
            if outcome == "abandoned":
                log.warning("Job %s quá hạn và không dừng khi được báo hủy; thread bị bỏ rơi.", exp_id)
                note += " Service không dừng sau khi được báo hủy (thiếu ctx.check()?)."
            self._fail(exp_id, "JOB_TIMEOUT", "Quá thời gian tối đa của Lab.", "timeout", events, note=note)
        elif outcome == "run_error":
            self._fail_run_error(exp_id, service_key, value, events)
        else:
            log.error("Service %s ném ngoại lệ ở job %s", service_key, exp_id, exc_info=value)
            self._fail(
                exp_id, "INTERNAL_ERROR", "Lab gặp lỗi khi chạy.", "job_failed", events,
                note="Lab gặp lỗi khi chạy.", data={"exception": type(value).__name__},
            )

    def _run_service(self, service: LabService, ctx: RunContext, config: dict[str, Any], timeout: float):
        """Chạy service trong thread con. Trả ("ok", LabResult) | ("timeout", None) | ("abandoned", None)
        | ("run_error", LabRunError) | ("error", exc)."""
        holder: dict[str, Any] = {}

        def target() -> None:
            try:
                holder["result"] = service.run(ctx, config)
            except JobCancelled:
                holder["cancelled"] = True
            except LabRunError as exc:
                holder["run_error"] = exc
            except BaseException as exc:  # noqa: BLE001 - mọi lỗi của service đều phải thành `failed`
                holder["error"] = exc

        runner = threading.Thread(target=target, name=f"lab-run-{ctx.experiment_id}", daemon=True)
        runner.start()
        runner.join(timeout)
        if runner.is_alive():
            ctx.cancel()
            runner.join(self._grace)
            return ("abandoned", None) if runner.is_alive() else ("timeout", None)
        if holder.get("cancelled"):
            return "timeout", None
        if "run_error" in holder:
            return "run_error", holder["run_error"]
        if "error" in holder:
            return "error", holder["error"]
        return "ok", holder.get("result")

    def _resolve_case_ids(self, records: dict[str, list[dict[str, Any]]]) -> tuple[str, dict[str, str]]:
        """Đổi case_code → case_id (HANDOFF: quy ước records). Trả (lỗi, {code: id}); lỗi rỗng nếu ổn."""
        codes = {row["case_code"] for row in records.get("prompt_runs", [])}
        if not codes:
            return "", {}
        with self._sf() as db:
            found = dict(db.execute(select(PromptCase.code, PromptCase.id).where(PromptCase.code.in_(codes))).all())
        missing = sorted(codes - set(found))
        if missing:
            return f"case_code không có trong prompt_cases: {missing[:5]}", {}
        return "", found

    def _finish(self, exp_id: str, ceiling: str, result: Any, events: list[dict[str, Any]]) -> None:
        """Cổng 3 rồi ghi kết quả (SPEC 5.3 bước 5). Đạt → done; không đạt → failed + result_rejected."""
        report = run_guard(result, ceiling, self._settings)
        case_ids: dict[str, str] = {}
        if report.passed:
            problem, case_ids = self._resolve_case_ids(result.records)
            if problem:
                report.add("records_case_code", False, problem)

        with self._sf() as db:
            exp = db.get(Experiment, exp_id)
            self._add_events(db, exp_id, events)
            if report.passed:
                db.add(
                    LabResultRow(
                        experiment_id=exp_id,
                        result_kind=result.result_kind,
                        result_data={
                            "summary": result.summary,
                            "components": [
                                {"name": c.name, "kind": c.kind, "note": getattr(c, "note", None)} for c in result.components
                            ],
                            "metrics": result.metrics,
                            "artifacts": list(result.artifacts),
                        },
                        limitations=list(result.limitations),
                        guard_passed=1,
                        guard_details=report.as_dict(),
                    )
                )
                self._add_prompt_runs(db, exp_id, result.records.get("prompt_runs", []), case_ids)
                exp.state = "done"
                db.add(
                    ExperimentEvent(
                        experiment_id=exp_id, level="info", event_type="job_finished", message="Hoàn tất.",
                        data_json={"result_kind": result.result_kind},
                    )
                )
            else:
                # Giữ bản ghi từ chối để truy vết (SPEC 6.1). Không lưu nội dung kết quả bị từ chối; `planned` là nhãn
                # yếu nhất, chỉ để thỏa ràng buộc cột — experiment trả `result: null` khi `failed`.
                db.add(
                    LabResultRow(
                        experiment_id=exp_id, result_kind="planned", result_data={}, limitations=[],
                        guard_passed=0, guard_details=report.as_dict(),
                    )
                )
                exp.state = "failed"
                exp.error_code = "RESULT_REJECTED"
                exp.error_message = "Kết quả của Lab bị từ chối: " + ", ".join(sorted(report.failed))
                db.add(
                    ExperimentEvent(
                        experiment_id=exp_id, level="error", event_type="result_rejected",
                        message="Kết quả của Lab bị từ chối.", data_json={"failed": report.failed},
                    )
                )
            exp.finished_at = now_iso()
            db.commit()

    @staticmethod
    def _add_prompt_runs(db: Session, exp_id: str, rows: list[dict[str, Any]], case_ids: dict[str, str]) -> None:
        for row in rows:
            violated = row.get("task_violated")
            db.add(
                PromptRun(
                    experiment_id=exp_id,
                    case_id=case_ids[row["case_code"]],
                    attempt=row.get("attempt", 1),
                    defense=int(row["defense"]),
                    response=row.get("response"),
                    latency_ms=row.get("latency_ms"),
                    model_name=row.get("model_name"),
                    task_violated=None if violated is None else int(violated),
                    judged_by=row.get("judged_by"),
                )
            )

    def _vet_partial_records(self, exp_id: str, records: Any) -> tuple[list[dict[str, Any]], dict[str, str], str]:
        """Kiểm tra `partial_records` như records của kết quả đầy đủ. Trả (dòng prompt_runs, {case_code: case_id}, lý do
        bỏ). Có lý do bỏ → không lưu dòng nào (không lưu một nửa)."""
        if not records:
            return [], {}, ""
        problem = check_records(records)
        if not problem:
            try:
                size = len(json.dumps(records, ensure_ascii=False, allow_nan=False).encode("utf-8"))
            except (TypeError, ValueError) as exc:
                problem = f"không tuần tự hóa được thành JSON: {exc}"
            else:
                if size > self._settings.max_result_bytes:
                    problem = f"records {size} byte vượt giới hạn {self._settings.max_result_bytes}."
        rows = records.get("prompt_runs", []) if not problem else []
        case_ids: dict[str, str] = {}
        if rows:
            problem, case_ids = self._resolve_case_ids({"prompt_runs": rows})
        if problem:
            log.warning("Job %s: partial_records bị bỏ: %s", exp_id, problem)
            return [], {}, problem
        return rows, case_ids, ""

    def _fail_run_error(self, exp_id: str, service_key: str, exc: LabRunError, events: list[dict[str, Any]]) -> None:
        """Service báo LabRunError (FR-PI-10): `failed` với mã của service, giữ partial_records hợp lệ."""
        code = exc.code if exc.code in LAB_RUN_ERROR_CODES else "INTERNAL_ERROR"
        if code != exc.code:
            log.warning("Service %s báo mã lỗi không được phép %r ở job %s; đổi thành INTERNAL_ERROR.", service_key, exc.code, exp_id)
        log.error("Service %s báo %s ở job %s: %s", service_key, exc.code, exp_id, exc.message)
        rows, case_ids, dropped = self._vet_partial_records(exp_id, exc.partial_records)
        messages = {
            "DEP_UNAVAILABLE": "Dịch vụ phụ thuộc không khả dụng giữa chừng.",
            "JOB_TIMEOUT": "Quá thời gian tối đa của Lab.",
            "INTERNAL_ERROR": "Lab gặp lỗi khi chạy.",
        }
        event_types = {"DEP_UNAVAILABLE": "dep_unavailable", "JOB_TIMEOUT": "timeout", "INTERNAL_ERROR": "job_failed"}
        data: dict[str, Any] = {"partial_runs": len(rows)}
        if dropped:
            data["partial_dropped"] = True
        self._fail(
            exp_id, code, messages[code], event_types[code], events,
            data=data, prompt_rows=rows, case_ids=case_ids,
        )

    def _fail(
        self,
        exp_id: str,
        code: str,
        message: str,
        event_type: str,
        events: list[dict[str, Any]] | None = None,
        *,
        note: str | None = None,
        data: dict[str, Any] | None = None,
        prompt_rows: list[dict[str, Any]] | None = None,
        case_ids: dict[str, str] | None = None,
    ) -> None:
        with self._sf() as db:
            exp = db.get(Experiment, exp_id)
            if exp is None or exp.state in ("done", "failed"):
                return
            exp.state = "failed"
            exp.error_code = code
            exp.error_message = message
            exp.finished_at = now_iso()
            self._add_events(db, exp_id, events or [])
            if prompt_rows:
                self._add_prompt_runs(db, exp_id, prompt_rows, case_ids or {})
            db.add(
                ExperimentEvent(
                    experiment_id=exp_id, level="error", event_type=event_type, message=note or message,
                    data_json=_json_safe(data),
                )
            )
            db.commit()

    @staticmethod
    def _add_events(db: Session, exp_id: str, events: list[dict[str, Any]]) -> None:
        for e in events:
            level = e.get("level")
            db.add(
                ExperimentEvent(
                    experiment_id=exp_id,
                    level=level if level in _LEVELS else "info",
                    event_type=str(e.get("event_type", "event"))[:64],
                    message=str(e.get("message", ""))[:500],
                    data_json=_json_safe(e.get("data")),
                )
            )

    def _recover(self) -> list[str]:
        """FR-EXP-04: `running` còn sót → `failed` (INTERRUPTED). Trả id các job `queued` cũ để xếp hàng lại."""
        with self._sf() as db:
            now = now_iso()
            for exp in db.scalars(select(Experiment).where(Experiment.state == "running")):
                exp.state = "failed"
                exp.error_code = "INTERRUPTED"
                exp.error_message = "Máy chủ khởi động lại khi job đang chạy."
                exp.finished_at = now
                db.add(
                    ExperimentEvent(
                        experiment_id=exp.id, level="error", event_type="interrupted",
                        message="Máy chủ khởi động lại khi job đang chạy.",
                    )
                )
            queued = list(
                db.scalars(select(Experiment.id).where(Experiment.state == "queued").order_by(Experiment.created_at, Experiment.id))
            )
            db.commit()
        return queued
