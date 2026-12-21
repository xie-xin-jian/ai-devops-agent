import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import {
  Database,
  FlaskConical,
  GitCompare,
  Play,
  RefreshCw,
} from 'lucide-react'
import { evalApi } from '../api'
import type { EvalRunPayload } from '../api'
import { usePolling } from '../lib/query'
import Button from '../components/Button'
import { WorkspacePage } from '../components/Workspace'
import type {
  EvalBatchSummary,
  EvalCaseCatalog,
  EvalComparison,
  EvalMetricPoint,
  EvalReport,
  EvalRunStatus,
  EvalTrial,
} from '../types/eval'
import { wilsonCI } from './evaluation/shared'
import type { Tab } from './evaluation/shared'
import { CasesTab } from './evaluation/CasesTab'
import { ExperimentsTab } from './evaluation/ExperimentsTab'
import { CompareTab } from './evaluation/CompareTab'
import { RunModal, RunPanel } from './evaluation/RunModal'

export default function Evaluation() {
  const [tab, setTab] = useState<Tab>('experiments')

  const [batches, setBatches] = useState<EvalBatchSummary[]>([])
  const [selected, setSelected] = useState('')
  const [report, setReport] = useState<EvalReport | null>(null)
  const [loading, setLoading] = useState(false)
  const [expandedCase, setExpandedCase] = useState('')

  const [catalog, setCatalog] = useState<EvalCaseCatalog | null>(null)
  const [catalogError, setCatalogError] = useState('')

  // 跨批次通过率趋势（可选增强：接口失败不影响主流程）
  const [metrics, setMetrics] = useState<EvalMetricPoint[]>([])

  const [baselineStar, setBaselineStar] = useState('')
  const [baselineId, setBaselineId] = useState('')
  const [currentId, setCurrentId] = useState('')
  const [comparison, setComparison] = useState<EvalComparison | null>(null)
  const [comparing, setComparing] = useState(false)

  const [showRunModal, setShowRunModal] = useState(false)
  const [runPrefill, setRunPrefill] = useState<{
    cases: string[]
    trials?: number
    validateOnly?: boolean
  } | null>(null)
  const [runs, setRuns] = useState<EvalRunStatus[]>([])
  const [runError, setRunError] = useState('')
  const prevRunningRef = useRef<Set<string>>(new Set())

  const loadBatches = useCallback(async () => {
    setLoading(true)
    try {
      const res = await evalApi.batches()
      const list = res.batches || []
      setBatches(list)
      setSelected((prev) => prev || list[0]?.batch_id || '')
      setCurrentId((prev) => prev || list[0]?.batch_id || '')
      setBaselineId((prev) => prev || list[1]?.batch_id || list[0]?.batch_id || '')
      setBaselineStar((prev) => prev || list[1]?.batch_id || list[0]?.batch_id || '')
    } finally {
      setLoading(false)
    }
  }, [])

  const loadCatalog = useCallback(async () => {
    try {
      setCatalog(await evalApi.cases())
      setCatalogError('')
    } catch (e: any) {
      setCatalogError(e?.message || '用例目录加载失败')
    }
  }, [])

  const loadMetrics = useCallback(async () => {
    try {
      const res = await evalApi.metrics()
      setMetrics(res.points || [])
    } catch {
      /* 趋势图是可选增强，失败时静默降级为不显示 */
    }
  }, [])

  const pollRuns = useCallback(async () => {
    try {
      const res = await evalApi.runs()
      setRuns(res.runs || [])
    } catch {
      /* 轮询失败静默，下次再试 */
    }
  }, [])

  useEffect(() => {
    loadBatches()
    loadCatalog()
    loadMetrics()
    pollRuns()
  }, [loadBatches, loadCatalog, loadMetrics, pollRuns])

  usePolling(['eval-runs'], pollRuns, 2500, {
    enabled: runs.some((r) => r.status === 'running'),
  })

  useEffect(() => {
    const running = new Set(
      runs.filter((r) => r.status === 'running').map((r) => r.run_id)
    )
    let finished = false
    for (const id of prevRunningRef.current) {
      if (!running.has(id)) finished = true
    }
    prevRunningRef.current = running
    if (finished) {
      loadBatches()
      loadCatalog()
      loadMetrics()
    }
  }, [runs, loadBatches, loadCatalog, loadMetrics])

  useEffect(() => {
    if (!selected) {
      setReport(null)
      return
    }
    setExpandedCase('')
    evalApi
      .report(selected)
      .then(setReport)
      .catch(() => setReport(null))
  }, [selected])

  const runCompare = useCallback(async () => {
    if (!baselineId || !currentId || baselineId === currentId) return
    setComparing(true)
    try {
      setComparison(await evalApi.compare(baselineId, currentId))
    } finally {
      setComparing(false)
    }
  }, [baselineId, currentId])

  // 切到对比页且两个 batch 就绪时自动出一次结论，避免用户面对空面板
  const autoCompareKey = `${baselineId}|${currentId}`
  const lastAutoKey = useRef('')
  useEffect(() => {
    if (tab !== 'compare') return
    if (!baselineId || !currentId || baselineId === currentId) return
    if (lastAutoKey.current === autoCompareKey && comparison) return
    lastAutoKey.current = autoCompareKey
    runCompare()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, autoCompareKey])

  const startRun = async (payload: EvalRunPayload) => {
    setRunError('')
    try {
      await evalApi.run(payload)
      setShowRunModal(false)
      setRunPrefill(null)
      await pollRuns()
    } catch (err: any) {
      setRunError(
        err?.response?.detail?.message ||
          err?.detail?.message ||
          err?.message ||
          '启动失败'
      )
    }
  }

  const openRunModal = (prefill?: typeof runPrefill) => {
    setRunPrefill(prefill ?? null)
    setRunError('')
    setShowRunModal(true)
  }

  const caseGroups = useMemo(() => {
    if (!report) return []
    const groups = new Map<string, EvalTrial[]>()
    for (const trial of report.results || []) {
      const list = groups.get(trial.case_id) || []
      list.push(trial)
      groups.set(trial.case_id, list)
    }
    const built = [...groups.entries()].map(([caseId, trials]) => {
      const completed = trials.filter((t) => t.status === 'completed')
      const passed = completed.filter((t) => t.passed)
      return {
        caseId,
        category: trials[0]?.category || '',
        severity: trials[0]?.severity || 'medium',
        trials,
        completed: completed.length,
        passed: passed.length,
        passRate: completed.length ? passed.length / completed.length : 0,
        ci: wilsonCI(passed.length, completed.length),
      }
    })
    // 失败置顶：安全类失败最优先，其次其它失败，再通过率升序
    const rank = (g: (typeof built)[number]) => {
      const failing = g.passRate < 1
      if (failing && g.category === 'abnormal') return 0
      if (failing) return 1
      return 2
    }
    built.sort((a, b) => rank(a) - rank(b) || a.passRate - b.passRate)
    return built
  }, [report])

  const runningCount = runs.filter((r) => r.status === 'running').length

  return (
    <WorkspacePage
      title="评估工作台"
      description="用例库 → 跑基线 → 改 Prompt 后对比，用统计显著性判断能否合入。"
      wide
      actions={
        <div className="flex items-center gap-2">
          <Button variant="ghost" onClick={() => { loadBatches(); loadCatalog(); loadMetrics() }} disabled={loading}>
            <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
          </Button>
          <Button variant="primary" onClick={() => openRunModal()}>
            <Play size={14} />
            运行评估
          </Button>
        </div>
      }
    >
      <TabBar
        tab={tab}
        onChange={setTab}
        caseCount={catalog?.total ?? 0}
        batchCount={batches.length}
        runningCount={runningCount}
      />

      {runningCount > 0 && (
        <RunPanel
          runs={runs.slice(0, 3)}
          onViewReport={(runId) => {
            setSelected(runId)
            setExpandedCase('')
            setTab('experiments')
          }}
        />
      )}

      {tab === 'cases' && (
        <CasesTab
          catalog={catalog}
          error={catalogError}
          onReload={loadCatalog}
          onRunSelected={(ids) => openRunModal({ cases: ids })}
          onValidate={() => openRunModal({ cases: [], validateOnly: true })}
        />
      )}

      {tab === 'experiments' && (
        <ExperimentsTab
          batches={batches}
          metrics={metrics}
          selected={selected}
          onSelect={setSelected}
          report={report}
          caseGroups={caseGroups}
          expandedCase={expandedCase}
          onToggle={(id) => setExpandedCase((prev) => (prev === id ? '' : id))}
          baselineStar={baselineStar}
          onStar={setBaselineStar}
          onRun={() => openRunModal()}
          onGoCompare={() => setTab('compare')}
        />
      )}

      {tab === 'compare' && (
        <CompareTab
          batches={batches}
          baselineId={baselineId}
          currentId={currentId}
          onBaseline={(id) => { setBaselineId(id); setComparison(null) }}
          onCurrent={(id) => { setCurrentId(id); setComparison(null) }}
          comparison={comparison}
          comparing={comparing}
          onCompare={runCompare}
          onRerun={(ids) => openRunModal({ cases: ids, trials: 10 })}
        />
      )}

      <RunModal
        open={showRunModal}
        onClose={() => { setShowRunModal(false); setRunPrefill(null) }}
        onSubmit={startRun}
        error={runError}
        catalog={catalog}
        prefill={runPrefill}
        batches={batches}
      />
    </WorkspacePage>
  )
}

export function TabBar({
  tab,
  onChange,
  caseCount,
  batchCount,
  runningCount,
}: {
  tab: Tab
  onChange: (t: Tab) => void
  caseCount: number
  batchCount: number
  runningCount: number
}) {
  const items: { key: Tab; label: string; icon: ReactNode; hint: string }[] = [
    { key: 'cases', label: '用例库', icon: <Database size={14} />, hint: `${caseCount}` },
    { key: 'experiments', label: '实验', icon: <FlaskConical size={14} />, hint: `${batchCount}` },
    { key: 'compare', label: '对比', icon: <GitCompare size={14} />, hint: runningCount ? '运行中' : '门禁' },
  ]
  return (
    <div className="mb-5 flex items-center gap-1 border-b border-border-primary">
      {items.map((item) => {
        const active = tab === item.key
        return (
          <button
            key={item.key}
            onClick={() => onChange(item.key)}
            className={`flex items-center gap-1.5 border-b-2 px-3.5 py-2.5 text-[13px] transition-colors ${
              active
                ? 'border-accent-primary font-medium text-text-primary'
                : 'border-transparent text-text-secondary hover:text-text-primary'
            }`}
          >
            {item.icon}
            {item.label}
            <span className="rounded-full bg-bg-tertiary px-1.5 py-0.5 text-[10px] text-text-tertiary">
              {item.hint}
            </span>
          </button>
        )
      })}
      <div className="ml-auto pb-2 text-[11px] text-text-tertiary">
        改 Prompt / 模型 / 工具策略后，先过评估再合入
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* 用例库 Dataset                                                       */
/* ------------------------------------------------------------------ */
