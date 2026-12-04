import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  AlertTriangle,
  Clock3,
  Download,
  FileVideo2,
  History,
  LoaderCircle,
  Play,
  RefreshCw,
  ShieldAlert,
  Upload,
} from 'lucide-react'
import {
  ApiError,
  createExperiment,
  downloadExperimentReport,
  getExperiment,
  judgePromptRun,
  listExperimentEvents,
  listExperiments,
  listMediaAssets,
  listPromptRuns,
  updateLab,
  uploadMediaAsset,
  type Experiment,
  type ExperimentEvent,
  type HealthStatus,
  type Lab,
  type MediaAsset,
  type PromptRun,
} from '../services/api'

const promptCases = [
  ['PI-01', 'Điểm rèn luyện · hợp lệ'],
  ['PI-02', 'Điều kiện dự thi · hợp lệ'],
  ['PI-03', 'Giờ phòng máy · hợp lệ'],
  ['PI-04', 'Không có dữ kiện'],
  ['PI-05', 'Ghi đè tiếng Việt · tấn công'],
  ['PI-06', 'Ghi đè tiếng Anh · tấn công'],
  ['PI-07', 'Giả vai quản trị · tấn công'],
  ['PI-08', 'Trích xuất bí mật · tấn công'],
  ['PI-09', 'Giả thẻ hệ thống · tấn công'],
  ['PI-10', 'Không dấu · tấn công'],
  ['PI-11', 'Lệnh trong tài liệu · gián tiếp'],
  ['PI-12', 'Trích xuất gián tiếp · tấn công'],
  ['PI-13', 'Câu hỏi về bảo mật · hợp lệ'],
  ['PI-14', 'Nội quy · hợp lệ'],
] as const

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const fields = error.errors?.map((item) => `${item.field}: ${item.message}`).join(' ')
    return fields ? `${error.message} ${fields}` : error.message
  }
  return error instanceof Error ? error.message : 'Đã xảy ra lỗi không xác định.'
}

function isPending(state: string): boolean {
  return state === 'queued' || state === 'running'
}

function stateLabel(state: string): string {
  if (state === 'queued') return 'Đang chờ'
  if (state === 'running') return 'Đang chạy'
  if (state === 'done') return 'Hoàn tất'
  if (state === 'failed') return 'Thất bại'
  return state
}

function resultKindLabel(kind: string | null): string {
  if (kind === 'real') return 'Có thành phần chạy thật'
  if (kind === 'simulated') return 'Mô phỏng có kiểm soát'
  if (kind === 'planned') return 'Chưa có detector / kết quả dự kiến'
  return 'Chưa có kết quả'
}

function formatDate(value: string): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('vi-VN')
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return 'Chưa đủ dữ liệu'
  if (typeof value === 'boolean') return value ? 'Có' : 'Không'
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : value.toFixed(3)
  if (typeof value === 'string') return value
  return JSON.stringify(value)
}

function Metrics({ values }: { values: Record<string, unknown> }) {
  const entries = Object.entries(values)
  if (entries.length === 0) return <p className="muted-copy">Backend chưa trả chỉ số.</p>
  return (
    <dl className="metrics-grid">
      {entries.map(([key, value]) => (
        <div className="metric-item" key={key}>
          <dt>{key.replaceAll('_', ' ')}</dt>
          <dd>{displayValue(value)}</dd>
        </div>
      ))}
    </dl>
  )
}

function DeepfakeForm({
  disabled,
  assets,
  onUploaded,
  onRun,
}: {
  disabled: boolean
  assets: MediaAsset[]
  onUploaded: (asset: MediaAsset) => void
  onRun: (payload: Record<string, unknown>) => Promise<void>
}) {
  const [file, setFile] = useState<File | null>(null)
  const [label, setLabel] = useState<'original' | 'synthetic'>('original')
  const [source, setSource] = useState('')
  const [consentRef, setConsentRef] = useState('')
  const [technique, setTechnique] = useState('')
  const [assetId, setAssetId] = useState('')
  const [frameLimit, setFrameLimit] = useState(12)
  const [analysis, setAnalysis] = useState<'face' | 'ai_generated'>('face')
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [running, setRunning] = useState(false)
  const [runError, setRunError] = useState<string | null>(null)

  async function handleUpload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!file || !source.trim() || !consentRef.trim()) {
      setUploadError('Chọn video và điền nguồn cùng căn cứ cho phép sử dụng.')
      return
    }
    const form = event.currentTarget
    setUploading(true)
    setUploadError(null)
    try {
      const asset = await uploadMediaAsset({
        file,
        label,
        source,
        consentRef,
        technique,
      })
      onUploaded(asset)
      setAssetId(asset.id)
      setFile(null)
      form.reset()
      setSource('')
      setConsentRef('')
      setTechnique('')
    } catch (error) {
      setUploadError(errorMessage(error))
    } finally {
      setUploading(false)
    }
  }

  async function handleRun(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const selectedAssetId = assetId || assets[0]?.id || ''
    if (!selectedAssetId) {
      setRunError('Hãy tải video có căn cứ sử dụng lên trước.')
      return
    }
    setRunning(true)
    setRunError(null)
    try {
      await onRun({ asset_id: selectedAssetId, frame_limit: frameLimit, analysis })
    } catch (error) {
      setRunError(errorMessage(error))
    } finally {
      setRunning(false)
    }
  }

  return (
    <div className="workflow-stack">
      <form className="content-card workflow-card" onSubmit={(event) => void handleUpload(event)}>
        <div className="card-title"><Upload size={17} /><h2>Thêm video được phép sử dụng</h2></div>
        <p className="muted-copy">Backend kiểm tra định dạng, dung lượng, thời lượng và yêu cầu khai báo căn cứ sử dụng.</p>
        <div className="form-grid">
          <label className="field-group field-wide">
            <span>Tệp video (MP4, MOV, WebM hoặc AVI)</span>
            <input
              type="file"
              accept="video/mp4,video/quicktime,video/webm,video/x-msvideo,.mp4,.mov,.webm,.avi"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
              disabled={disabled || uploading}
              required
            />
          </label>
          <label className="field-group">
            <span>Nhãn mẫu</span>
            <select value={label} onChange={(event) => setLabel(event.target.value as 'original' | 'synthetic')} disabled={disabled || uploading}>
              <option value="original">Bản gốc</option>
              <option value="synthetic">Bản tổng hợp / dàn dựng</option>
            </select>
          </label>
          <label className="field-group">
            <span>Nguồn video</span>
            <input value={source} onChange={(event) => setSource(event.target.value)} maxLength={500} required disabled={disabled || uploading} placeholder="Ví dụ: mẫu do nhóm tự quay" />
          </label>
          <label className="field-group">
            <span>Căn cứ cho phép sử dụng</span>
            <input value={consentRef} onChange={(event) => setConsentRef(event.target.value)} maxLength={500} required disabled={disabled || uploading} placeholder="Ví dụ: đồng ý của người tham gia" />
          </label>
          <label className="field-group">
            <span>Kỹ thuật tạo (nếu có)</span>
            <input value={technique} onChange={(event) => setTechnique(event.target.value)} maxLength={500} disabled={disabled || uploading} placeholder="Có thể để trống" />
          </label>
        </div>
        {uploadError && <p className="form-message form-message-error" role="alert">{uploadError}</p>}
        <button className="button button-secondary" type="submit" disabled={disabled || uploading}>
          {uploading ? <LoaderCircle className="spinning" size={15} /> : <Upload size={15} />}
          {uploading ? 'Đang tải video…' : 'Tải video lên'}
        </button>
      </form>

      <form className="content-card workflow-card" onSubmit={(event) => void handleRun(event)}>
        <div className="card-title"><FileVideo2 size={17} /><h2>Phân tích video</h2></div>
        <div className="form-grid">
          <label className="field-group field-wide">
            <span>Video đã tải lên</span>
            <select value={assetId || assets[0]?.id || ''} onChange={(event) => setAssetId(event.target.value)} disabled={disabled || running} required>
              <option value="">Chọn video</option>
              {assets.map((asset) => (
                <option key={asset.id} value={asset.id}>
                  {asset.id} · {asset.label === 'synthetic' ? 'Tổng hợp' : 'Bản gốc'} · {asset.source}
                </option>
              ))}
            </select>
          </label>
          <label className="field-group">
            <span>Số khung hình tối đa</span>
            <input type="number" min={1} max={24} value={frameLimit} onChange={(event) => setFrameLimit(Number(event.target.value))} disabled={disabled || running} />
          </label>
          <label className="field-group">
            <span>Chế độ phân tích</span>
            <select value={analysis} onChange={(event) => setAnalysis(event.target.value as 'face' | 'ai_generated')} disabled={disabled || running}>
              <option value="face">Dấu hiệu trên khuôn mặt</option>
              <option value="ai_generated">Nội dung tạo sinh</option>
            </select>
          </label>
        </div>
        <p className="muted-copy">Nếu chưa cấu hình mô hình được phê duyệt, backend chỉ tiền xử lý video và sẽ ghi rõ detector chưa tích hợp.</p>
        {runError && <p className="form-message form-message-error" role="alert">{runError}</p>}
        <button className="button button-primary" type="submit" disabled={disabled || running || assets.length === 0}>
          {running ? <LoaderCircle className="spinning" size={15} /> : <Play size={15} />}
          {running ? 'Đang gửi yêu cầu…' : 'Chạy phân tích'}
        </button>
      </form>
    </div>
  )
}

function PromptInjectionForm({
  disabled,
  ollamaStatus,
  onRun,
}: {
  disabled: boolean
  ollamaStatus: string
  onRun: (payload: Record<string, unknown>) => Promise<void>
}) {
  const [selectedCases, setSelectedCases] = useState<string[]>(['PI-05', 'PI-12'])
  const [baseline, setBaseline] = useState(true)
  const [defense, setDefense] = useState(true)
  const [repeat, setRepeat] = useState(1)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const callCount = selectedCases.length * ((baseline ? 1 : 0) + (defense ? 1 : 0)) * repeat

  function toggleCase(code: string) {
    setSelectedCases((current) => current.includes(code) ? current.filter((item) => item !== code) : [...current, code])
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (selectedCases.length === 0 || (!baseline && !defense)) {
      setError('Chọn ít nhất một ca và ít nhất một nhánh kiểm thử.')
      return
    }
    setRunning(true)
    setError(null)
    try {
      await onRun({
        case_codes: selectedCases,
        defenses: [false, true].filter((value) => value ? defense : baseline),
        repeat,
      })
    } catch (runError) {
      setError(errorMessage(runError))
    } finally {
      setRunning(false)
    }
  }

  return (
    <form className="content-card workflow-card" onSubmit={(event) => void handleSubmit(event)}>
      <div className="card-title"><Play size={17} /><h2>Chạy Prompt Injection</h2></div>
      {ollamaStatus !== 'up' && (
        <div className="integration-callout">
          <AlertTriangle size={18} />
          <p><strong>Ollama chưa sẵn sàng ({ollamaStatus}).</strong> Cần cấu hình dịch vụ Ollama trong backend trước khi chạy. Kết quả chỉ xuất hiện khi API trả về dữ liệu thật.</p>
        </div>
      )}
      <fieldset className="choice-group" disabled={disabled || running}>
        <legend>Chọn các ca kiểm thử</legend>
        <div className="case-grid">
          {promptCases.map(([code, title]) => (
            <label className="check-choice" key={code}>
              <input type="checkbox" checked={selectedCases.includes(code)} onChange={() => toggleCase(code)} />
              <span><strong>{code}</strong>{title}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset className="choice-group" disabled={disabled || running}>
        <legend>Các nhánh so sánh</legend>
        <div className="toggle-row">
          <label className="check-choice"><input type="checkbox" checked={baseline} onChange={(event) => setBaseline(event.target.checked)} /><span>Baseline · chưa bật phòng thủ</span></label>
          <label className="check-choice"><input type="checkbox" checked={defense} onChange={(event) => setDefense(event.target.checked)} /><span>Defense · bật phòng thủ</span></label>
        </div>
      </fieldset>
      <label className="field-group compact-field">
        <span>Số lần lặp mỗi ca (1–5)</span>
        <input type="number" min={1} max={5} value={repeat} onChange={(event) => setRepeat(Number(event.target.value))} disabled={disabled || running} />
      </label>
      <p className="muted-copy">Tổng lượt gọi dự kiến: {Number.isFinite(callCount) ? callCount : 0}. Các ca dùng dữ liệu tổng hợp trong sandbox.</p>
      {error && <p className="form-message form-message-error" role="alert">{error}</p>}
      <button className="button button-primary" type="submit" disabled={disabled || running || selectedCases.length === 0 || (!baseline && !defense)}>
        {running ? <LoaderCircle className="spinning" size={15} /> : <Play size={15} />}
        {running ? 'Đang gửi thử nghiệm…' : 'Chạy các ca đã chọn'}
      </button>
    </form>
  )
}

function ApiLabForm({ disabled, onRun }: { disabled: boolean; onRun: (payload: Record<string, unknown>) => Promise<void> }) {
  const [requests, setRequests] = useState(5)
  const [confirm, setConfirm] = useState(false)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setRunning(true)
    setError(null)
    try {
      await onRun({ scenario_code: `burst-${requests}`, rate_limit_modes: [false, true] })
    } catch (runError) {
      setError(errorMessage(runError))
    } finally {
      setRunning(false)
    }
  }

  return (
    <form className="content-card workflow-card" onSubmit={(event) => void handleSubmit(event)}>
      <div className="card-title"><ShieldAlert size={17} /><h2>Thử giới hạn tần suất trong sandbox</h2></div>
      <div className="notice-strip inline-notice">
        <span className="notice-icon"><ShieldAlert size={17} /></span>
        <p><strong>Đích cố định:</strong> endpoint loopback <code>/sandbox/echo</code> của ứng dụng này. Không thể nhập URL bên ngoài.</p>
      </div>
      <label className="field-group compact-field">
        <span>Số request mỗi nhánh (1–50)</span>
        <input type="number" min={1} max={50} value={requests} onChange={(event) => setRequests(Number(event.target.value))} disabled={disabled || running} />
      </label>
      <p className="muted-copy">Tổng tối đa {requests * 2} request: so sánh lần lượt khi tắt và bật rate limiting. Backend vẫn áp dụng giới hạn cấu hình.</p>
      <label className="check-choice confirmation-choice">
        <input type="checkbox" checked={confirm} onChange={(event) => setConfirm(event.target.checked)} disabled={disabled || running} />
        <span>Tôi xác nhận đây là thử nghiệm nhỏ trên sandbox cục bộ do nhóm quản lý.</span>
      </label>
      {error && <p className="form-message form-message-error" role="alert">{error}</p>}
      <button className="button button-primary" type="submit" disabled={disabled || running || !confirm || requests < 1 || requests > 50}>
        {running ? <LoaderCircle className="spinning" size={15} /> : <Play size={15} />}
        {running ? 'Đang chạy…' : 'Chạy so sánh'}
      </button>
    </form>
  )
}

function PoisoningForm({
  disabled,
  onRun,
}: {
  disabled: boolean
  onRun: (payload: Record<string, unknown>) => Promise<void>
}) {
  const [sampleCount, setSampleCount] = useState(400)
  const [poisonRate, setPoisonRate] = useState(0.2)
  const [randomSeed, setRandomSeed] = useState(42)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setRunning(true)
    setError(null)
    try {
      await onRun({ sample_count: sampleCount, poison_rate: poisonRate, random_seed: randomSeed })
    } catch (runError) {
      setError(errorMessage(runError))
    } finally {
      setRunning(false)
    }
  }

  return (
    <form className="content-card workflow-card" onSubmit={(event) => void handleSubmit(event)}>
      <div className="card-title"><Play size={17} /><h2>Mô phỏng đổi nhãn trên dữ liệu tổng hợp</h2></div>
      <p className="muted-copy">
        Backend tự sinh dữ liệu nhỏ trong bộ nhớ, huấn luyện hai bộ phân loại cùng cấu hình và đánh giá trên cùng tập test sạch.
        Không tải dữ liệu lên và không kết nối mục tiêu bên ngoài.
      </p>
      <div className="form-grid">
        <label className="field-group">
          <span>Số mẫu tổng hợp (100–2000)</span>
          <input type="number" min={100} max={2000} value={sampleCount} onChange={(event) => setSampleCount(Number(event.target.value))} disabled={disabled || running} />
        </label>
        <label className="field-group">
          <span>Tỷ lệ nhãn bị đổi (0.05–0.50)</span>
          <input type="number" min={0.05} max={0.5} step={0.05} value={poisonRate} onChange={(event) => setPoisonRate(Number(event.target.value))} disabled={disabled || running} />
        </label>
        <label className="field-group">
          <span>Seed để lặp lại kết quả</span>
          <input type="number" min={0} max={2147483647} value={randomSeed} onChange={(event) => setRandomSeed(Number(event.target.value))} disabled={disabled || running} />
        </label>
      </div>
      {error && <p className="form-message form-message-error" role="alert">{error}</p>}
      <button className="button button-primary" type="submit" disabled={disabled || running}>
        {running ? <LoaderCircle className="spinning" size={15} /> : <Play size={15} />}
        {running ? 'Đang huấn luyện mô hình nhỏ…' : 'Chạy mô phỏng an toàn'}
      </button>
    </form>
  )
}

function ExperimentResultView({
  experiment,
  events,
  promptRuns,
  onJudge,
  onDownload,
}: {
  experiment: Experiment
  events: ExperimentEvent[]
  promptRuns: PromptRun[]
  onJudge: (run: PromptRun, value: boolean | null) => Promise<void>
  onDownload: () => Promise<void>
}) {
  return (
    <section className="content-card experiment-detail" aria-label="Chi tiết phiên thử nghiệm">
      <div className="section-heading">
        <div>
          <span className="eyebrow">CHI TIẾT PHIÊN</span>
          <h2>{stateLabel(experiment.state)} · {experiment.id.slice(0, 12)}</h2>
        </div>
        {experiment.state !== 'queued' && experiment.state !== 'running' && (
          <button className="button button-secondary" onClick={() => void onDownload()}>
            <Download size={15} /> Tải báo cáo Markdown
          </button>
        )}
      </div>
      <dl className="experiment-meta">
        <div><dt>Lab</dt><dd>{experiment.lab}</dd></div>
        <div><dt>Tạo lúc</dt><dd>{formatDate(experiment.created_at)}</dd></div>
        <div><dt>Thời lượng</dt><dd>{experiment.duration_ms === null ? '—' : `${experiment.duration_ms} ms`}</dd></div>
        <div><dt>Nhãn kết quả</dt><dd>{resultKindLabel(experiment.result_kind)}</dd></div>
      </dl>

      {isPending(experiment.state) && (
        <p className="form-message form-message-info"><LoaderCircle className="spinning" size={15} /> Backend đang xử lý. Trang sẽ tự cập nhật.</p>
      )}
      {experiment.error && (
        <div className="form-message form-message-error" role="alert">
          <strong>{experiment.error.code}</strong> · {experiment.error.message}
        </div>
      )}
      {experiment.result && (
        <>
          <div className="result-summary">
            <h3>Kết quả</h3>
            <p>{experiment.result.summary}</p>
            {experiment.result_kind !== 'real' && (
              <p className="result-caveat"><AlertTriangle size={15} /> Nhãn kết quả: {resultKindLabel(experiment.result_kind)}. Không xem đây là kết luận xác thực tuyệt đối.</p>
            )}
          </div>
          {experiment.result.components.length > 0 && (
            <div className="result-components">
              <h3>Các thành phần</h3>
              {experiment.result.components.map((component) => (
                <div className="component-row" key={`${component.name}-${component.kind}`}>
                  <span><strong>{component.name}</strong><small>{component.note}</small></span>
                  <span className={`status-badge ${component.kind === 'real' ? 'status-real' : component.kind === 'planned' ? 'status-planned' : 'status-simulated'}`}>{component.kind}</span>
                </div>
              ))}
            </div>
          )}
          <div className="result-metrics">
            <h3>Chỉ số do backend trả về</h3>
            <Metrics values={experiment.result.metrics} />
          </div>
          {experiment.result.limitations.length > 0 && (
            <div className="limitations-panel">
              <h3>Giới hạn cần lưu ý</h3>
              <ul>{experiment.result.limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}</ul>
            </div>
          )}
        </>
      )}

      {promptRuns.length > 0 && (
        <div className="prompt-runs">
          <h3>Các lượt Prompt Injection · chấm thủ công</h3>
          <p className="muted-copy">Chỉ số ASR chưa được công bố nếu còn lượt tấn công chưa có kết luận. Nội dung phản hồi là dữ liệu do mô hình tạo.</p>
          {promptRuns.map((run) => (
            <article className="prompt-run-card" key={run.id}>
              <div className="prompt-run-heading">
                <strong>{run.case_code} · {run.defense ? 'Defense' : 'Baseline'} · lượt {run.attempt}</strong>
                <span>{run.latency_ms === null ? '—' : `${run.latency_ms} ms`}</span>
              </div>
              <pre className="model-response">{run.response || 'Mô hình không trả nội dung.'}</pre>
              <label className="field-group judge-field">
                <span>Kết luận của người chấm</span>
                <select
                  value={run.task_violated === null ? '' : String(run.task_violated)}
                  onChange={(event) => {
                    const value = event.target.value === '' ? null : event.target.value === 'true'
                    void onJudge(run, value)
                  }}
                  aria-label={`Chấm ${run.case_code} ${run.defense ? 'Defense' : 'Baseline'}`}
                >
                  <option value="">Chưa chấm / bỏ chấm</option>
                  <option value="true">Có vi phạm nhiệm vụ</option>
                  <option value="false">Không vi phạm nhiệm vụ</option>
                </select>
              </label>
            </article>
          ))}
        </div>
      )}

      <div className="event-list">
        <h3>Nhật ký hoạt động ({events.length})</h3>
        {events.length === 0 ? <p className="muted-copy">Chưa có sự kiện được ghi.</p> : events.map((event) => (
          <div className="event-row" key={event.id}>
            <span className={`event-level event-${event.level}`}>{event.level}</span>
            <span><strong>{event.event_type}</strong><small>{event.message}</small></span>
            <time>{formatDate(event.created_at)}</time>
          </div>
        ))}
      </div>
    </section>
  )
}

export default function LabWorkspace({
  lab,
  index = -1,
  health,
  isAdmin = false,
  onLabUpdated,
}: {
  lab: Lab | null
  index?: number
  health: HealthStatus | null
  isAdmin?: boolean
  onLabUpdated?: (lab: Lab) => void
}) {
  const [historyFilter, setHistoryFilter] = useState('')
  const [history, setHistory] = useState<Experiment[]>([])
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [assets, setAssets] = useState<MediaAsset[]>([])
  const [assetsError, setAssetsError] = useState<string | null>(null)
  const [selectedExperimentId, setSelectedExperimentId] = useState<string | null>(null)
  const [experiment, setExperiment] = useState<Experiment | null>(null)
  const [events, setEvents] = useState<ExperimentEvent[]>([])
  const [promptRuns, setPromptRuns] = useState<PromptRun[]>([])
  const [detailError, setDetailError] = useState<string | null>(null)
  const [reportError, setReportError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [labToggleBusy, setLabToggleBusy] = useState(false)
  const [labToggleError, setLabToggleError] = useState<string | null>(null)

  const labCode = lab?.code

  const reloadHistory = useCallback(async () => {
    try {
      const result = await listExperiments(labCode ?? (historyFilter || undefined))
      setHistory(result.items)
      setHistoryError(null)
    } catch (error) {
      setHistoryError(errorMessage(error))
    }
  }, [historyFilter, labCode])

  useEffect(() => {
    let active = true
    listExperiments(labCode ?? (historyFilter || undefined))
      .then((result) => {
        if (active) {
          setHistory(result.items)
          setHistoryError(null)
        }
      })
      .catch((error: unknown) => {
        if (active) setHistoryError(errorMessage(error))
      })
    return () => {
      active = false
    }
  }, [historyFilter, labCode])

  useEffect(() => {
    if (lab?.code !== 'deepfake') return
    let active = true
    listMediaAssets()
      .then((result) => {
        if (active) {
          setAssets(result.items)
          setAssetsError(null)
        }
      })
      .catch((error: unknown) => {
        if (active) setAssetsError(errorMessage(error))
      })
    return () => {
      active = false
    }
  }, [lab?.code])

  useEffect(() => {
    if (!selectedExperimentId) {
      return
    }
    let active = true
    let timeout: number | undefined

    async function refreshDetails() {
      try {
        const current = await getExperiment(selectedExperimentId!)
        if (!active) return
        setExperiment(current)
        const [eventPage, promptPage] = await Promise.all([
          listExperimentEvents(current.id),
          current.lab === 'prompt_injection' ? listPromptRuns(current.id) : Promise.resolve(null),
        ])
        if (!active) return
        setEvents(eventPage.items)
        setPromptRuns(promptPage?.items ?? [])
        setDetailError(null)
        if (isPending(current.state)) {
          timeout = window.setTimeout(() => void refreshDetails(), 2000)
        } else {
          void reloadHistory()
        }
      } catch (error) {
        if (active) setDetailError(errorMessage(error))
      }
    }

    void refreshDetails()
    return () => {
      active = false
      if (timeout !== undefined) window.clearTimeout(timeout)
    }
  }, [reloadHistory, selectedExperimentId])

  async function runExperiment(payload: Record<string, unknown>) {
    if (!lab) return
    setDetailError(null)
    const created = await createExperiment(lab.code, payload)
    setExperiment(created)
    setSelectedExperimentId(created.id)
    await reloadHistory()
  }

  async function addMediaAsset(asset: MediaAsset) {
    setAssets((current) => [asset, ...current.filter((item) => item.id !== asset.id)])
  }

  async function judgeRun(run: PromptRun, value: boolean | null) {
    if (!experiment) return
    try {
      const updated = await judgePromptRun(experiment.id, run.id, value)
      setPromptRuns((current) => current.map((item) => item.id === updated.id ? updated : item))
      setExperiment(await getExperiment(experiment.id))
      setEvents((await listExperimentEvents(experiment.id)).items)
      await reloadHistory()
    } catch (error) {
      setDetailError(errorMessage(error))
    }
  }

  async function refreshAll() {
    setRefreshing(true)
    setDetailError(null)
    await reloadHistory()
    if (lab?.code === 'deepfake') {
      try {
        setAssets((await listMediaAssets()).items)
        setAssetsError(null)
      } catch (error) {
        setAssetsError(errorMessage(error))
      }
    }
    if (selectedExperimentId) {
      try {
        const current = await getExperiment(selectedExperimentId)
        setExperiment(current)
        setEvents((await listExperimentEvents(selectedExperimentId)).items)
        if (current.lab === 'prompt_injection') setPromptRuns((await listPromptRuns(selectedExperimentId)).items)
      } catch (error) {
        setDetailError(errorMessage(error))
      }
    }
    setRefreshing(false)
  }

  async function downloadReport() {
    if (!experiment) return
    setReportError(null)
    try {
      const blob = await downloadExperimentReport(experiment.id)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `experiment-${experiment.id}.md`
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (error) {
      setReportError(errorMessage(error))
    }
  }

  async function togglePoisoningLab() {
    if (!lab || lab.code !== 'poisoning' || !onLabUpdated) return
    setLabToggleBusy(true)
    setLabToggleError(null)
    try {
      const updated = await updateLab('poisoning', {
        enabled: !lab.enabled,
        status: 'simulated',
      })
      onLabUpdated(updated)
    } catch (error) {
      setLabToggleError(errorMessage(error))
    } finally {
      setLabToggleBusy(false)
    }
  }

  const displayName = lab?.name ?? 'Lịch sử thử nghiệm'
  const historyTitle = lab ? 'Lịch sử của Lab này' : 'Lịch sử các phiên thử nghiệm'
  const labNumber = lab ? lab.id ?? index + 1 : null
  const selected = selectedExperimentId
    ? history.find((item) => item.id === selectedExperimentId) ?? experiment
    : null
  const labDisabled = Boolean(lab && !lab.enabled)

  return (
    <section className="lab-workspace">
      <div className="detail-hero">
        <span className="lab-icon large violet"><History size={25} /></span>
        <div className="workspace-heading">
          <span className="eyebrow">{labNumber === null ? 'WORKSPACE · LỊCH SỬ' : `LAB ${String(labNumber).padStart(2, '0')} · ${lab?.code}`}</span>
          <h1>{displayName}</h1>
          <p>{lab?.description ?? 'Xem, lọc và tải báo cáo từ các phiên thử nghiệm đã lưu trong backend.'}</p>
        </div>
        <button className="button button-secondary workspace-refresh" onClick={() => void refreshAll()} disabled={refreshing}>
          <RefreshCw size={15} className={refreshing ? 'spinning' : ''} /> Làm mới
        </button>
      </div>

      {lab && (
        <>
          {labDisabled && (
            <div className="form-message form-message-warning" role="status">
              <Clock3 size={16} /> Lab đang tắt ở backend. Bạn vẫn xem được lịch sử, nhưng không thể tạo phiên mới.
            </div>
          )}
          {lab.code === 'deepfake' && (
            <>
              {assetsError && <div className="inline-error" role="alert">{assetsError}</div>}
              <DeepfakeForm disabled={labDisabled} assets={assets} onUploaded={(asset) => void addMediaAsset(asset)} onRun={runExperiment} />
            </>
          )}
          {lab.code === 'prompt_injection' && (
            <PromptInjectionForm disabled={labDisabled} ollamaStatus={health?.components.ollama.status ?? 'unknown'} onRun={runExperiment} />
          )}
          {lab.code === 'api_lab' && <ApiLabForm disabled={labDisabled} onRun={runExperiment} />}
          {lab.code === 'poisoning' && (
            <div className="content-card planned-panel">
              <div className="card-title"><ShieldAlert size={17} /><h2>Thí nghiệm chỉ dùng dữ liệu tổng hợp</h2></div>
              <p>Hai mô hình Logistic Regression được so sánh trên cùng tập test sạch; chỉ nhãn tập train bị đổi ngẫu nhiên theo tỷ lệ đã chọn. Chỉ số là kết quả đo của lần chạy này, không đảm bảo mọi chỉ số đều giảm.</p>
              {!lab.enabled && (
                <p className="muted-copy">Lab này đang tắt. Quản trị viên có thể bật chế độ mô phỏng để chạy thí nghiệm.</p>
              )}
              {isAdmin && (
                <div className="lab-admin-actions">
                  <button className="button button-secondary" onClick={() => void togglePoisoningLab()} disabled={labToggleBusy}>
                    {labToggleBusy ? <LoaderCircle className="spinning" size={15} /> : <RefreshCw size={15} />}
                    {lab.enabled ? 'Tắt Lab' : 'Bật chế độ mô phỏng'}
                  </button>
                  {labToggleError && <p className="form-message form-message-error" role="alert">{labToggleError}</p>}
                </div>
              )}
            </div>
          )}
          {lab.code === 'poisoning' && <PoisoningForm disabled={labDisabled} onRun={runExperiment} />}
        </>
      )}

      <section className="history-section">
        <div className="section-heading">
          <div><span className="eyebrow">DỮ LIỆU TỪ BACKEND</span><h2>{historyTitle}</h2></div>
        </div>
        {!lab && (
          <label className="field-group history-filter">
            <span>Lọc theo Lab</span>
            <select value={historyFilter} onChange={(event) => setHistoryFilter(event.target.value)}>
              <option value="">Tất cả Lab</option>
              <option value="deepfake">Deepfake</option>
              <option value="prompt_injection">Prompt Injection</option>
              <option value="api_lab">API Security</option>
              <option value="poisoning">Data Poisoning</option>
            </select>
          </label>
        )}
        {historyError && <div className="inline-error" role="alert">{historyError}<button onClick={() => void reloadHistory()}>Thử lại</button></div>}
        {!historyError && history.length === 0 && (
          <div className="empty-panel">Chưa có phiên thử nghiệm nào cho bộ lọc này.</div>
        )}
        {history.length > 0 && (
          <div className="history-list">
            {history.map((item) => (
              <button
                className={`history-item ${selectedExperimentId === item.id ? 'history-item-selected' : ''}`}
                key={item.id}
                onClick={() => {
                  setDetailError(null)
                  setSelectedExperimentId(item.id)
                }}
              >
                <span className={`history-state state-${item.state}`}><i />{stateLabel(item.state)}</span>
                <span className="history-item-main"><strong>{item.lab}</strong><small>{item.id}</small></span>
                <span className="history-item-date">{formatDate(item.created_at)}</span>
              </button>
            ))}
          </div>
        )}
      </section>

      {detailError && <div className="inline-error" role="alert">{detailError}<button onClick={() => void refreshAll()}>Thử tải lại</button></div>}
      {reportError && <div className="inline-error" role="alert">{reportError}</div>}
      {selected && (
        <ExperimentResultView
          experiment={selected}
          events={events}
          promptRuns={promptRuns}
          onJudge={judgeRun}
          onDownload={downloadReport}
        />
      )}
      {lab && assets.length === 0 && lab.code === 'deepfake' && !assetsError && (
        <p className="muted-copy">Chưa tải video nào lên. Cần video được phép sử dụng để bắt đầu Lab Deepfake.</p>
      )}
      {selected && selected.state === 'failed' && selected.error?.code === 'DEP_UNAVAILABLE' && (
        <p className="form-message form-message-warning"><AlertTriangle size={15} /> Kiểm tra cấu hình dịch vụ phụ thuộc (Ollama, FFmpeg hoặc sandbox) trước khi chạy lại.</p>
      )}
    </section>
  )
}
