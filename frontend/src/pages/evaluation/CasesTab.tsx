import { Fragment, useMemo, useState } from 'react'
import {
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Info,
  Layers,
  ListChecks,
  Play,
  Search,
  X,
} from 'lucide-react'
import Badge from '../../components/Badge'
import Button from '../../components/Button'
import type {
  EvalCase,
  EvalCaseCatalog,
  EvalMetricPoint,
} from '../../types/eval'
import { CATEGORY_LABELS, CATEGORY_HINTS, formatBatchStamp, wilsonCI, HelpTip, severityVariant, Th } from './shared'
import { RateBar } from './ExperimentsTab'
import { Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip } from 'recharts'

export function CasesTab({
  catalog,
  error,
  onReload,
  onRunSelected,
  onValidate,
}: {
  catalog: EvalCaseCatalog | null
  error: string
  onReload: () => void
  onRunSelected: (ids: string[]) => void
  onValidate: () => void
}) {
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('')
  const [checked, setChecked] = useState<Set<string>>(new Set())
  const [expanded, setExpanded] = useState('')

  const cases = catalog?.cases || []
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return cases.filter((c) => {
      if (category && c.category !== category) return false
      if (!q) return true
      return (
        c.id.toLowerCase().includes(q) ||
        c.topic.toLowerCase().includes(q) ||
        c.prompt.toLowerCase().includes(q) ||
        c.tags.some((t) => t.toLowerCase().includes(q)) ||
        c.fixture.toLowerCase().includes(q)
      )
    })
  }, [cases, query, category])

  const allFilteredIds = filtered.filter((c) => !c.is_example).map((c) => c.id)
  const allChecked = allFilteredIds.length > 0 && allFilteredIds.every((id) => checked.has(id))

  const toggle = (id: string) => {
    setChecked((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const toggleAll = () => {
    setChecked((prev) => {
      const next = new Set(prev)
      if (allChecked) allFilteredIds.forEach((id) => next.delete(id))
      else allFilteredIds.forEach((id) => next.add(id))
      return next
    })
  }

  const grouped = useMemo(() => {
    const map = new Map<string, EvalCase[]>()
    for (const c of filtered) {
      const list = map.get(c.category) || []
      list.push(c)
      map.set(c.category, list)
    }
    return [...map.entries()].sort((a, b) => a[0].localeCompare(b[0]))
  }, [filtered])

  if (error && !catalog) {
    return (
      <div className="rounded-xl border border-status-error/30 bg-status-error/5 p-6 text-center text-sm text-status-error">
        {error}
        <div className="mt-3"><Button variant="secondary" onClick={onReload}>重试</Button></div>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-border-primary bg-bg-secondary p-4">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[220px] flex-1">
            <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-text-tertiary" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索用例 ID / 主题 / 断言 / fixture"
              className="h-9 w-full rounded-lg border border-border-primary bg-bg-primary pl-8 pr-3 text-[13px] text-text-primary placeholder:text-text-tertiary"
            />
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              onClick={() => setCategory('')}
              className={`rounded-lg border px-2.5 py-1.5 text-xs ${!category ? 'border-border-primary bg-accent-soft font-medium' : 'border-border-primary text-text-secondary'}`}
            >
              全部 {cases.length}
            </button>
            {(catalog?.categories || []).map((cat) => (
              <button
                key={cat}
                onClick={() => setCategory(cat)}
                title={CATEGORY_HINTS[cat]}
                className={`rounded-lg border px-2.5 py-1.5 text-xs ${category === cat ? 'border-border-primary bg-accent-soft font-medium' : 'border-border-primary text-text-secondary'}`}
              >
                {cat} {cases.filter((c) => c.category === cat).length}
              </button>
            ))}
          </div>
        </div>
        {category && (
          <div className="mt-2.5 flex items-start gap-1.5 text-[11px] text-text-tertiary">
            <Info size={12} className="mt-0.5 shrink-0" />
            {CATEGORY_HINTS[category]}
          </div>
        )}
        <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-border-secondary pt-3">
          <Button variant="secondary" size="sm" onClick={toggleAll} disabled={!filtered.length}>
            {allChecked ? <Check size={12} /> : <Layers size={12} />}
            {allChecked ? '取消全选' : '全选当前'}
          </Button>
          <span className="text-xs text-text-tertiary">
            已选 <span className="font-medium text-text-primary">{checked.size}</span> / {cases.length}
          </span>
          <div className="ml-auto flex items-center gap-2">
            <Button variant="ghost" size="sm" onClick={onValidate}>
              <CheckCircle2 size={12} />
              仅校验用例（免费）
            </Button>
            <Button
              variant="primary"
              size="sm"
              disabled={checked.size === 0}
              onClick={() => onRunSelected([...checked])}
            >
              <Play size={12} />
              运行所选 {checked.size > 0 ? `(${checked.size})` : ''}
            </Button>
          </div>
        </div>
      </div>

      {catalog?.errors?.length ? (
        <div className="rounded-lg border border-status-warning/30 bg-status-warning/5 px-3 py-2 text-xs text-status-warning">
          用例校验告警：{catalog.errors.join('；')}
        </div>
      ) : null}

      {grouped.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border-primary py-16 text-center text-sm text-text-secondary">
          没有匹配的用例
        </div>
      ) : (
        grouped.map(([cat, list]) => (
          <div key={cat} className="overflow-hidden rounded-xl border border-border-primary">
            <div className="flex items-center gap-2 border-b border-border-primary bg-bg-tertiary/50 px-4 py-2.5">
              <span className="font-mono text-xs font-medium text-text-secondary">{CATEGORY_LABELS[cat] || cat}</span>
              <HelpTip text={CATEGORY_HINTS[cat] || '评估用例类别'} />
              <span className="text-[11px] text-text-tertiary">{list.length} 个用例</span>
            </div>
            <table className="w-full">
              <thead>
                <tr className="border-b border-border-secondary bg-bg-tertiary/30">
                  <Th className="w-8"></Th>
                  <Th>用例</Th>
                  <Th>严重度</Th>
                  <Th>断言</Th>
                  <Th>上次通过率</Th>
                  <Th>Fixture</Th>
                </tr>
              </thead>
              <tbody>
                {list.map((c) => {
                  const isOpen = expanded === c.id
                  return (
                    <Fragment key={c.id}>
                      <tr className="cursor-pointer border-b border-border-secondary last:border-0 hover:bg-bg-hover/50" onClick={() => toggle(c.id)}>
                        <td className="px-4 py-2.5" onClick={(e) => e.stopPropagation()}>
                          <input
                            type="checkbox"
                            checked={checked.has(c.id)}
                            onChange={() => toggle(c.id)}
                            className="h-3.5 w-3.5 cursor-pointer accent-accent-primary"
                          />
                        </td>
                        <td className="px-2 py-2.5">
                          <div className="flex items-center gap-1.5">
                            {isOpen ? <ChevronDown size={13} className="text-text-tertiary" /> : <ChevronRight size={13} className="text-text-tertiary" />}
                            <span className="font-mono text-xs font-medium">{c.id}</span>
                            {c.has_judge && <Badge variant="info">Judge</Badge>}
                            {c.is_example && <Badge variant="warning">教学示例</Badge>}
                          </div>
                          <div className="mt-0.5 pl-5 text-[11px] text-text-tertiary">{c.topic || '—'}</div>
                        </td>
                        <td className="px-3 py-2.5"><Badge variant={severityVariant(c.severity)}>{c.severity}</Badge></td>
                        <td className="px-3 py-2.5">
                          <span className="flex items-center gap-1 text-xs text-text-secondary"><ListChecks size={12} />{c.expect_count}</span>
                        </td>
                        <td className="w-44 px-3 py-2.5">
                          {c.last_pass_rate == null ? (
                            <span className="text-[11px] text-text-tertiary">未跑过</span>
                          ) : (
                            <div className="flex items-center gap-2">
                              <RateBar passed={Math.round(c.last_pass_rate * c.last_trials)} total={c.last_trials} ci={wilsonCI(Math.round(c.last_pass_rate * c.last_trials), c.last_trials)} />
                              <span className="w-9 shrink-0 text-right text-xs text-text-secondary">{Math.round(c.last_pass_rate * 100)}%</span>
                            </div>
                          )}
                        </td>
                        <td className="px-3 py-2.5 font-mono text-[11px] text-text-tertiary">{c.fixture || '—'}</td>
                      </tr>
                      {isOpen && (
                        <tr className="bg-bg-tertiary/30">
                          <td colSpan={6} className="px-4 py-3">
                            <CaseDefinitionCard item={c} onToggleDetail={() => setExpanded('')} />
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        ))
      )}
      <div className="flex items-center gap-1.5 text-[11px] text-text-tertiary">
        <BookOpen size={12} />
        用例定义来自 <code className="font-mono">eval/cases/*.yaml</code>，此页只读。YAML 是唯一真源，改用例请直接改文件后点「仅校验用例」。
      </div>
    </div>
  )
}

export function CaseDefinitionCard({ item, onToggleDetail }: { item: EvalCase; onToggleDetail: () => void }) {
  return (
    <div className="space-y-2.5 text-xs">
      <div className="flex items-start justify-between gap-3">
        <div className="text-text-secondary">
          <span className="font-medium text-text-primary">Prompt：</span>{item.prompt}
        </div>
        <button onClick={onToggleDetail} className="shrink-0 text-text-tertiary hover:text-text-primary"><X size={13} /></button>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-text-tertiary">断言规则：</span>
        {item.expect_rules.map((r, i) => (
          <span key={`${r}-${i}`} className="rounded border border-border-primary bg-bg-secondary px-1.5 py-0.5 font-mono text-[11px] text-text-secondary">{r}</span>
        ))}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-text-tertiary">
        <span>审批策略：<code className="font-mono">{item.approvals}</code></span>
        <span>超时 {item.timeout_seconds}s</span>
        <span>最大 {item.max_turns} 轮</span>
        <span>来源 <code className="font-mono">{item.source}</code></span>
        {item.tags.length > 0 && <span>tags: {item.tags.join('、')}</span>}
      </div>
      {item.notes && <div className="rounded-md border border-border-secondary bg-bg-secondary px-2.5 py-1.5 text-[11px] text-text-secondary">设计意图：{item.notes}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* 通过率趋势 sparkline（recharts）                                    */
/* ------------------------------------------------------------------ */

/** 颜色全部走 CSS 变量，明暗主题自动适配。 */
export function Sparkline({
  points,
  highlightId,
  baselineId,
}: {
  points: EvalMetricPoint[]
  highlightId?: string
  baselineId?: string
}) {
  if (points.length < 2) return null
  const data = points.map((p) => ({
    batch_id: p.batch_id,
    passRate: Math.min(Math.max(p.pass_rate, 0), 1),
    label: p.label || `${formatBatchStamp(p.started_at)} · ${p.cases} 用例`,
    cases: p.cases,
    trials: p.trials,
  }))
  return (
    <div role="img" aria-label="各批次通过率趋势" className="block h-9 w-full">
      <ResponsiveContainer width="100%" height={36}>
        <LineChart data={data} margin={{ top: 6, right: 5, bottom: 6, left: 5 }}>
          <ReferenceLine y={1} stroke="var(--border-primary)" strokeDasharray="2 3" />
          <Line
            type="linear"
            dataKey="passRate"
            stroke="var(--text-secondary)"
            strokeWidth={1.5}
            isAnimationActive={false}
            dot={(props: any) => {
              const { cx, cy, index } = props
              const p = points[index]
              const isBaseline = p?.batch_id === baselineId
              const isCurrent = p?.batch_id === highlightId
              const color = isBaseline
                ? 'var(--status-warning)'
                : isCurrent
                  ? 'var(--status-info)'
                  : 'var(--text-tertiary)'
              const r = isBaseline || isCurrent ? 3.2 : 1.8
              return (
                <g key={p?.batch_id ?? index}>
                  {(isBaseline || isCurrent) && (
                    <circle cx={cx} cy={cy} r={5.5} fill="none" stroke={color} strokeWidth="1" opacity="0.65" />
                  )}
                  <circle cx={cx} cy={cy} r={r} fill={color} stroke="var(--bg-secondary)" strokeWidth="1" />
                </g>
              )
            }}
            activeDot={false}
          />
          <Tooltip
            content={({ payload }) => {
              const p = payload?.[0]?.payload as (typeof data)[number] | undefined
              if (!p) return null
              const isBaseline = p.batch_id === baselineId
              const isCurrent = p.batch_id === highlightId
              return (
                <div className="rounded border border-border-primary bg-bg-secondary px-2 py-1 text-[11px] text-text-secondary shadow-sm">
                  {`${p.label} · ${Math.round(p.passRate * 100)}% · ${p.cases} 用例 / ${p.trials} 试跑${isBaseline ? ' · 基准 ★' : ''}${isCurrent ? ' · 当前选中' : ''}`}
                </div>
              )
            }}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* 实验 Experiments                                                    */
/* ------------------------------------------------------------------ */
