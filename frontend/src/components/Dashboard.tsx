import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  Activity,
  ArrowDownLeft,
  ArrowRight,
  Bot,
  Check,
  ChevronRight,
  FlaskConical,
  History,
  LayoutDashboard,
  LockKeyhole,
  LogIn,
  LogOut,
  RefreshCw,
  Shield,
  ShieldAlert,
  ShieldCheck,
  TerminalSquare,
  Video,
  Wifi,
  WifiOff,
} from 'lucide-react'
import {
  ApiError,
  getCurrentUser,
  getExperimentsTotal,
  getHealth,
  getLabs,
  getStoredToken,
  login,
  logout,
  type HealthStatus,
  type Lab,
  type UserProfile,
} from '../services/api'
import LabWorkspace from './LabWorkspace'

const labPresentation = [
  {
    code: 'deepfake',
    shortName: 'Deepfake & Identity',
    description: 'Xác minh video và nhận diện dấu hiệu giả mạo danh tính.',
    detail:
      'Lab này nhận video có căn cứ quyền sử dụng (consent_ref), tiền xử lý metadata/khung hình và chạy detector ONNX hoặc đánh giá nội dung tạo sinh.',
    icon: Video,
    tone: 'violet',
    capabilities: ['Upload video an toàn (/media-assets)', 'Tiền xử lý khung hình & cắt mặt (TV2)', 'Detector Deepfake & AI-generated (TV3)'],
  },
  {
    code: 'prompt_injection',
    shortName: 'Prompt Injection',
    description: 'Khảo sát rủi ro chỉ thị độc hại trong chatbot tài liệu.',
    detail:
      'Lab này kết nối Ollama, chạy bộ 14 ca kiểm thử (PI-01..PI-14) theo hai nhánh trước/sau phòng thủ, lưu lượt chạy và hỗ trợ chấm tay ASR.',
    icon: Bot,
    tone: 'blue',
    capabilities: ['14 ca kiểm thử PI-01..PI-14', 'So sánh baseline / phòng thủ qua Ollama', 'Chấm tay prompt-runs & tính lại ASR'],
  },
  {
    code: 'api_lab',
    shortName: 'API Security',
    description: 'Kiểm tra phản hồi API và cơ chế giới hạn tần suất.',
    detail:
      'Lab này gửi loạt request thật tới /sandbox/echo khi tắt/bật rate limiting, đo HTTP 200/429 và độ trễ p50/p95.',
    icon: TerminalSquare,
    tone: 'orange',
    capabilities: ['Kịch bản burst-N tới /sandbox/echo', 'Đối chiếu tắt/bật rate limiting', 'Thống kê HTTP 200/429 & p50/p95'],
  },
  {
    code: 'poisoning',
    shortName: 'Data Poisoning',
    description: 'So sánh mô hình trên dữ liệu tổng hợp sạch và dữ liệu train bị đổi nhãn.',
    detail: 'Mô phỏng an toàn trong bộ nhớ: tập test luôn được giữ sạch, kết quả có thể lặp lại theo seed.',
    icon: FlaskConical,
    tone: 'green',
    capabilities: ['Dữ liệu tổng hợp, không nhận tệp', 'So sánh Accuracy / Precision / Recall / F1', 'Tập test sạch và seed lặp lại'],
  },
]

function getLabPresentation(lab: Lab) {
  return (
    labPresentation.find((item) => item.code === lab.code) ?? {
      code: lab.code,
      shortName: lab.name,
      description: lab.description || 'Mô-đun thử nghiệm bảo mật trong môi trường lab.',
      detail: lab.description || 'Mô-đun này chưa có hướng dẫn chi tiết ở giao diện.',
      icon: Shield,
      tone: 'blue',
      capabilities: ['Chưa khai báo chức năng'],
    }
  )
}

function statusLabel(status: string) {
  if (status === 'real') return 'Chạy thật'
  if (status === 'simulated') return 'Mô phỏng'
  if (status === 'planned') return 'Dự kiến'
  return status
}

function statusBadgeClass(status: string) {
  if (status === 'real') return 'status-real'
  if (status === 'simulated') return 'status-simulated'
  return 'status-planned'
}

function roleLabel(role: string) {
  if (role === 'admin') return 'Quản trị viên'
  if (role === 'user') return 'Người dùng'
  return role
}

interface OverviewProps {
  labs: Lab[]
  experimentsTotal: number | null
  selectedLabCode: string | null
  onSelectLab: (code: string) => void
  onBrowseLabs: () => void
}

function Overview({ labs, experimentsTotal, selectedLabCode, onSelectLab, onBrowseLabs }: OverviewProps) {
  const enabledLabs = labs.filter((lab) => lab.enabled).length
  const realLabs = labs.filter((lab) => lab.status === 'real').length
  const simulatedLabs = labs.filter((lab) => lab.status === 'simulated').length

  return (
    <>
      <section className="welcome-panel">
        <div className="welcome-copy">
          <div className="eyebrow"><span className="live-dot" /> KHÔNG GIAN KIỂM THỬ CÓ KIỂM SOÁT</div>
          <h1>Bảo mật bắt đầu từ<br /><span>những câu hỏi đúng.</span></h1>
          <p>
            Môi trường học tập để quan sát rủi ro AI và an ninh ứng dụng.
            Thực hiện thử nghiệm trong phạm vi được cho phép.
          </p>
          <button className="button button-primary" onClick={onBrowseLabs}>
            Khám phá các Lab <ArrowRight size={16} />
          </button>
        </div>
        <div className="welcome-art" aria-hidden="true">
          <div className="orbit orbit-one" />
          <div className="orbit orbit-two" />
          <div className="orbit-core"><ShieldCheck size={52} strokeWidth={1.4} /></div>
          <span className="orbit-node node-one"><Bot size={17} /></span>
          <span className="orbit-node node-two"><LockKeyhole size={17} /></span>
          <span className="orbit-node node-three"><Activity size={17} /></span>
        </div>
        <div className="welcome-index">01 <span>/ {String(Math.max(labs.length, 4)).padStart(2, '0')}</span></div>
      </section>

      <section className="stats-grid" aria-label="Tổng quan hệ thống">
        <article className="stat-card">
          <span className="stat-icon violet"><FlaskConical size={18} /></span>
          <div><strong>{labs.length}</strong><span>Lab được backend khai báo</span></div>
          <span className="stat-foot">Từ /api/v1/labs</span>
        </article>
        <article className="stat-card">
          <span className="stat-icon green"><Check size={18} /></span>
          <div><strong>{enabledLabs}</strong><span>Lab đang bật</span></div>
          <span className="stat-foot">{realLabs} thật · {simulatedLabs} mô phỏng</span>
        </article>
        <article className="stat-card">
          <span className="stat-icon blue"><History size={18} /></span>
          <div><strong>{experimentsTotal ?? '—'}</strong><span>Phiên kiểm thử đã lưu</span></div>
          <span className="stat-foot">Từ /api/v1/experiments</span>
        </article>
      </section>

      <section className="section-block">
        <div className="section-heading">
          <div><span className="eyebrow">MÔ-ĐUN THỰC HÀNH</span><h2>Các phòng Lab</h2></div>
          <button className="text-button" onClick={onBrowseLabs}>Xem tất cả <ArrowRight size={15} /></button>
        </div>
        <LabGrid labs={labs.slice(0, 4)} selectedLabCode={selectedLabCode} onSelectLab={onSelectLab} />
      </section>

      <section className="notice-strip">
        <span className="notice-icon"><ShieldAlert size={18} /></span>
        <p><strong>Thử nghiệm có trách nhiệm.</strong> Chỉ sử dụng dữ liệu được phép và các hệ thống nằm trong phạm vi lab.</p>
        <ArrowDownLeft className="notice-arrow" size={17} />
      </section>
    </>
  )
}

function LabDirectory({
  labs,
  selectedLabCode,
  onSelectLab,
}: {
  labs: Lab[]
  selectedLabCode: string | null
  onSelectLab: (code: string) => void
}) {
  return (
    <section className="directory-view">
      <div className="section-heading">
        <div><span className="eyebrow">WORKSPACE · PHÒNG THỰC HÀNH</span><h2>Tất cả các Lab</h2></div>
      </div>
      <LabGrid labs={labs} selectedLabCode={selectedLabCode} onSelectLab={onSelectLab} />
    </section>
  )
}

function LabGrid({
  labs,
  selectedLabCode,
  onSelectLab,
}: {
  labs: Lab[]
  selectedLabCode: string | null
  onSelectLab: (code: string) => void
}) {
  if (labs.length === 0) {
    return <div className="empty-panel">Backend chưa khai báo Lab nào.</div>
  }

  return (
    <div className="lab-grid">
      {labs.map((lab) => {
        const presentation = getLabPresentation(lab)
        const Icon = presentation.icon
        return (
          <article className={`lab-card ${lab.enabled ? '' : 'lab-card-disabled'}`} key={lab.code}>
            <div className="lab-card-top">
              <span className={`lab-icon ${presentation.tone}`}><Icon size={20} /></span>
              <div className="badge-group">
                <span className={`status-badge ${statusBadgeClass(lab.status)}`}>
                  <span />{statusLabel(lab.status)}
                </span>
                {!lab.enabled && (
                  <span className="status-badge status-disabled">Đang tắt</span>
                )}
              </div>
            </div>
            <h3>{presentation.shortName}</h3>
            <p>{lab.description || presentation.description}</p>
            <button
              className="lab-link"
              onClick={() => onSelectLab(lab.code)}
              aria-current={selectedLabCode === lab.code ? 'page' : undefined}
            >
              Xem thông tin <ChevronRight size={16} />
            </button>
          </article>
        )
      })}
    </div>
  )
}

function LoginPanel({
  notice,
  onSuccess,
}: {
  notice: string | null
  onSuccess: () => Promise<void>
}) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const trimmedEmail = email.trim()
    if (!trimmedEmail || !password) {
      setFormError('Vui lòng nhập đầy đủ email và mật khẩu.')
      return
    }
    setSubmitting(true)
    setFormError(null)
    try {
      await login(trimmedEmail, password)
      setPassword('')
      await onSuccess()
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Đăng nhập thất bại.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <section className="login-wrap" aria-label="Đăng nhập hệ thống">
      <div className="login-card">
        <div className="login-head">
          <span className="brand-mark"><Shield size={22} /></span>
          <div>
            <span className="eyebrow">XÁC THỰC PHIÊN · /API/V1/AUTH/LOGIN</span>
            <h1>Đăng nhập Sentinel Lab</h1>
          </div>
        </div>
        <p className="login-copy">
          Backend yêu cầu JWT Bearer để truy cập danh sách Lab và thử nghiệm.
          Dùng tài khoản đã khởi tạo bằng <code>python -m app.seed</code> (ví dụ <code>user@lab.local</code> hoặc <code>admin@lab.local</code>).
        </p>

        {notice && <div className="inline-error" role="status">{notice}</div>}
        {formError && <div className="inline-error" role="alert">{formError}</div>}

        <form className="login-form" onSubmit={(event) => void handleSubmit(event)} noValidate>
          <label className="field-group">
            <span>Email</span>
            <input
              type="email"
              name="email"
              autoComplete="username"
              placeholder="user@lab.local"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              disabled={submitting}
              required
            />
          </label>
          <label className="field-group">
            <span>Mật khẩu</span>
            <input
              type="password"
              name="password"
              autoComplete="current-password"
              placeholder="Nhập mật khẩu tài khoản lab"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              disabled={submitting}
              required
            />
          </label>
          <button className="button button-primary login-submit" type="submit" disabled={submitting}>
            <LogIn size={15} /> {submitting ? 'Đang đăng nhập…' : 'Đăng nhập'}
          </button>
        </form>
      </div>
    </section>
  )
}

export default function Dashboard() {
  const [authenticated, setAuthenticated] = useState(() => Boolean(getStoredToken()))
  const [user, setUser] = useState<UserProfile | null>(null)
  const [labs, setLabs] = useState<Lab[]>([])
  const [experimentsTotal, setExperimentsTotal] = useState<number | null>(null)
  const [health, setHealth] = useState<HealthStatus | null>(null)
  const [healthOffline, setHealthOffline] = useState(false)
  const [selectedLabCode, setSelectedLabCode] = useState<string | null>(null)
  const [showAllLabs, setShowAllLabs] = useState(false)
  const [showHistory, setShowHistory] = useState(false)
  const [loading, setLoading] = useState(() => Boolean(getStoredToken()))
  const [error, setError] = useState<string | null>(null)
  const [authNotice, setAuthNotice] = useState<string | null>(null)

  const refreshHealth = useCallback(async () => {
    try {
      const status = await getHealth()
      setHealth(status)
      setHealthOffline(false)
    } catch {
      setHealth(null)
      setHealthOffline(true)
    }
  }, [])

  const loadWorkspace = useCallback(async () => {
    setLoading(true)
    setError(null)
    setAuthNotice(null)
    try {
      const [me, labsPage, totalExp] = await Promise.all([
        getCurrentUser(),
        getLabs(),
        getExperimentsTotal(),
      ])
      setUser(me)
      setLabs(labsPage.items)
      setExperimentsTotal(totalExp)
      setAuthenticated(true)
    } catch (loadError) {
      if (loadError instanceof ApiError && loadError.status === 401) {
        setAuthenticated(false)
        setUser(null)
        setLabs([])
        setExperimentsTotal(null)
        setSelectedLabCode(null)
        setAuthNotice('Phiên đăng nhập đã hết hạn hoặc không hợp lệ. Vui lòng đăng nhập lại.')
      } else {
        setError(loadError instanceof Error ? loadError.message : 'Không thể kết nối tới backend.')
      }
    } finally {
      setLoading(false)
    }
  }, [])

  const refreshAll = useCallback(async () => {
    await Promise.all([refreshHealth(), authenticated ? loadWorkspace() : Promise.resolve()])
  }, [authenticated, loadWorkspace, refreshHealth])

  useEffect(() => {
    let active = true

    getHealth()
      .then((status) => {
        if (active) {
          setHealth(status)
          setHealthOffline(false)
        }
      })
      .catch(() => {
        if (active) {
          setHealth(null)
          setHealthOffline(true)
        }
      })

    if (!getStoredToken()) {
      return () => {
        active = false
      }
    }

    Promise.all([getCurrentUser(), getLabs(), getExperimentsTotal()])
      .then(([me, labsPage, totalExp]) => {
        if (active) {
          setUser(me)
          setLabs(labsPage.items)
          setExperimentsTotal(totalExp)
          setAuthenticated(true)
        }
      })
      .catch((loadError: unknown) => {
        if (!active) return
        if (loadError instanceof ApiError && loadError.status === 401) {
          setAuthenticated(false)
          setUser(null)
          setLabs([])
          setExperimentsTotal(null)
          setAuthNotice('Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.')
        } else {
          setError(loadError instanceof Error ? loadError.message : 'Không thể kết nối tới backend.')
        }
      })
      .finally(() => {
        if (active) setLoading(false)
      })

    return () => {
      active = false
    }
  }, [])

  const selectedLabIndex = labs.findIndex((lab) => lab.code === selectedLabCode)
  const selectedLab = selectedLabIndex >= 0 ? labs[selectedLabIndex] : undefined
  const activePage = !authenticated ? 'login' : selectedLab ? 'lab' : showHistory ? 'history' : showAllLabs ? 'labs' : 'overview'

  function openDashboard() {
    setShowAllLabs(false)
    setShowHistory(false)
    setSelectedLabCode(null)
  }

  function browseLabs() {
    setShowAllLabs(true)
    setShowHistory(false)
    setSelectedLabCode(null)
  }

  function browseHistory() {
    setShowAllLabs(false)
    setShowHistory(true)
    setSelectedLabCode(null)
  }

  function selectLab(code: string) {
    setShowAllLabs(false)
    setShowHistory(false)
    setSelectedLabCode(code)
  }

  function updateLabInList(updatedLab: Lab) {
    setLabs((current) => current.map((lab) => lab.code === updatedLab.code ? updatedLab : lab))
  }

  function handleLogout() {
    logout()
    setAuthenticated(false)
    setUser(null)
    setLabs([])
    setExperimentsTotal(null)
    setSelectedLabCode(null)
    setShowAllLabs(false)
    setShowHistory(false)
    setError(null)
    setAuthNotice(null)
  }

  const backendHasError = healthOffline || health?.status === 'down' || Boolean(error)
  const connectionTitle = backendHasError
    ? 'Backend mất kết nối'
    : health?.status === 'degraded'
      ? 'Backend (Degraded)'
      : 'Backend API'
  const connectionDetail = backendHasError
    ? 'Kiểm tra dịch vụ :8000'
    : health
      ? `v${health.version} · /api/v1`
      : 'FastAPI · /api/v1/labs'
  const avatarInitial = (user?.full_name || user?.email || 'S').trim().charAt(0).toUpperCase() || 'S'

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <button className="brand" onClick={openDashboard} aria-label="Về trang tổng quan">
          <span className="brand-mark"><Shield size={22} /></span>
          <span className="brand-name">SENTINEL<span>AI SECURITY LAB</span></span>
        </button>

        <div className="nav-caption">WORKSPACE</div>
        <nav className="main-nav" aria-label="Điều hướng chính">
          <button
            className={`nav-item ${activePage === 'overview' ? 'selected' : ''}`}
            onClick={openDashboard}
            disabled={!authenticated}
          >
            <LayoutDashboard size={17} /> Tổng quan <span className="nav-active-mark" />
          </button>
          <div className="nav-caption nav-caption-labs">PHÒNG THỰC HÀNH</div>
          {labs.map((lab) => {
            const presentation = getLabPresentation(lab)
            const Icon = presentation.icon
            return (
              <button
                className={`nav-item ${selectedLabCode === lab.code ? 'selected' : ''}`}
                key={lab.code}
                  onClick={() => selectLab(lab.code)}
              >
                <Icon size={17} /><span className="nav-label">{presentation.shortName}</span>
              </button>
            )
          })}
          <button className={`nav-item ${activePage === 'history' ? 'selected' : ''}`} onClick={browseHistory} disabled={!authenticated}>
            <History size={17} /><span className="nav-label">Lịch sử hoạt động</span><span className="nav-active-mark" />
          </button>
        </nav>

        <div className="sidebar-bottom">
          <div className={`connection-card ${backendHasError ? 'connection-error' : ''}`}>
            <span className="connection-icon">{backendHasError ? <WifiOff size={16} /> : <Wifi size={16} />}</span>
            <span><strong>{connectionTitle}</strong><small>{connectionDetail}</small></span>
            <i className={backendHasError ? 'connection-dot offline' : 'connection-dot'} />
          </div>
          <div className="profile-chip">
            <span className="profile-avatar">{avatarInitial}</span>
            <span className="profile-meta">
              <strong>{user ? user.full_name : 'Chưa đăng nhập'}</strong>
              <small>{user ? roleLabel(user.role) : 'Cần xác thực JWT'}</small>
            </span>
            {authenticated && (
              <button className="logout-button" onClick={handleLogout} title="Đăng xuất" aria-label="Đăng xuất">
                <LogOut size={15} />
              </button>
            )}
          </div>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumbs">
            <span>Workspace</span>
            <ChevronRight size={14} />
            <strong>
              {!authenticated
                ? 'Đăng nhập'
                : selectedLab
                  ? getLabPresentation(selectedLab).shortName
                  : showHistory
                    ? 'Lịch sử hoạt động'
                  : showAllLabs
                    ? 'Tất cả các Lab'
                    : 'Tổng quan'}
            </strong>
          </div>
          <div className="topbar-right">
            <span className="environment-tag"><span /> LOCAL ENVIRONMENT</span>
            <button
              className="refresh-button"
              onClick={() => void refreshAll()}
              disabled={loading}
              aria-label="Tải lại dữ liệu"
            >
              <RefreshCw size={16} className={loading ? 'spinning' : ''} />
            </button>
          </div>
        </header>

        <div className="page-content">
          {!authenticated ? (
            <LoginPanel
              notice={authNotice}
              onSuccess={async () => {
                await Promise.all([refreshHealth(), loadWorkspace()])
              }}
            />
          ) : loading && labs.length === 0 ? (
            <div className="state-panel">
              <span className="loader" />
              <strong>Đang kết nối backend…</strong>
              <p>Đang tải danh sách Lab từ FastAPI (<code>/api/v1/labs</code>).</p>
            </div>
          ) : error && labs.length === 0 ? (
            <div className="state-panel error-panel">
              <span className="state-icon"><WifiOff size={21} /></span>
              <strong>Chưa kết nối được backend</strong>
              <p>{error} Hãy kiểm tra backend tại <code>http://127.0.0.1:8000</code> rồi thử lại.</p>
              <button className="button button-primary" onClick={() => void refreshAll()}>
                <RefreshCw size={15} /> Thử kết nối lại
              </button>
            </div>
          ) : (
            <>
              {error && (
                <div className="inline-error" role="alert">
                  {error} <button onClick={() => void refreshAll()}>Thử lại</button>
                </div>
              )}
              {selectedLab ? (
                <LabWorkspace
                  key={selectedLab.code}
                  lab={selectedLab}
                  index={selectedLabIndex}
                  health={health}
                  isAdmin={user?.role === 'admin'}
                  onLabUpdated={updateLabInList}
                />
              ) : showHistory ? (
                <LabWorkspace key="history" lab={null} health={health} />
              ) : showAllLabs ? (
                <LabDirectory labs={labs} selectedLabCode={selectedLabCode} onSelectLab={selectLab} />
              ) : (
                <Overview
                  labs={labs}
                  experimentsTotal={experimentsTotal}
                  selectedLabCode={selectedLabCode}
                  onSelectLab={setSelectedLabCode}
                  onBrowseLabs={browseLabs}
                />
              )}
            </>
          )}
        </div>
        <footer className="page-footer">
          <span>© 2026 SENTINEL AI SECURITY LAB</span>
          <span><span className="footer-dot" /> LAB ENVIRONMENT · CHỈ DÙNG CÓ ỦY QUYỀN</span>
        </footer>
      </main>
    </div>
  )
}
