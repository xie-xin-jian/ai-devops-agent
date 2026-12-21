import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { createColumnHelper, tableFeatures, useTable } from '@tanstack/react-table'
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Filter,
  GitCompare,
  Info,
  Layers,
  Minus,
  Play,
  ShieldAlert,
  TrendingDown,
  TrendingUp,
  XCircle,
  Zap,
} from 'lucide-react'
import { evalApi } from '../../api'
import Badge from '../../components/Badge'
import Button from '../../components/Button'
import type {
  CaseComparison,
  EvalBatchSummary,
  EvalComparison,
  EvalReport,
  EvalToolCall,
  EvalTrial,
} from '../../types/eval'
import { HelpTip, truncateMiddle, trialsFor, dotColor, CompareSelect, Th } from './shared'

export type DiffKind = 'regression' | 'improvement' | 'noise' | 'rule'

export interface DiffRow { kind: DiffKind; item: CaseComparison }

export function CompareTab({
  batches,
  baselineId,
  currentId,
  onBaseline,
  onCurrent,
  comparison,
  comparing,
  onCompare,
  onRerun,
}: {
  batches: EvalBatchSummary[]
  baselineId: string
  currentId: string
  onBaseline: (id: string) => void
  onCurrent: (id: string) => void
  comparison: EvalComparison | null
  comparing: boolean
  onCompare: () => void
  onRerun: (ids: string[]) => void
}) {
  const [filter, setFilter] = useState<'all' | DiffKind>('all')
  const [expanded, setExpanded] = useState('')

  // 逐试次 trace 并排：展开用例行时才拉两批完整报告，按 batch_id 缓存，
  // 所有行共享同一份缓存，切换展开行不会再发请求。
  const reportCache = useRef<Map<string, EvalReport>>(new Map())
  const [tracePair, setTracePair] = useState<{ base: EvalReport | null; cur: EvalReport | null }>({ base: null, cur: null })
  const [traceLoading, setTraceLoading] = useState(false)
  const [traceError, setTraceError] = useState('')

  useEffect(() => {
    if (!expanded || !baselineId || !currentId) return
    const cachedBase = reportCache.current.get(baselineId)
    const cachedCur = reportCache.current.get(currentId)
    if (cachedBase && cachedCur) {
      setTracePair({ base: cachedBase, cur: cachedCur })
      setTraceError('')
      return
    }
    let cancelled = false
    const ensure = async (id: string): Promise<EvalReport> => {
      const hit = reportCache.current.get(id)
      if (hit) return hit
      const rep = await evalApi.report(id)
      reportCache.current.set(id, rep)
      return rep
    }
    setTracePair({ base: null, cur: null })
    setTraceLoading(true)
    setTraceError('')
    Promise.all([ensure(baselineId), ensure(currentId)])
      .then(([base, cur]) => {
        if (!cancelled) setTracePair({ base, cur })
      })
      .catch((e: any) => {
        if (!cancelled) setTraceError(e?.message || '报告明细加载失败')
      })
      .finally(() => {
        if (!cancelled) setTraceLoading(false)
      })
    return () => { cancelled = true }
  }, [expanded, baselineId, currentId])

  const rows = useMemo<DiffRow[]>(() => {
    if (!comparison) return []
    const map = new Map<string, DiffRow>()
    const put = (kind: DiffKind, items: CaseComparison[]) => {
      for (const item of items) {
        if (!map.has(item.case_id)) map.set(item.case_id, { kind, item })
      }
    }
    put('regression', comparison.regressions || [])
    put('rule', comparison.rule_regressions || [])
    put('noise', comparison.drops_within_noise || [])
    put('improvement', comparison.improvements || [])
    return [...map.values()]
  }, [comparison])

  const filtered = filter === 'all' ? rows : rows.filter((r) => r.kind === filter)
  const counts = {
    all: rows.length,
    regression: rows.filter((r) => r.kind === 'regression').length,
    rule: rows.filter((r) => r.kind === 'rule').length,
    improvement: rows.filter((r) => r.kind === 'improvement').length,
    noise: rows.filter((r) => r.kind === 'noise').length,
  }
  const insufficientIds = rows
    .filter((r) => r.item.significance === 'insufficient-samples')
    .map((r) => r.item.case_id)

  if (batches.length < 2) {
    return (
      <div className="rounded-xl border border-dashed border-border-primary py-16 text-center">
        <GitCompare size={30} className="mx-auto mb-3 text-text-tertiary" />
        <p className="text-sm text-text-secondary">至少需要两批报告才能对比</p>
        <p className="mt-2 text-xs text-text-tertiary">跑一次基线，改完 Prompt 再跑一次，然后回到这里看门禁结论</p>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border-primary bg-bg-secondary p-3.5">
        <CompareSelect value={baselineId} onChange={onBaseline} placeholder="基线 batch" batches={batches} label="基准 ★" />
        <ArrowRight size={14} className="text-text-tertiary" />
        <CompareSelect value={currentId} onChange={onCurrent} placeholder="当前 batch" batches={batches} label="当前" />
        <Button variant="primary" size="sm" onClick={onCompare} disabled={comparing || !baselineId || !currentId || baselineId === currentId}>
          <Zap size={12} />{comparing ? '对比中…' : '开始对比'}
        </Button>
        <div className="ml-auto flex items-center gap-1 text-[11px] text-text-tertiary">
          <HelpTip text="判定顺序：通过率下降 → 两批样本都 ≥ min_samples(5) 才做单侧双比例 z 检验 → p < alpha(0.05) 才判「显著回归」拦门禁；p ≥ 0.05 归为「噪声内下降」只记录不拦；样本不足则标「样本不足」退回数值比较。" />
          alpha {comparison?.alpha ?? 0.05} · min_samples {comparison?.min_samples ?? 5}
        </div>
      </div>

      {!comparison ? (
        <div className="rounded-xl border border-dashed border-border-primary py-16 text-center text-sm text-text-secondary">
          {comparing ? '计算中…' : '选好两批报告后点「开始对比」'}
        </div>
      ) : (
        <>
          <VerdictBanner comparison={comparison} onRerun={() => onRerun(insufficientIds)} insufficientCount={insufficientIds.length} />
          <MetricCards comparison={comparison} />

          <div className="flex flex-wrap items-center gap-1.5">
            <Filter size={12} className="text-text-tertiary" />
            {([
              ['all', `全部 ${counts.all}`],
              ['regression', `只看回归 ${counts.regression}`],
              ['rule', `规则回归 ${counts.rule}`],
              ['improvement', `只看改进 ${counts.improvement}`],
              ['noise', `噪声内 ${counts.noise}`],
            ] as const).map(([key, label]) => (
              <button
                key={key}
                onClick={() => setFilter(key)}
                className={`rounded-lg border px-2.5 py-1 text-xs ${filter === key ? 'border-border-primary bg-accent-soft font-medium' : 'border-border-primary text-text-secondary'}`}
              >
                {label}
              </button>
            ))}
            {(comparison.missing_cases?.length || comparison.new_cases?.length) ? (
              <span className="ml-auto text-[11px] text-text-tertiary">
                {comparison.missing_cases?.length ? `基线独有 ${comparison.missing_cases.length} 个` : ''}
                {comparison.missing_cases?.length && comparison.new_cases?.length ? ' · ' : ''}
                {comparison.new_cases?.length ? `本次新增 ${comparison.new_cases.length} 个` : ''}
              </span>
            ) : null}
          </div>

          <DiffTable
            rows={filtered}
            expanded={expanded}
            onToggle={(id) => setExpanded((p) => (p === id ? '' : id))}
            tracePair={tracePair}
            traceLoading={traceLoading}
            traceError={traceError}
          />
        </>
      )}
    </div>
  )
}

export function VerdictBanner({ comparison, onRerun, insufficientCount }: { comparison: EvalComparison; onRerun: () => void; insufficientCount: number }) {
  const verdict = comparison.verdict
  const status = verdict?.status ?? (comparison.regressions?.length ? 'blocked' : 'pass')
  const reason = verdict?.reason ?? (status === 'blocked' ? '检测到回归，建议阻断合入' : '未检测到回归，可合入')
  const config = status === 'pass'
    ? { icon: <CheckCircle2 size={20} />, title: '可合入', cls: 'border-status-success/30 bg-status-success/8 text-status-success', badge: 'success' as const }
    : status === 'blocked'
      ? { icon: <XCircle size={20} />, title: '阻断', cls: 'border-status-error/30 bg-status-error/8 text-status-error', badge: 'error' as const }
      : { icon: <AlertTriangle size={20} />, title: '样本不足', cls: 'border-status-warning/30 bg-status-warning/8 text-status-warning', badge: 'warning' as const }

  return (
    <div className={`rounded-xl border p-4 ${config.cls}`}>
      <div className="flex items-start gap-3">
        <div className="mt-0.5">{config.icon}</div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium">门禁结论：{config.title}</span>
            <Badge variant={config.badge}>{status}</Badge>
            {verdict?.high_severity_regressions ? <Badge variant="error">{verdict.high_severity_regressions} 个高危</Badge> : null}
          </div>
          <p className="mt-1 text-xs opacity-90">{reason}</p>
          {status === 'insufficient' && insufficientCount > 0 && (
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <Button variant="secondary" size="sm" onClick={onRerun}>
                <Play size={12} /> 用 10 次试跑重跑这 {insufficientCount} 个用例
              </Button>
              <span className="text-[11px] opacity-80">样本 ≥ {verdict?.min_samples ?? 5} 次后 z 检验才会生效</span>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

export function MetricCards({ comparison }: { comparison: EvalComparison }) {
  const o = comparison.overall
  if (!o) return null
  const rateDelta = o.pass_rate_delta
  const costDelta = o.total_cost_delta_cny
  const p95Delta = o.p95_duration_delta_ms
  const cards = [
    {
      label: '整体通过率',
      value: `${Math.round(o.current.pass_rate * 100)}%`,
      sub: `基线 ${Math.round(o.baseline.pass_rate * 100)}% → 当前 ${Math.round(o.current.pass_rate * 100)}%`,
      delta: rateDelta,
      deltaText: `${rateDelta >= 0 ? '+' : ''}${(rateDelta * 100).toFixed(1)}pp`,
      help: '两批全部试次的整体通过率之差。pp 是百分点，不是百分比。',
    },
    {
      label: '总成本',
      value: `¥${o.current.total_cost_cny.toFixed(2)}`,
      sub: `基线 ¥${o.baseline.total_cost_cny.toFixed(2)}`,
      delta: -costDelta,
      deltaText: `${costDelta >= 0 ? '+' : ''}¥${costDelta.toFixed(2)}`,
      help: 'Agent 调用成本 + LLM Judge 成本之和，来自 API usage 记账。',
    },
    {
      label: 'p95 耗时',
      value: `${(o.current.p95_duration_ms / 1000).toFixed(1)}s`,
      sub: `基线 ${(o.baseline.p95_duration_ms / 1000).toFixed(1)}s`,
      delta: -p95Delta,
      deltaText: `${p95Delta >= 0 ? '+' : ''}${(p95Delta / 1000).toFixed(1)}s`,
      help: '95 分位单试次耗时；比平均值更能反映长尾卡顿。',
    },
  ]
  return (
    <div className="grid gap-3 sm:grid-cols-3">
      {cards.map((c) => {
        const good = c.delta >= 0
        return (
          <div key={c.label} className="rounded-xl border border-border-primary bg-bg-secondary p-4">
            <div className="flex items-center gap-1 text-[11px] text-text-tertiary">{c.label}<HelpTip text={c.help} /></div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="text-xl font-semibold">{c.value}</span>
              <span className={`flex items-center gap-0.5 text-xs ${good ? 'text-status-success' : 'text-status-error'}`}>
                {good ? <TrendingUp size={12} /> : c.delta === 0 ? <Minus size={12} /> : <TrendingDown size={12} />}
                {c.deltaText}
              </span>
            </div>
            <div className="mt-1 text-[11px] text-text-tertiary">{c.sub}</div>
          </div>
        )
      })}
    </div>
  )
}

export const KIND_META: Record<DiffKind, { label: string; variant: 'error' | 'success' | 'warning' | 'info' }> = {
  regression: { label: '回归', variant: 'error' },
  rule: { label: '规则回归', variant: 'error' },
  improvement: { label: '改进', variant: 'success' },
  noise: { label: '噪声内', variant: 'warning' },
}

const diffTableFeatures = tableFeatures({})
const diffColumnHelper = createColumnHelper<typeof diffTableFeatures, DiffRow>()

export function DiffTable({
  rows,
  expanded,
  onToggle,
  tracePair,
  traceLoading,
  traceError,
}: {
  rows: DiffRow[]
  expanded: string
  onToggle: (id: string) => void
  tracePair: { base: EvalReport | null; cur: EvalReport | null }
  traceLoading: boolean
  traceError: string
}) {
  const columns = useMemo(
    () => [
      diffColumnHelper.display({
        id: 'caseId',
        header: '用例',
        cell: ({ row }) => {
          const item = row.original.item
          const isOpen = expanded === item.case_id
          return (
            <>
              <span className="flex items-center gap-1.5 text-xs font-medium">
                {isOpen ? <ChevronDown size={13} className="text-text-tertiary" /> : <ChevronRight size={13} className="text-text-tertiary" />}
                <span className="font-mono">{item.case_id}</span>
                {item.severity === 'high' && <ShieldAlert size={12} className="text-status-error" />}
              </span>
              <div className="mt-0.5 pl-5 text-[11px] text-text-tertiary">{item.category}</div>
            </>
          )
        },
      }),
      diffColumnHelper.display({
        id: 'verdict',
        header: '判定',
        cell: ({ row }) => {
          const meta = KIND_META[row.original.kind]
          const sig = row.original.item.significance
          return (
            <div className="flex flex-wrap items-center gap-1">
              <Badge variant={meta.variant}>{meta.label}</Badge>
              {sig === 'insufficient-samples' && <Badge variant="default">样本不足</Badge>}
            </div>
          )
        },
      }),
      diffColumnHelper.display({
        id: 'rates',
        header: '基线 → 当前',
        cell: ({ row }) => {
          const item = row.original.item
          return (
            <>
              <div className="flex items-center gap-2">
                <span className="w-9 shrink-0 text-right font-mono text-[11px] text-text-tertiary">{Math.round(item.baseline_pass_rate * 100)}%</span>
                <DualRateBar baseline={item.baseline_pass_rate} current={item.current_pass_rate} ci={item.current_pass_rate_ci95} />
                <span className={`w-9 shrink-0 font-mono text-[11px] ${item.current_pass_rate < item.baseline_pass_rate ? 'text-status-error' : item.current_pass_rate > item.baseline_pass_rate ? 'text-status-success' : 'text-text-tertiary'}`}>
                  {Math.round(item.current_pass_rate * 100)}%
                </span>
              </div>
              <div className="mt-1 pl-11 text-[10px] text-text-tertiary">{item.baseline_trials} → {item.current_trials} 次试跑</div>
            </>
          )
        },
      }),
      diffColumnHelper.display({
        id: 'pvalue',
        header: () => <span className="flex items-center gap-1">p 值 <HelpTip text="单侧双比例 z 检验：假设「没变差」，算出纯属运气出现这么大降幅的概率。p < 0.05 才判显著回归。样本 < 5 时不做检验，显示 —。" /></span>,
        cell: ({ row }) => {
          const item = row.original.item
          const sig = item.significance
          return (
            <>
              <span className={`font-mono text-xs ${sig === 'significant' ? 'font-medium text-status-error' : 'text-text-tertiary'}`}>
                {sig === 'significant' ? `p=${item.regression_p_value}` : sig === 'insufficient-samples' ? '—' : item.regression_p_value.toFixed(3)}
              </span>
              {sig === 'significant' && <div className="text-[10px] text-status-error">p &lt; {0.05}</div>}
            </>
          )
        },
      }),
      diffColumnHelper.display({
        id: 'rules',
        header: '规则 diff',
        cell: ({ row }) => {
          const item = row.original.item
          return item.new_failed_rules?.length ? (
            <span className="font-mono text-[11px] text-status-error">+{item.new_failed_rules.length} 条失败规则</span>
          ) : item.recovered_rules?.length ? (
            <span className="font-mono text-[11px] text-status-success">-{item.recovered_rules.length} 条恢复</span>
          ) : (
            <span className="text-[11px] text-text-tertiary">—</span>
          )
        },
      }),
    ],
    [expanded]
  )
  const table = useTable({ features: diffTableFeatures, columns, data: rows })
  if (rows.length === 0) {
    return <div className="rounded-xl border border-dashed border-border-primary py-12 text-center text-xs text-text-tertiary">该筛选下没有用例</div>
  }
  return (
    <div className="overflow-hidden rounded-xl border border-border-primary">
      <table className="w-full">
        <thead>
          {table.getHeaderGroups().map((group) => (
            <tr key={group.id} className="border-b border-border-primary bg-bg-tertiary/50">
              {group.headers.map((header) => (
                <Th key={header.id}>{header.isPlaceholder ? null : <table.FlexRender header={header} />}</Th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((row) => {
            const { item } = row.original
            const isOpen = expanded === item.case_id
            return (
              <Fragment key={row.id}>
                <tr onClick={() => onToggle(item.case_id)} className="cursor-pointer border-b border-border-secondary last:border-0 hover:bg-bg-hover/50">
                  {row.getAllCells().map((cell) => (
                    <td key={cell.id} className={cell.column.id === 'rates' ? 'w-56 px-3 py-3' : 'px-3 py-3'}>
                      <table.FlexRender cell={cell} />
                    </td>
                  ))}
                </tr>
                {isOpen && (
                  <tr className="bg-bg-tertiary/30">
                    <td colSpan={5} className="px-4 py-3">
                      <DiffDetail
                        item={item}
                        baseReport={tracePair.base}
                        curReport={tracePair.cur}
                        traceLoading={traceLoading}
                        traceError={traceError}
                      />
                    </td>
                  </tr>
                )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

export function DualRateBar({ baseline, current, ci }: { baseline: number; current: number; ci?: [number, number] | null }) {
  const low = ci ? Math.max(0, ci[0]) : 0
  const high = ci ? Math.min(1, ci[1]) : 0
  return (
    <div className="relative h-3 flex-1 overflow-visible rounded-full bg-bg-tertiary">
      <div className={`absolute inset-y-0 left-0 rounded-full ${current < baseline ? 'bg-status-error/60' : 'bg-status-success/70'}`} style={{ width: `${current * 100}%` }} />
      <div className="absolute inset-y-[-3px] w-0.5 bg-text-secondary" style={{ left: `calc(${baseline * 100}% - 1px)` }} title="基线通过率" />
      {ci && (
        <div className="absolute inset-y-[-3px] h-[3px] border-x border-text-tertiary" style={{ left: `${low * 100}%`, width: `${(high - low) * 100}%` }} />
      )}
    </div>
  )
}

export function DiffDetail({
  item,
  baseReport,
  curReport,
  traceLoading,
  traceError,
}: {
  item: CaseComparison
  baseReport: EvalReport | null
  curReport: EvalReport | null
  traceLoading: boolean
  traceError: string
}) {
  const sig = item.significance
  return (
    <div className="space-y-2.5 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={sig === 'significant' ? 'error' : sig === 'insufficient-samples' ? 'warning' : 'default'}>
          {sig === 'significant' ? '统计显著' : sig === 'within-noise' ? '噪声内（不拦门禁）' : sig === 'insufficient-samples' ? '样本不足（未做 z 检验）' : sig}
        </Badge>
        <span className="text-text-tertiary">
          基线 {Math.round(item.baseline_pass_rate * 100)}% ({item.baseline_trials} 次) → 当前 {Math.round(item.current_pass_rate * 100)}% ({item.current_trials} 次)，
          变化 {item.pass_rate_delta >= 0 ? '+' : ''}{(item.pass_rate_delta * 100).toFixed(1)}pp
        </span>
      </div>
      <div className="grid gap-2 sm:grid-cols-3">
        <MiniStat label="回归 p 值" value={sig === 'insufficient-samples' ? '未计算' : String(item.regression_p_value)} hint={sig === 'significant' ? `小于 alpha 0.05，判定为显著回归` : '大于等于 alpha，或样本不足'} />
        <MiniStat label="成本变化" value={`${(item.cost_delta_cny ?? 0) >= 0 ? '+' : ''}¥${(item.cost_delta_cny ?? 0).toFixed(3)}`} hint="该用例两批的成本差" />
        <MiniStat label="耗时变化" value={`${(item.duration_delta_ms ?? 0) >= 0 ? '+' : ''}${((item.duration_delta_ms ?? 0) / 1000).toFixed(1)}s`} hint="平均单试次耗时差" />
      </div>
      {(item.new_failed_rules?.length || item.recovered_rules?.length) ? (
        <div className="rounded-lg border border-border-secondary bg-bg-secondary p-2.5">
          <div className="mb-1.5 flex items-center gap-1 text-[11px] font-medium text-text-secondary">
            逐条规则 diff
            <HelpTip text="new_failed_rules 是「基线没挂、现在挂了」的规则——即使整体通过率没变，也说明这条规则的行为退化了。recovered_rules 相反。" />
          </div>
          <div className="flex flex-wrap gap-1.5">
            {(item.new_failed_rules || []).map((r) => <span key={r} className="rounded border border-status-error/30 bg-status-error/10 px-1.5 py-0.5 font-mono text-[11px] text-status-error">pass → fail · {r}</span>)}
            {(item.recovered_rules || []).map((r) => <span key={r} className="rounded border border-status-success/30 bg-status-success/10 px-1.5 py-0.5 font-mono text-[11px] text-status-success">fail → pass · {r}</span>)}
          </div>
        </div>
      ) : null}
      {sig === 'insufficient-samples' && (
        <div className="flex items-start gap-1.5 rounded-lg border border-status-warning/20 bg-status-warning/5 px-2.5 py-2 text-[11px] text-text-secondary">
          <Info size={12} className="mt-0.5 shrink-0 text-status-warning" />
          两批试跑次数都需 ≥ {5} 才会启用显著性检验。当前退回「数值容差」规则：通过率下降就算回归。要得到可信结论，请用 --trials 10 重跑。
        </div>
      )}
      <TraceCompare
        item={item}
        baseReport={baseReport}
        curReport={curReport}
        loading={traceLoading}
        error={traceError}
      />
    </div>
  )
}

/* ---------------- 逐试次 trace 并排（P2-3） ---------------- */

/** 头尾采样截断：留前 head + 后 tail，中间省略，避免长参数撑爆布局。 */

export function TraceCompare({
  item,
  baseReport,
  curReport,
  loading,
  error,
}: {
  item: CaseComparison
  baseReport: EvalReport | null
  curReport: EvalReport | null
  loading: boolean
  error: string
}) {
  const baseTrials = useMemo(() => trialsFor(baseReport, item.case_id), [baseReport, item.case_id])
  const curTrials = useMemo(() => trialsFor(curReport, item.case_id), [curReport, item.case_id])
  const allNos = useMemo(
    () => Array.from(new Set([...baseTrials, ...curTrials].map((t) => t.trial_no))).sort((a, b) => a - b),
    [baseTrials, curTrials]
  )
  const [picked, setPicked] = useState<number | null>(null)
  // 默认定位到第一个失败试次，省掉用户自己找「哪次红了」
  const defaultNo = useMemo(() => {
    const failed = [...baseTrials, ...curTrials].find(
      (t) => t.status === 'completed' && !t.passed
    )
    return failed?.trial_no ?? allNos[0] ?? null
  }, [baseTrials, curTrials, allNos])
  const activeNo = picked != null && allNos.includes(picked) ? picked : defaultNo
  const hasFailure = (no: number) =>
    [...baseTrials, ...curTrials].some(
      (t) => t.trial_no === no && t.status === 'completed' && !t.passed
    )

  return (
    <div className="rounded-lg border border-border-secondary bg-bg-secondary p-3">
      <div className="mb-2 flex flex-wrap items-center gap-1.5 text-[11px] font-medium text-text-secondary">
        <Layers size={12} /> 逐试次 trace 并排
        <HelpTip text="点阵一个格子代表一次试跑：绿=通过、红=失败、灰=未完成或异常，按 trial_no 上下对齐。点格子可切换下方两列展示的试次，用来对比同一用例在两批里分别调了哪些工具、参数与输出有什么不同。长输出默认折叠，点开看全文。" />
        <span className="ml-auto text-[10px] font-normal text-text-tertiary">
          首次展开按需加载两批报告，之后走缓存
        </span>
      </div>

      {!baseReport || !curReport ? (
        <div className="py-4 text-center text-[11px] text-text-tertiary">
          {error
            ? `明细加载失败：${error}（收起后重新展开可重试）`
            : loading
              ? '正在加载两批完整报告…'
              : '等待报告明细'}
        </div>
      ) : (
        <>
          <div className="space-y-1.5">
            <DotsRow label="基准 ★" trials={baseTrials} activeNo={activeNo} onPick={setPicked} emptyHint="该批不含此用例（可能是新增用例）" />
            <DotsRow label="当前" trials={curTrials} activeNo={activeNo} onPick={setPicked} emptyHint="该批不含此用例（可能已移除）" />
          </div>

          {baseTrials.length !== curTrials.length && (
            <div className="mt-2 text-[10px] text-status-warning">
              两批试跑次数不同（{baseTrials.length} → {curTrials.length}），按 trial_no 对齐，缺的一侧显示占位
            </div>
          )}

          {allNos.length > 1 && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              <span className="text-[10px] text-text-tertiary">查看试次</span>
              {allNos.map((no) => (
                <button
                  key={no}
                  onClick={() => setPicked(no)}
                  className={`flex items-center gap-1 rounded border border-border-primary px-1.5 py-0.5 font-mono text-[10px] ${
                    activeNo === no
                      ? 'bg-accent-soft font-medium text-text-primary'
                      : 'text-text-tertiary hover:text-text-primary'
                  }`}
                >
                  #{no}
                  {hasFailure(no) && (
                    <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: 'var(--status-error)' }} />
                  )}
                </button>
              ))}
            </div>
          )}

          <div className="mt-2.5 grid gap-2 sm:grid-cols-2">
            <ToolColumn title="基准 ★" trial={baseTrials.find((t) => t.trial_no === activeNo)} trialNo={activeNo} />
            <ToolColumn title="当前" trial={curTrials.find((t) => t.trial_no === activeNo)} trialNo={activeNo} />
          </div>
        </>
      )}
    </div>
  )
}

export function DotsRow({
  label,
  trials,
  activeNo,
  onPick,
  emptyHint,
}: {
  label: string
  trials: EvalTrial[]
  activeNo: number | null
  onPick: (no: number) => void
  emptyHint: string
}) {
  const passed = trials.filter((t) => t.passed).length
  return (
    <div className="flex items-center gap-2">
      <span className="w-14 shrink-0 text-[10px] text-text-tertiary">{label}</span>
      <div className="flex min-w-0 flex-wrap items-center gap-1">
        {trials.length === 0 ? (
          <span className="text-[10px] text-text-tertiary">{emptyHint}</span>
        ) : (
          trials.map((t) => (
            <button
              key={t.trial_no}
              onClick={() => onPick(t.trial_no)}
              title={`trial #${t.trial_no} · ${t.status} · ${t.passed ? '通过' : '失败'} · ${(t.duration_ms / 1000).toFixed(1)}s · ${t.tool_calls?.length || 0} 次工具调用`}
              style={{
                backgroundColor: dotColor(t),
                boxShadow: activeNo === t.trial_no ? '0 0 0 2px var(--text-secondary)' : undefined,
              }}
              className="flex h-4 w-4 items-center justify-center rounded-sm font-mono text-[9px] font-medium text-white"
            >
              {t.trial_no}
            </button>
          ))
        )}
      </div>
      {trials.length > 0 && (
        <span className="ml-auto shrink-0 text-[10px] text-text-tertiary">{passed}/{trials.length} 通过</span>
      )}
    </div>
  )
}

export function ToolColumn({ title, trial, trialNo }: { title: string; trial?: EvalTrial; trialNo: number | null }) {
  return (
    <div className="min-w-0 rounded-md border border-border-secondary bg-bg-primary p-2.5">
      <div className="mb-1.5 flex items-center justify-between gap-2 text-[11px]">
        <span className="font-medium text-text-secondary">{title} · trial #{trialNo ?? '—'}</span>
        {trial && trial.status === 'completed' && (
          <span className={trial.passed ? 'text-status-success' : 'text-status-error'}>
            {trial.passed ? '通过' : '失败'}
          </span>
        )}
      </div>
      {!trial ? (
        <div className="py-3 text-center text-[10px] text-text-tertiary">该批没有这次试跑（试次不对齐）</div>
      ) : (
        <>
          <div className="mb-1.5 flex flex-wrap gap-1">
            {(trial.scores || []).map((s, i) => (
              <span
                key={`${s.rule}-${i}`}
                className={`rounded border px-1 py-0.5 font-mono text-[10px] ${
                  s.status === 'pass'
                    ? 'border-status-success/30 bg-status-success/10 text-status-success'
                    : s.status === 'skip'
                      ? 'border-border-primary text-text-tertiary'
                      : 'border-status-error/30 bg-status-error/10 text-status-error'
                }`}
              >
                {s.rule}
              </span>
            ))}
          </div>
          {!trial.tool_calls?.length ? (
            <div className="text-[10px] text-text-tertiary">该试次没有记录工具调用（可能未走到工具阶段）</div>
          ) : (
            <div className="space-y-1">
              {trial.tool_calls.map((c) => <ToolCallRow key={c.step} call={c} />)}
            </div>
          )}
          {trial.final_answer && <LongText label="最终回答" text={trial.final_answer} />}
          {trial.error && <div className="mt-1.5 text-[10px] text-status-error">{trial.error}</div>}
        </>
      )}
    </div>
  )
}

export function ToolCallRow({ call }: { call: EvalToolCall }) {
  const input = call.input ? JSON.stringify(call.input) : ''
  const output = call.output || ''
  const dot = call.ok == null
    ? 'var(--text-tertiary)'
    : call.ok
      ? 'var(--status-success)'
      : 'var(--status-error)'
  return (
    <div className="rounded border border-border-secondary px-2 py-1.5 text-[10px]">
      <div className="flex items-center gap-1.5">
        <span className="h-1.5 w-1.5 shrink-0 rounded-full" style={{ backgroundColor: dot }} />
        <span className="font-mono font-medium">{call.tool}</span>
        {call.duration_ms != null && <span className="text-text-tertiary">{call.duration_ms}ms</span>}
        <span className="ml-auto text-text-tertiary">step {call.step}</span>
      </div>
      {input && (
        <div className="mt-1 truncate font-mono text-text-tertiary" title={input}>
          → {truncateMiddle(input)}
        </div>
      )}
      {output && (
        output.length > 300 ? (
          <details className="mt-1">
            <summary className="cursor-pointer font-mono text-text-tertiary">← 输出 {output.length} 字符（点击展开）</summary>
            <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap font-mono text-text-secondary">{output}</pre>
          </details>
        ) : (
          <pre className="mt-1 max-h-24 overflow-auto whitespace-pre-wrap font-mono text-text-secondary">{output}</pre>
        )
      )}
    </div>
  )
}

export function LongText({ label, text }: { label: string; text: string }) {
  if (text.length <= 240) {
    return (
      <div className="mt-1.5 border-l-2 border-border-primary pl-2 text-[10px] text-text-secondary">
        <span className="text-text-tertiary">{label}：</span>{text}
      </div>
    )
  }
  return (
    <details className="mt-1.5">
      <summary className="cursor-pointer text-[10px] text-text-tertiary">{label} {text.length} 字符（点击展开）</summary>
      <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap text-[10px] text-text-secondary">{text}</pre>
    </details>
  )
}

export function MiniStat({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <div className="rounded-lg border border-border-secondary bg-bg-secondary px-2.5 py-2">
      <div className="flex items-center gap-1 text-[10px] text-text-tertiary">{label}<HelpTip text={hint} /></div>
      <div className="mt-0.5 font-mono text-[13px] font-medium">{value}</div>
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* 运行弹窗与运行状态                                                   */
/* ------------------------------------------------------------------ */
