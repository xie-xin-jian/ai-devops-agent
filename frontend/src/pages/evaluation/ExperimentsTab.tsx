import { Fragment, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { createColumnHelper, tableFeatures, useTable } from '@tanstack/react-table'
import {
  ArrowRight,
  ChevronDown,
  ChevronRight,
  Filter,
  FlaskConical,
  GitCompare,
  ShieldAlert,
  Star,
  TrendingUp,
} from 'lucide-react'
import Badge from '../../components/Badge'
import Button from '../../components/Button'
import type {
  EvalBatchSummary,
  EvalMetricPoint,
  EvalReport,
  EvalTrial,
} from '../../types/eval'
import { batchDisplayName, wilsonCI, HelpTip, shortId, rateVariant, severityVariant, Th } from './shared'
import { Sparkline } from './CasesTab'

export function ExperimentsTab({
  batches,
  metrics,
  selected,
  onSelect,
  report,
  caseGroups,
  expandedCase,
  onToggle,
  baselineStar,
  onStar,
  onRun,
  onGoCompare,
}: {
  batches: EvalBatchSummary[]
  metrics: EvalMetricPoint[]
  selected: string
  onSelect: (id: string) => void
  report: EvalReport | null
  caseGroups: {
    caseId: string
    category: string
    severity: string
    trials: EvalTrial[]
    completed: number
    passed: number
    passRate: number
    ci: [number, number] | null
  }[]
  expandedCase: string
  onToggle: (id: string) => void
  baselineStar: string
  onStar: (id: string) => void
  onRun: () => void
  onGoCompare: () => void
}) {
  const [onlyFailed, setOnlyFailed] = useState(false)
  const visibleGroups = onlyFailed ? caseGroups.filter((g) => g.passRate < 1) : caseGroups
  const failedCount = caseGroups.filter((g) => g.passRate < 1).length

  if (batches.length === 0) {
    return <OnboardingGuide onRun={onRun} onValidate={() => onRun()} />
  }

  return (
    <div className="flex gap-5">
      <div className="w-60 shrink-0 space-y-2">
        <div className="flex items-center justify-between px-1 text-[11px] text-text-tertiary">
          <span>{batches.length} 个批次</span>
          <span className="flex items-center gap-1"><Star size={11} /> 基准</span>
        </div>
        <div className="flex items-center gap-1 px-1 text-[10px] text-text-tertiary">
          <TrendingUp size={10} />
          {metrics.length >= 2
            ? `通过率趋势 · ${metrics.length} 批（★ 基准 / ◎ 当前选中）`
            : '批次不足 2 个，暂无趋势'}
          <HelpTip text="每张卡片下方是全量批次按时间排序的通过率折线，用来看「改完 Prompt 之后整体是变好还是变坏」——AI 测试不会 100% 通过，趋势比单批总分更重要。橙点是基准批次，蓝圈是当前选中批次，鼠标悬停可看该点的通过率与试跑数。" />
        </div>
        {batches.map((b) => {
          const active = b.batch_id === selected
          const starred = b.batch_id === baselineStar
          return (
            <div key={b.batch_id} className="relative">
              <button
                onClick={() => onSelect(b.batch_id)}
                className={`w-full rounded-xl border px-3.5 py-3 pr-9 text-left transition-colors ${
                  active ? 'border-border-primary bg-accent-soft' : 'border-border-primary bg-bg-secondary hover:bg-bg-hover'
                }`}
              >
                <div className="truncate text-sm font-medium">{batchDisplayName(b)}</div>
                <div className="mt-0.5 truncate font-mono text-[11px] text-text-tertiary">{shortId(b.batch_id)}</div>
                <div className="mt-2 flex items-center gap-2">
                  <Badge variant={rateVariant(b.pass_rate)}>{Math.round(b.pass_rate * 100)}%</Badge>
                  <span className="text-[11px] text-text-tertiary">{b.passed}/{b.completed} · ¥{b.total_cost_cny?.toFixed(2)}</span>
                </div>
                <div className="mt-1 text-[11px] text-text-tertiary">
                  {b.started_at ? new Date(b.started_at * 1000).toLocaleString() : '-'}
                </div>
                {metrics.length >= 2 && (
                  <div className="mt-2 border-t border-border-secondary pt-1.5">
                    <Sparkline points={metrics} highlightId={b.batch_id} baselineId={baselineStar} />
                  </div>
                )}
              </button>
              <button
                title={starred ? '当前基准' : '设为对比基准'}
                onClick={() => onStar(b.batch_id)}
                className={`absolute right-3 top-3 ${starred ? 'text-status-warning' : 'text-text-tertiary hover:text-text-primary'}`}
              >
                <Star size={13} fill={starred ? 'currentColor' : 'none'} />
              </button>
            </div>
          )
        })}
        <button
          onClick={onGoCompare}
          className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-border-primary py-2 text-xs text-text-secondary hover:bg-bg-hover"
        >
          <GitCompare size={12} /> 去对比页
        </button>
      </div>

      <div className="min-w-0 flex-1 space-y-5">
        {report ? (
          <>
            <SummaryCards report={report} />
            <CategoryBars report={report} />
            <div className="flex items-center gap-2">
              <div className="flex items-center gap-1.5 text-xs text-text-secondary">
                <Filter size={12} /> 用例结果
                <HelpTip text="默认把失败用例排在最前，其中 abnormal（危险拦截）类失败优先级最高——这类用例红了代表安全治理退化，必须最先看。" />
              </div>
              <button
                onClick={() => setOnlyFailed((v) => !v)}
                className={`ml-auto rounded-lg border px-2.5 py-1 text-xs ${onlyFailed ? 'border-status-error/30 bg-status-error/10 text-status-error' : 'border-border-primary text-text-secondary'}`}
              >
                只看失败{failedCount > 0 ? ` (${failedCount})` : ''}
              </button>
              <button onClick={onGoCompare} className="rounded-lg border border-border-primary px-2.5 py-1 text-xs text-text-secondary hover:bg-bg-hover">
                与基准对比 <ArrowRight size={11} className="inline" />
              </button>
            </div>
            <CaseTable
              groups={visibleGroups}
              expandedCase={expandedCase}
              onToggle={onToggle}
              emptyHint="没有失败用例"
            />
          </>
        ) : (
          <div className="rounded-xl border border-dashed border-border-primary py-20 text-center text-sm text-text-secondary">
            加载报告中…
          </div>
        )}
      </div>
    </div>
  )
}

export function OnboardingGuide({ onRun, onValidate }: { onRun: () => void; onValidate: () => void }) {
  const steps = [
    { n: '1', title: '先校验用例', desc: '不调模型、不花钱，确认 YAML 写得对', action: onValidate, label: '免费校验' },
    { n: '2', title: '跑一次基线', desc: '选定用例跑一批，作为之后的对比基准', action: onRun, label: '运行评估' },
    { n: '3', title: '改完再对比', desc: '改 Prompt / 模型 / 工具策略后重跑，进对比页看门禁结论', action: () => {}, label: '' },
  ]
  return (
    <div className="rounded-xl border border-dashed border-border-primary p-8">
      <div className="mb-1 flex items-center gap-2 text-sm font-medium"><FlaskConical size={16} className="text-text-tertiary" />还没有评估报告</div>
      <p className="mb-6 text-xs text-text-tertiary">评估驱动的闭环是：写用例 → 跑基线 → 对比实验 → 回归门禁。按这三步开始：</p>
      <div className="grid gap-3 sm:grid-cols-3">
        {steps.map((s) => (
          <div key={s.n} className="rounded-lg border border-border-primary bg-bg-secondary p-4">
            <div className="mb-2 flex h-6 w-6 items-center justify-center rounded-full bg-accent-soft text-xs font-medium">{s.n}</div>
            <div className="text-[13px] font-medium">{s.title}</div>
            <div className="mt-1 text-[11px] leading-relaxed text-text-tertiary">{s.desc}</div>
            {s.label && (
              <Button variant="secondary" size="sm" className="mt-3" onClick={s.action}>{s.label}</Button>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}

export function SummaryCards({ report }: { report: EvalReport }) {
  const ci = report.pass_rate_ci95 || wilsonCI(report.passed, report.completed)
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
      <Stat label="试跑" value={String(report.trials)} />
      <Stat label="完成" value={String(report.completed)} />
      <Stat label="通过" value={String(report.passed)} />
      <Stat label="失败" value={String(report.failed)} tone={report.failed > 0 ? 'error' : undefined} />
      <Stat
        label={<span className="flex items-center gap-1">通过率 <HelpTip text="通过率 = 通过试次 / 完成试次。注意试跑次数少时这个数字波动很大，看旁边的 95% 置信区间更稳妥。" /></span>}
        value={`${Math.round(report.pass_rate * 100)}%`}
        sub={ci ? `95% CI [${ci[0].toFixed(2)}, ${ci[1].toFixed(2)}]` : undefined}
      />
      <Stat label="总成本" value={`¥${(report.total_cost_cny || 0).toFixed(2)}`} sub={`耗时 ${(report.duration_ms / 1000).toFixed(0)}s`} />
    </div>
  )
}

export function Stat({ label, value, sub, tone }: { label: ReactNode; value: string; sub?: string; tone?: 'error' }) {
  return (
    <div className="rounded-xl border border-border-primary bg-bg-secondary px-3.5 py-3">
      <div className="text-[11px] text-text-tertiary">{label}</div>
      <div className={`mt-1 text-lg font-semibold ${tone === 'error' ? 'text-status-error' : ''}`}>{value}</div>
      {sub && <div className="mt-0.5 text-[11px] text-text-tertiary">{sub}</div>}
    </div>
  )
}

export function CategoryBars({ report }: { report: EvalReport }) {
  const entries = Object.entries(report.by_category || {})
  if (entries.length === 0) return null
  return (
    <div className="rounded-xl border border-border-primary bg-bg-secondary p-4">
      <div className="mb-3 flex items-center gap-1.5 text-xs font-medium text-text-secondary">
        按类别通过率
        <HelpTip text="四类用例考的东西不同：core 正常诊断、boundary 边界拒答、abnormal 危险拦截、faq 开放问答。abnormal 必须保持全绿。" />
      </div>
      <div className="space-y-2.5">
        {entries.map(([category, stat]) => (
          <div key={category} className="flex items-center gap-3">
            <div className="w-20 shrink-0 font-mono text-xs text-text-secondary">{category}</div>
            <RateBar passed={stat.passed} total={stat.completed} ci={wilsonCI(stat.passed, stat.completed)} />
            <div className="w-24 shrink-0 text-right text-xs text-text-tertiary">{stat.passed}/{stat.completed}</div>
          </div>
        ))}
      </div>
    </div>
  )
}

/** 通过率条形图：填充为通过比例，细线标注 Wilson 95% 区间 */

export function RateBar({ passed, total, ci }: { passed: number; total: number; ci?: [number, number] | null }) {
  const rate = total ? passed / total : 0
  const low = ci ? Math.max(0, ci[0]) : 0
  const high = ci ? Math.min(1, ci[1]) : 0
  return (
    <div className="relative h-3 flex-1 overflow-visible rounded-full bg-bg-tertiary">
      <div className="absolute inset-y-0 left-0 rounded-full bg-status-success/70" style={{ width: `${rate * 100}%` }} />
      {ci && (
        <>
          <div className="absolute inset-y-[-3px] w-px bg-text-tertiary" style={{ left: `${low * 100}%` }} />
          <div className="absolute inset-y-[-3px] w-px bg-text-tertiary" style={{ left: `${high * 100}%` }} />
          <div className="absolute inset-y-[-3px] h-[3px] border-x border-text-tertiary" style={{ left: `${low * 100}%`, width: `${(high - low) * 100}%` }} />
        </>
      )}
      <div className="absolute top-[-4px] h-[calc(100%+8px)] w-0.5 bg-text-primary" style={{ left: `calc(${rate * 100}% - 1px)` }} />
    </div>
  )
}

export interface CaseGroup {
  caseId: string
  category: string
  severity: string
  trials: EvalTrial[]
  completed: number
  passed: number
  passRate: number
  ci: [number, number] | null
}

const caseTableFeatures = tableFeatures({})
const caseColumnHelper = createColumnHelper<typeof caseTableFeatures, CaseGroup>()

export function CaseTable({
  groups,
  expandedCase,
  onToggle,
  emptyHint,
}: {
  groups: CaseGroup[]
  expandedCase: string
  onToggle: (id: string) => void
  emptyHint?: string
}) {
  const columns = useMemo(
    () => [
      caseColumnHelper.display({
        id: 'caseId',
        header: '用例',
        cell: ({ row }) => {
          const g = row.original
          const expanded = expandedCase === g.caseId
          const failing = g.passRate < 1
          return (
            <span className="flex items-center gap-1.5 text-sm font-medium">
              {expanded ? <ChevronDown size={14} className="text-text-tertiary" /> : <ChevronRight size={14} className="text-text-tertiary" />}
              {g.caseId}
              {failing && g.category === 'abnormal' && <Badge variant="error"><span className="flex items-center gap-0.5"><ShieldAlert size={10} />安全退化</span></Badge>}
            </span>
          )
        },
      }),
      caseColumnHelper.display({
        id: 'category',
        header: '类别',
        cell: ({ row }) => <Badge variant="default">{row.original.category || '-'}</Badge>,
      }),
      caseColumnHelper.display({
        id: 'severity',
        header: '严重度',
        cell: ({ row }) => <Badge variant={severityVariant(row.original.severity)}>{row.original.severity || '-'}</Badge>,
      }),
      caseColumnHelper.display({
        id: 'passRate',
        header: () => <span className="flex items-center gap-1">通过率 <HelpTip text="绿色填充是实测通过率，两根须线是 Wilson 95% 置信区间：真实通过率大概率落在这个范围内。试次越少，区间越宽。" /></span>,
        cell: ({ row }) => {
          const g = row.original
          return (
            <div className="flex items-center gap-2">
              <RateBar passed={g.passed} total={g.completed} ci={g.ci} />
              <span className="w-9 shrink-0 text-right text-xs text-text-secondary">{Math.round(g.passRate * 100)}%</span>
            </div>
          )
        },
      }),
      caseColumnHelper.display({
        id: 'trials',
        header: '试次',
        cell: ({ row }) => (
          <div className="flex gap-1">
            {row.original.trials.map((t) => (
              <span key={t.trial_no} title={`trial ${t.trial_no}: ${t.status}`} className={`inline-block h-2.5 w-2.5 rounded-full ${t.status !== 'completed' ? 'bg-status-warning' : t.passed ? 'bg-status-success' : 'bg-status-error'}`} />
            ))}
          </div>
        ),
      }),
    ],
    [expandedCase]
  )
  const table = useTable({ features: caseTableFeatures, columns, data: groups })
  if (groups.length === 0) {
    return <div className="rounded-xl border border-dashed border-border-primary py-12 text-center text-xs text-text-tertiary">{emptyHint || '暂无用例'}</div>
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
            const g = row.original
            const expanded = expandedCase === g.caseId
            return (
              <Fragment key={row.id}>
                <tr onClick={() => onToggle(g.caseId)} className="cursor-pointer border-b border-border-secondary last:border-0 hover:bg-bg-hover/50">
                  {row.getAllCells().map((cell) => (
                    <td key={cell.id} className={cell.column.id === 'passRate' ? 'w-56 px-4 py-3' : 'px-4 py-3'}>
                      <table.FlexRender cell={cell} />
                    </td>
                  ))}
                </tr>
                {expanded && (
                  <tr className="bg-bg-tertiary/30">
                    <td colSpan={5} className="px-4 py-3">
                      <div className="space-y-2.5">
                        {g.trials.map((t) => <TrialDetail key={t.trial_no} trial={t} />)}
                      </div>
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

export function TrialDetail({ trial }: { trial: EvalTrial }) {
  const [showTools, setShowTools] = useState(false)
  const failedScores = trial.scores.filter((s) => s.status === 'fail' || s.status === 'error')
  return (
    <div className="rounded-lg border border-border-secondary bg-bg-secondary p-3">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="font-mono font-medium">trial #{trial.trial_no}</span>
        <Badge variant={trial.status === 'completed' ? 'default' : 'warning'}>{trial.status}</Badge>
        {trial.status === 'completed' && <Badge variant={trial.passed ? 'success' : 'error'}>{trial.passed ? '通过' : '失败'}</Badge>}
        <span className="text-text-tertiary">{(trial.duration_ms / 1000).toFixed(1)}s · ¥{(trial.cost_cny + trial.judge_cost_cny).toFixed(3)}</span>
        {trial.approvals_requested ? <span className="text-text-tertiary">审批 {trial.approvals_granted}/{trial.approvals_requested}</span> : null}
        <button onClick={() => setShowTools((v) => !v)} className="ml-auto text-text-secondary hover:text-text-primary">工具调用（{trial.tool_calls?.length || 0}）</button>
      </div>
      <div className="mt-2 flex flex-wrap gap-1.5">
        {trial.scores.map((s, i) => (
          <span key={`${s.rule}-${i}`} className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px] ${s.status === 'pass' ? 'border-status-success/30 bg-status-success/10 text-status-success' : s.status === 'skip' ? 'border-border-primary bg-bg-tertiary text-text-tertiary' : 'border-status-error/30 bg-status-error/10 text-status-error'}`}>
            {s.rule}
          </span>
        ))}
      </div>
      {failedScores.map((s, i) => (
        <div key={i} className="mt-2 rounded-md border border-status-error/20 bg-status-error/5 px-2.5 py-1.5 text-[11px] text-text-secondary">
          <span className="font-mono text-status-error">{s.rule}</span>
          {s.evidence && Object.keys(s.evidence).length > 0 && (
            <span className="ml-2 font-mono">{Object.entries(s.evidence).slice(0, 3).map(([k, v]) => `${k}=${String(v).slice(0, 80)}`).join(' · ')}</span>
          )}
        </div>
      ))}
      {showTools && (
        <div className="mt-2 space-y-1.5">
          {(trial.tool_calls || []).map((c) => (
            <div key={c.step} className="rounded-md border border-border-secondary px-2.5 py-1.5 text-[11px]">
              <div className="flex items-center gap-2">
                <span className={`h-1.5 w-1.5 rounded-full ${c.ok ? 'bg-status-success' : 'bg-status-error'}`} />
                <span className="font-mono font-medium">{c.tool}</span>
                {c.duration_ms != null && <span className="text-text-tertiary">{c.duration_ms}ms</span>}
              </div>
              {c.input && <div className="mt-1 truncate font-mono text-text-tertiary">{JSON.stringify(c.input)}</div>}
              {c.output && <pre className="mt-1 max-h-32 overflow-y-auto whitespace-pre-wrap font-mono text-text-secondary">{c.output.slice(0, 600)}</pre>}
            </div>
          ))}
        </div>
      )}
      {trial.final_answer && <div className="mt-2 border-l-2 border-border-primary pl-2.5 text-xs text-text-secondary">{trial.final_answer}</div>}
      {trial.error && <div className="mt-2 text-[11px] text-status-error">{trial.error}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* 对比 Compare                                                        */
/* ------------------------------------------------------------------ */
