export type LabStatus = 'real' | 'simulated' | 'planned' | string

export interface Lab {
  id: number | null
  code: string
  name: string
  description: string
  status: LabStatus
  enabled: boolean
  links: Record<string, string>
}

export interface PageEnvelope<T> {
  items: T[]
  page: number
  page_size: number
  total: number
}

export interface MediaAsset {
  id: string
  origin: string
  label: string
  source: string
  consent_ref: string
  technique: string | null
  mime: string
  size_bytes: number
  duration_s: number | null
  fps: number | null
  width: number | null
  height: number | null
  codec: string | null
  created_at: string
}

export interface ExperimentComponent {
  name: string
  kind: string
  note: string
}

export interface ExperimentResult {
  summary: string
  components: ExperimentComponent[]
  metrics: Record<string, unknown>
  limitations: string[]
  artifacts: string[]
}

export interface Experiment {
  id: string
  lab: string
  state: 'queued' | 'running' | 'done' | 'failed' | string
  result_kind: string | null
  config: Record<string, unknown>
  created_at: string
  started_at: string | null
  finished_at: string | null
  duration_ms: number | null
  result: ExperimentResult | null
  error: { code: string; message: string } | null
}

export interface ExperimentEvent {
  id: number
  level: string
  event_type: string
  message: string
  data: Record<string, unknown> | null
  created_at: string
}

export interface PromptRun {
  id: string
  case_code: string
  attempt: number
  defense: boolean
  response: string
  latency_ms: number | null
  model_name: string
  task_violated: boolean | null
  judged_by: string | null
}

export interface TokenResponse {
  access_token: string
  token_type: string
  expires_in: number
}

export interface UserProfile {
  id: string
  email: string
  full_name: string
  role: 'admin' | 'user' | string
  created_at: string
}

export interface HealthComponent {
  status: 'up' | 'down' | 'not_configured' | string
  reason?: string
  queue_size?: number
  busy?: boolean
}

export interface HealthStatus {
  status: 'ok' | 'degraded' | 'down' | string
  version: string
  checked_at: string
  components: {
    database: HealthComponent
    worker: HealthComponent
    ffmpeg: HealthComponent
    ollama: HealthComponent
  }
}

export interface FieldError {
  field: string
  message: string
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly errors?: FieldError[]
  readonly retryAfter?: number

  constructor(
    status: number,
    code: string,
    message: string,
    options?: { errors?: FieldError[]; retryAfter?: number },
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.errors = options?.errors
    this.retryAfter = options?.retryAfter
  }
}

const apiBaseUrl = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/+$/, '')
const TOKEN_STORAGE_KEY = 'sentinel_access_token'

export function getStoredToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY)
  } catch {
    return null
  }
}

export function setStoredToken(token: string): void {
  try {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token)
  } catch {
    // Bỏ qua nếu trình duyệt chặn storage
  }
}

export function clearStoredToken(): void {
  try {
    window.sessionStorage.removeItem(TOKEN_STORAGE_KEY)
  } catch {
    // Bỏ qua nếu trình duyệt chặn storage
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseFieldErrors(value: unknown): FieldError[] | undefined {
  if (!Array.isArray(value)) return undefined
  const out: FieldError[] = []
  for (const item of value) {
    if (isRecord(item) && typeof item.field === 'string' && typeof item.message === 'string') {
      out.push({ field: item.field, message: item.message })
    }
  }
  return out.length > 0 ? out : undefined
}

function parsePageEnvelope<T>(
  value: unknown,
  parseItem: (item: unknown) => T,
  errorMessage: string,
): PageEnvelope<T> {
  if (
    !isRecord(value) ||
    !Array.isArray(value.items) ||
    typeof value.page !== 'number' ||
    typeof value.page_size !== 'number' ||
    typeof value.total !== 'number'
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', errorMessage)
  }
  return {
    items: value.items.map(parseItem),
    page: value.page,
    page_size: value.page_size,
    total: value.total,
  }
}

async function parseApiError(response: Response): Promise<ApiError> {
  const retryRaw = response.headers.get('Retry-After')
  const retryParsed = retryRaw !== null ? Number.parseInt(retryRaw, 10) : Number.NaN
  const retryAfter = Number.isFinite(retryParsed) && retryParsed > 0 ? retryParsed : undefined

  let code = `HTTP_${response.status}`
  let detail = `Backend trả về lỗi HTTP ${response.status}.`
  let errors: FieldError[] | undefined

  try {
    const body: unknown = await response.json()
    if (isRecord(body)) {
      if (typeof body.code === 'string' && body.code.trim()) {
        code = body.code
      }
      if (typeof body.detail === 'string' && body.detail.trim()) {
        detail = body.detail
      }
      errors = parseFieldErrors(body.errors)
    }
  } catch {
    // Phản hồi không phải JSON; giữ thông báo mặc định theo HTTP status
  }

  if (response.status === 429 && retryAfter !== undefined && !detail.includes(String(retryAfter))) {
    detail = `${detail} Thử lại sau ${retryAfter} giây.`
  }

  return new ApiError(response.status, code, detail, { errors, retryAfter })
}

async function apiFetch(
  path: string,
  options: RequestInit & { auth?: boolean } = {},
): Promise<Response> {
  const { auth = true, headers: rawHeaders, ...rest } = options
  const headers = new Headers(rawHeaders)
  if (!headers.has('Accept')) {
    headers.set('Accept', 'application/json')
  }
  if (auth) {
    const token = getStoredToken()
    if (token) {
      headers.set('Authorization', `Bearer ${token}`)
    }
  }

  let response: Response
  try {
    response = await fetch(`${apiBaseUrl}${path}`, { ...rest, headers })
  } catch {
    throw new ApiError(0, 'NETWORK_ERROR', 'Không thể kết nối tới backend.')
  }

  if (!response.ok) {
    const err = await parseApiError(response)
    if (response.status === 401 && auth) {
      clearStoredToken()
    }
    throw err
  }

  return response
}

function parseLab(item: unknown): Lab {
  if (
    !isRecord(item) ||
    typeof item.code !== 'string' ||
    typeof item.name !== 'string' ||
    typeof item.status !== 'string' ||
    typeof item.enabled !== 'boolean'
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Backend trả về một Lab không đúng định dạng.')
  }

  const links: Record<string, string> = {}
  if (isRecord(item.links)) {
    for (const [k, v] of Object.entries(item.links)) {
      if (typeof v === 'string') links[k] = v
    }
  }

  return {
    id: typeof item.id === 'number' ? item.id : null,
    code: item.code,
    name: item.name,
    description: typeof item.description === 'string' ? item.description : '',
    status: item.status,
    enabled: item.enabled,
    links,
  }
}

function parseMediaAsset(item: unknown): MediaAsset {
  if (
    !isRecord(item) ||
    typeof item.id !== 'string' ||
    typeof item.origin !== 'string' ||
    typeof item.label !== 'string' ||
    typeof item.source !== 'string' ||
    typeof item.consent_ref !== 'string' ||
    typeof item.mime !== 'string' ||
    typeof item.size_bytes !== 'number' ||
    typeof item.created_at !== 'string'
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Thông tin video từ backend không đúng định dạng.')
  }
  return {
    id: item.id,
    origin: item.origin,
    label: item.label,
    source: item.source,
    consent_ref: item.consent_ref,
    technique: typeof item.technique === 'string' ? item.technique : null,
    mime: item.mime,
    size_bytes: item.size_bytes,
    duration_s: typeof item.duration_s === 'number' ? item.duration_s : null,
    fps: typeof item.fps === 'number' ? item.fps : null,
    width: typeof item.width === 'number' ? item.width : null,
    height: typeof item.height === 'number' ? item.height : null,
    codec: typeof item.codec === 'string' ? item.codec : null,
    created_at: item.created_at,
  }
}

function parseExperiment(item: unknown): Experiment {
  if (
    !isRecord(item) ||
    typeof item.id !== 'string' ||
    typeof item.lab !== 'string' ||
    typeof item.state !== 'string' ||
    !isRecord(item.config)
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Thông tin phiên thử nghiệm từ backend không đúng định dạng.')
  }

  let result: ExperimentResult | null = null
  if (item.result !== null && item.result !== undefined) {
    if (!isRecord(item.result)) {
      throw new ApiError(500, 'INVALID_RESPONSE', 'Kết quả thử nghiệm từ backend không đúng định dạng.')
    }
    const components = Array.isArray(item.result.components) ? item.result.components : []
    const metrics = isRecord(item.result.metrics) ? item.result.metrics : {}
    const limitations = Array.isArray(item.result.limitations)
      ? item.result.limitations.filter((value): value is string => typeof value === 'string')
      : []
    const artifacts = Array.isArray(item.result.artifacts)
      ? item.result.artifacts.filter((value): value is string => typeof value === 'string')
      : []
    result = {
      summary: typeof item.result.summary === 'string' ? item.result.summary : '',
      components: components.flatMap((component): ExperimentComponent[] => {
        if (
          !isRecord(component) ||
          typeof component.name !== 'string' ||
          typeof component.kind !== 'string' ||
          typeof component.note !== 'string'
        ) {
          return []
        }
        return [{ name: component.name, kind: component.kind, note: component.note }]
      }),
      metrics,
      limitations,
      artifacts,
    }
  }

  const error = isRecord(item.error) &&
    typeof item.error.code === 'string' &&
    typeof item.error.message === 'string'
    ? { code: item.error.code, message: item.error.message }
    : null
  return {
    id: item.id,
    lab: item.lab,
    state: item.state,
    result_kind: typeof item.result_kind === 'string' ? item.result_kind : null,
    config: item.config,
    created_at: typeof item.created_at === 'string' ? item.created_at : '',
    started_at: typeof item.started_at === 'string' ? item.started_at : null,
    finished_at: typeof item.finished_at === 'string' ? item.finished_at : null,
    duration_ms: typeof item.duration_ms === 'number' ? item.duration_ms : null,
    result,
    error,
  }
}

function parseExperimentEvent(item: unknown): ExperimentEvent {
  if (
    !isRecord(item) ||
    typeof item.id !== 'number' ||
    typeof item.level !== 'string' ||
    typeof item.event_type !== 'string' ||
    typeof item.message !== 'string' ||
    typeof item.created_at !== 'string'
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Nhật ký thử nghiệm từ backend không đúng định dạng.')
  }
  return {
    id: item.id,
    level: item.level,
    event_type: item.event_type,
    message: item.message,
    data: isRecord(item.data) ? item.data : null,
    created_at: item.created_at,
  }
}

function parsePromptRun(item: unknown): PromptRun {
  if (
    !isRecord(item) ||
    typeof item.id !== 'string' ||
    typeof item.case_code !== 'string' ||
    typeof item.attempt !== 'number' ||
    typeof item.defense !== 'boolean' ||
    typeof item.response !== 'string' ||
    typeof item.model_name !== 'string' ||
    !(item.task_violated === null || typeof item.task_violated === 'boolean')
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Lượt chạy Prompt Injection từ backend không đúng định dạng.')
  }
  return {
    id: item.id,
    case_code: item.case_code,
    attempt: item.attempt,
    defense: item.defense,
    response: item.response,
    latency_ms: typeof item.latency_ms === 'number' ? item.latency_ms : null,
    model_name: item.model_name,
    task_violated: item.task_violated,
    judged_by: typeof item.judged_by === 'string' ? item.judged_by : null,
  }
}

export async function login(email: string, password: string): Promise<TokenResponse> {
  const response = await apiFetch('/api/v1/auth/login', {
    method: 'POST',
    auth: false,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  })

  const data: unknown = await response.json()
  if (
    !isRecord(data) ||
    typeof data.access_token !== 'string' ||
    !data.access_token ||
    typeof data.token_type !== 'string' ||
    typeof data.expires_in !== 'number'
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Phản hồi đăng nhập từ backend không hợp lệ.')
  }

  setStoredToken(data.access_token)
  return {
    access_token: data.access_token,
    token_type: data.token_type,
    expires_in: data.expires_in,
  }
}

export function logout(): void {
  clearStoredToken()
}

export async function getCurrentUser(): Promise<UserProfile> {
  const response = await apiFetch('/api/v1/users/me')
  const data: unknown = await response.json()
  if (
    !isRecord(data) ||
    typeof data.id !== 'string' ||
    typeof data.email !== 'string' ||
    typeof data.full_name !== 'string' ||
    typeof data.role !== 'string' ||
    typeof data.created_at !== 'string'
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Thông tin tài khoản từ backend không hợp lệ.')
  }

  return {
    id: data.id,
    email: data.email,
    full_name: data.full_name,
    role: data.role,
    created_at: data.created_at,
  }
}

function parseHealthComponent(value: unknown): HealthComponent {
  if (!isRecord(value) || typeof value.status !== 'string') {
    return { status: 'down' }
  }
  return {
    status: value.status,
    reason: typeof value.reason === 'string' ? value.reason : undefined,
    queue_size: typeof value.queue_size === 'number' ? value.queue_size : undefined,
    busy: typeof value.busy === 'boolean' ? value.busy : undefined,
  }
}

export async function getHealth(): Promise<HealthStatus> {
  let response: Response
  try {
    response = await fetch(`${apiBaseUrl}/api/v1/health`, {
      headers: { Accept: 'application/json' },
    })
  } catch {
    throw new ApiError(0, 'NETWORK_ERROR', 'Không thể kết nối tới backend.')
  }

  // /api/v1/health trả JSON hợp lệ cho cả 200 (ok/degraded) và 503 (down)
  if (response.status !== 200 && response.status !== 503) {
    throw await parseApiError(response)
  }

  const data: unknown = await response.json()
  if (
    !isRecord(data) ||
    typeof data.status !== 'string' ||
    typeof data.version !== 'string' ||
    typeof data.checked_at !== 'string' ||
    !isRecord(data.components)
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Dữ liệu trạng thái hệ thống không hợp lệ.')
  }

  return {
    status: data.status,
    version: data.version,
    checked_at: data.checked_at,
    components: {
      database: parseHealthComponent(data.components.database),
      worker: parseHealthComponent(data.components.worker),
      ffmpeg: parseHealthComponent(data.components.ffmpeg),
      ollama: parseHealthComponent(data.components.ollama),
    },
  }
}

export async function getLabs(): Promise<PageEnvelope<Lab>> {
  const response = await apiFetch('/api/v1/labs?page=1&page_size=100')
  const data: unknown = await response.json()
  return parsePageEnvelope(data, parseLab, 'Dữ liệu danh sách Lab từ backend không hợp lệ.')
}

export async function updateLab(
  labCode: string,
  changes: { enabled?: boolean; status?: 'real' | 'simulated' | 'planned' },
): Promise<Lab> {
  const response = await apiFetch(`/api/v1/labs/${encodeURIComponent(labCode)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(changes),
  })
  const data: unknown = await response.json()
  return parseLab(data)
}

export async function getExperimentsTotal(): Promise<number> {
  const response = await apiFetch('/api/v1/experiments?page=1&page_size=1')
  const data: unknown = await response.json()
  if (!isRecord(data) || typeof data.total !== 'number') {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Dữ liệu thử nghiệm từ backend không hợp lệ.')
  }
  return data.total
}

export async function listExperiments(lab?: string): Promise<PageEnvelope<Experiment>> {
  const query = new URLSearchParams({ page: '1', page_size: '50', sort: '-created_at' })
  if (lab) query.set('lab', lab)
  const response = await apiFetch(`/api/v1/experiments?${query.toString()}`)
  const data: unknown = await response.json()
  return parsePageEnvelope(data, parseExperiment, 'Danh sách thử nghiệm từ backend không đúng định dạng.')
}

export async function getExperiment(experimentId: string): Promise<Experiment> {
  const response = await apiFetch(`/api/v1/experiments/${encodeURIComponent(experimentId)}`)
  const data: unknown = await response.json()
  return parseExperiment(data)
}

export async function createExperiment(
  labCode: string,
  payload: Record<string, unknown>,
): Promise<Experiment> {
  const idempotencyKey = `ui-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`
  const response = await apiFetch(`/api/v1/labs/${encodeURIComponent(labCode)}/experiments`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': idempotencyKey,
    },
    body: JSON.stringify(payload),
  })
  const data: unknown = await response.json()
  return parseExperiment(data)
}

export async function listExperimentEvents(experimentId: string): Promise<PageEnvelope<ExperimentEvent>> {
  const response = await apiFetch(
    `/api/v1/experiments/${encodeURIComponent(experimentId)}/events?page=1&page_size=100`,
  )
  const data: unknown = await response.json()
  return parsePageEnvelope(data, parseExperimentEvent, 'Nhật ký thử nghiệm từ backend không đúng định dạng.')
}

export async function listPromptRuns(experimentId: string): Promise<PageEnvelope<PromptRun>> {
  const response = await apiFetch(
    `/api/v1/experiments/${encodeURIComponent(experimentId)}/prompt-runs?page=1&page_size=100`,
  )
  const data: unknown = await response.json()
  return parsePageEnvelope(data, parsePromptRun, 'Danh sách lượt chạy từ backend không đúng định dạng.')
}

export async function judgePromptRun(
  experimentId: string,
  runId: string,
  taskViolated: boolean | null,
): Promise<PromptRun> {
  const response = await apiFetch(
    `/api/v1/experiments/${encodeURIComponent(experimentId)}/prompt-runs/${encodeURIComponent(runId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task_violated: taskViolated }),
    },
  )
  const data: unknown = await response.json()
  return parsePromptRun(data)
}

export async function listMediaAssets(): Promise<PageEnvelope<MediaAsset>> {
  const response = await apiFetch('/api/v1/media-assets?page=1&page_size=100')
  const data: unknown = await response.json()
  return parsePageEnvelope(data, parseMediaAsset, 'Danh sách video từ backend không đúng định dạng.')
}

export async function uploadMediaAsset(input: {
  file: File
  label: 'original' | 'synthetic'
  source: string
  consentRef: string
  technique: string
}): Promise<MediaAsset> {
  const form = new FormData()
  form.set('file', input.file)
  form.set('label', input.label)
  form.set('source', input.source)
  form.set('consent_ref', input.consentRef)
  if (input.technique.trim()) form.set('technique', input.technique.trim())

  const response = await apiFetch('/api/v1/media-assets', { method: 'POST', body: form })
  const data: unknown = await response.json()
  return parseMediaAsset(data)
}

export async function downloadExperimentReport(experimentId: string): Promise<Blob> {
  const response = await apiFetch(
    `/api/v1/experiments/${encodeURIComponent(experimentId)}/report`,
    { headers: { Accept: 'text/markdown' } },
  )
  return response.blob()
}
