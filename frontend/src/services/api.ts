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
  if (
    !isRecord(data) ||
    !Array.isArray(data.items) ||
    typeof data.page !== 'number' ||
    typeof data.page_size !== 'number' ||
    typeof data.total !== 'number'
  ) {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Dữ liệu danh sách Lab từ backend không hợp lệ.')
  }

  return {
    items: data.items.map(parseLab),
    page: data.page,
    page_size: data.page_size,
    total: data.total,
  }
}

export async function getExperimentsTotal(): Promise<number> {
  const response = await apiFetch('/api/v1/experiments?page=1&page_size=1')
  const data: unknown = await response.json()
  if (!isRecord(data) || typeof data.total !== 'number') {
    throw new ApiError(500, 'INVALID_RESPONSE', 'Dữ liệu thử nghiệm từ backend không hợp lệ.')
  }
  return data.total
}
