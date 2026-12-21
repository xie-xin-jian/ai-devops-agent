import { useEffect } from 'react'
import { Navigate, Outlet, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import Layout from './components/Layout'
import Chat from './pages/Chat'
import Tasks from './pages/Tasks'
import Cron from './pages/Cron'
import Tools from './pages/Tools'
import MCP from './pages/MCP'
import Skills from './pages/Skills'
import PendingActions from './pages/PendingActions'
import Audit from './pages/Audit'
import Sandboxes from './pages/Sandboxes'
import Recovery from './pages/Recovery'
import Targets from './pages/Targets'
import Evaluation from './pages/Evaluation'
import { useAppStore } from './store/useAppStore'
import { usePolling } from './lib/query'
import { VIEW_PATHS, pathForView, viewFromPath, viewFromSearch } from './routes'

function App() {
  const location = useLocation()
  const navigate = useNavigate()
  const setView = useAppStore((s) => s.setView)
  const checkHealth = useAppStore((s) => s.checkHealth)
  const fetchMessages = useAppStore((s) => s.fetchMessages)
  const fetchTargets = useAppStore((s) => s.fetchTargets)
  const fetchPendingActions = useAppStore((s) => s.fetchPendingActions)

  // 初始化主题
  useEffect(() => {
    const migrated = localStorage.getItem('theme_version') === '4'
    const saved = migrated
      ? (localStorage.getItem('theme') || 'light')
      : 'light'
    localStorage.setItem('theme_version', '4')
    localStorage.setItem('theme', saved)
    document.documentElement.classList.toggle('dark', saved === 'dark')
    document.documentElement.classList.toggle('light', saved !== 'dark')
    useAppStore.setState({ theme: saved === 'dark' ? 'dark' : 'light' })
  }, [])

  // 健康检查：TanStack Query 轮询（后台标签页自动暂停）
  usePolling(['health'], checkHealth, 10_000)

  useEffect(() => {
    fetchMessages()
    fetchTargets()
    fetchPendingActions()
  }, [fetchMessages, fetchTargets, fetchPendingActions])

  // 兼容旧链接 `/?view=xxx`（查询在 hash 之前）与 hash 内查询，重定向到规范路径
  useEffect(() => {
    const requested =
      viewFromSearch(window.location.search) || viewFromSearch(location.search)
    if (requested && VIEW_PATHS[requested] !== location.pathname) {
      navigate(pathForView(requested), { replace: true })
    }
  }, [location.pathname, location.search, navigate])

  // 路由是导航真相源，同步到 store 的 view 字段（兼容尚未迁移的组件）
  useEffect(() => {
    const current = viewFromPath(location.pathname)
    if (current) setView(current)
  }, [location.pathname, setView])

  return (
    <Routes>
      <Route element={<Layout><Outlet /></Layout>}>
        <Route path="/" element={<Navigate to="/chat" replace />} />
        <Route path="/chat" element={<Chat />} />
        <Route path="/tasks" element={<Tasks />} />
        <Route path="/cron" element={<Cron />} />
        <Route path="/tools" element={<Tools />} />
        <Route path="/mcp" element={<MCP />} />
        <Route path="/skills" element={<Skills />} />
        <Route path="/actions" element={<PendingActions />} />
        <Route path="/audit" element={<Audit />} />
        <Route path="/recovery" element={<Recovery />} />
        <Route path="/sandboxes" element={<Sandboxes />} />
        <Route path="/targets" element={<Targets />} />
        <Route path="/eval" element={<Evaluation />} />
        <Route path="*" element={<Navigate to="/chat" replace />} />
      </Route>
    </Routes>
  )
}

export default App
