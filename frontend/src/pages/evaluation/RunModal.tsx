import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  BarChart3,
  ChevronDown,
  ChevronUp,
  Clock,
  Info,
  Search,
  SlidersHorizontal,
} from 'lucide-react'
import type { EvalRunPayload } from '../../api'
import Badge from '../../components/Badge'
import Button from '../../components/Button'
import Modal from '../../components/Modal'
import { Input } from '../../components/Input'
import type {
  EvalBatchSummary,
  EvalCaseCatalog,
  EvalRunStatus,
} from '../../types/eval'
import { CATEGORY_HINTS, HelpTip } from './shared'

export type RunScope = 'all' | 'category' | 'cases'

export function RunModal({
  open,
  onClose,
  onSubmit,
  error,
  catalog,
  prefill,
  batches,
}: {
  open: boolean
  onClose: () => void
  onSubmit: (payload: EvalRunPayload) => Promise<void>
  error: string
  catalog: EvalCaseCatalog | null
  prefill: { cases: string[]; trials?: number; validateOnly?: boolean } | null
  batches: EvalBatchSummary[]
}) {
  const [validateOnly, setValidateOnly] = useState(false)
  const [scope, setScope] = useState<RunScope>('all')
  const [checked, setChecked] = useState<Set<string>>(new Set())
  const [pickedCategory, setPickedCategory] = useState('')
  const [caseQuery, setCaseQuery] = useState('')
  const [categoriesText, setCategoriesText] = useState('')
  const [trials, setTrials] = useState(3)
  const [parallel, setParallel] = useState(1)
  const [judge, setJudge] = useState(false)
  const [includeExamples, setIncludeExamples] = useState(false)
  const [stopOnFailure, setStopOnFailure] = useState(false)
  const [label, setLabel] = useState('')
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [submitting, setSubmitting] = useState(false)

  // 每次打开时按 prefill 重置，避免残留上一次的选择
  useEffect(() => {
    if (!open) return
    const ids = prefill?.cases || []
    setValidateOnly(prefill?.validateOnly ?? false)
    setScope(ids.length ? 'cases' : 'all')
    setChecked(new Set(ids))
    setPickedCategory('')
    setCaseQuery('')
    setCategoriesText('')
    setTrials(prefill?.trials ?? 3)
    setParallel(1)
    setJudge(false)
    setIncludeExamples(false)
    setStopOnFailure(false)
    setLabel('')
    setShowAdvanced(false)
  }, [open, prefill])

  const cases = catalog?.cases || []
  const effectiveCases = useMemo(
    () => cases.filter((c) => includeExamples || !c.is_example),
    [cases, includeExamples],
  )
  const filtered = useMemo(() => {
    const q = caseQuery.trim().toLowerCase()
    return effectiveCases.filter((c) => !q || c.id.toLowerCase().includes(q) || c.topic.toLowerCase().includes(q))
  }, [effectiveCases, caseQuery])
  const scopeCases = useMemo(() => {
    if (scope === 'category') return pickedCategory ? effectiveCases.filter((c) => c.category === pickedCategory) : []
    if (scope === 'cases') return effectiveCases.filter((c) => checked.has(c.id))
    return effectiveCases
  }, [scope, pickedCategory, checked, effectiveCases])
  const selectedCount = scopeCases.length
  const judgeCaseCount = scopeCases.filter((c) => c.has_judge).length
  const exampleCount = cases.filter((c) => c.is_example).length
  const plannedTrials = selectedCount * Math.max(1, trials)
  const recent = batches[0]
  const unitCost = recent && recent.completed ? recent.total_cost_cny / recent.completed : 0
  const estimate = unitCost * plannedTrials

  const toggle = (id: string) => {
    setChecked((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const submit = async () => {
    setSubmitting(true)
    try {
      const payload: EvalRunPayload = {
        validate_only: validateOnly,
        cases: scope === 'cases' ? [...checked] : [],
        categories: scope === 'category' && pickedCategory ? [pickedCategory] : splitList(categoriesText),
        trials,
        parallel,
        judge,
        include_examples: includeExamples,
        stop_on_failure: stopOnFailure,
        label: label.trim(),
      }
      await onSubmit(payload)
    } finally {
      setSubmitting(false)
    }
  }

  const canSubmit = !submitting && (validateOnly || selectedCount > 0)

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="运行评估"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={submitting}>取消</Button>
          <Button variant="primary" onClick={submit} disabled={!canSubmit}>
            {submitting ? '启动中…' : validateOnly ? '校验（免费）' : '启动（将调模型 API）'}
          </Button>
        </>
      }
    >
      <div className="max-h-[68vh] space-y-3 overflow-y-auto pr-1">
        <div>
          <div className="mb-1.5 text-xs text-text-secondary">模式</div>
          <div className="flex gap-2">
            <button onClick={() => setValidateOnly(false)} className={`rounded-lg border px-3 py-1.5 text-xs ${!validateOnly ? 'border-border-primary bg-accent-soft font-medium' : 'border-border-primary text-text-secondary'}`}>正式评估</button>
            <button onClick={() => setValidateOnly(true)} className={`rounded-lg border px-3 py-1.5 text-xs ${validateOnly ? 'border-border-primary bg-accent-soft font-medium' : 'border-border-primary text-text-secondary'}`}>仅校验用例（不调模型）</button>
          </div>
        </div>

        <div>
          <div className="mb-1.5 flex items-center gap-1 text-xs text-text-secondary">
            运行范围
            <HelpTip text="三种范围互斥。后端对 --case 和 --category 是「交集」关系，同时填很容易筛出 0 个用例直接失败，所以这里不让你同时选。高级选项里仍可手动填，但要注意交集语义。" />
            <span className="ml-auto text-[11px] text-text-tertiary">共 {effectiveCases.length} 个用例</span>
          </div>
          <div className="flex gap-1.5">
            {([
              ['all', '全部用例'],
              ['category', '按类别'],
              ['cases', '指定用例'],
            ] as const).map(([key, text]) => (
              <button key={key} onClick={() => setScope(key)} className={`rounded-lg border px-2.5 py-1.5 text-xs ${scope === key ? 'border-border-primary bg-accent-soft font-medium' : 'border-border-primary text-text-secondary'}`}>{text}</button>
            ))}
          </div>
        </div>

        {scope === 'category' && (
          <div className="rounded-lg border border-border-secondary bg-bg-tertiary/30 p-2.5">
            <div className="flex flex-wrap gap-1.5">
              {(catalog?.categories || []).map((cat) => (
                <button key={cat} onClick={() => setPickedCategory(cat)} title={CATEGORY_HINTS[cat]} className={`rounded-lg border px-2.5 py-1 text-xs ${pickedCategory === cat ? 'border-border-primary bg-accent-soft font-medium' : 'border-border-primary text-text-secondary'}`}>
                  {cat} ({effectiveCases.filter((c) => c.category === cat).length})
                </button>
              ))}
            </div>
            {pickedCategory && <div className="mt-2 text-[11px] text-text-tertiary">{CATEGORY_HINTS[pickedCategory]}</div>}
          </div>
        )}

        {scope === 'cases' && (
          <div className="rounded-lg border border-border-secondary bg-bg-tertiary/30 p-2.5">
            <div className="relative mb-2">
              <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-text-tertiary" />
              <input value={caseQuery} onChange={(e) => setCaseQuery(e.target.value)} placeholder="搜索用例 ID 或主题" className="h-8 w-full rounded-lg border border-border-primary bg-bg-primary pl-7 pr-2 text-xs text-text-primary placeholder:text-text-tertiary" />
            </div>
            <div className="max-h-44 space-y-0.5 overflow-y-auto">
              {filtered.length === 0 ? (
                <div className="py-3 text-center text-[11px] text-text-tertiary">没有匹配的用例</div>
              ) : filtered.map((c) => (
                <label key={c.id} className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-xs hover:bg-bg-hover">
                  <input type="checkbox" checked={checked.has(c.id)} onChange={() => toggle(c.id)} className="h-3.5 w-3.5 cursor-pointer accent-accent-primary" />
                  <span className="font-mono">{c.id}</span>
                  <Badge variant="default">{c.category}</Badge>
                  <span className="ml-auto truncate text-[11px] text-text-tertiary">{c.topic}</span>
                </label>
              ))}
            </div>
            <div className="mt-2 border-t border-border-secondary pt-2 text-[11px] text-text-tertiary">已选 {checked.size} 个</div>
          </div>
        )}

        {!validateOnly && (
          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="mb-1 flex items-center gap-1 text-xs text-text-secondary">每用例采样次数 <HelpTip text="每个用例重复跑几次。Agent 有随机性，只跑 1 次不算稳；要做显著性判定（z 检验）需要 ≥ 5 次，建议 10 次。" /></span>
              <input type="number" min={1} max={20} value={trials} onChange={(e) => setTrials(Number(e.target.value) || 1)} className="w-full rounded-lg border border-border-primary bg-bg-secondary px-3 py-1.5 text-sm" />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-text-secondary">并发数</span>
              <input type="number" min={1} max={8} value={parallel} onChange={(e) => setParallel(Number(e.target.value) || 1)} className="w-full rounded-lg border border-border-primary bg-bg-secondary px-3 py-1.5 text-sm" />
            </label>
          </div>
        )}

        {!validateOnly && (
          <div className="rounded-lg border border-border-secondary bg-bg-tertiary/30 px-3 py-2 text-[11px] text-text-secondary">
            <div className="flex items-center gap-1.5 font-medium">
              <BarChart3 size={12} /> 本次预计
              <HelpTip text={`按「选中用例数 × 采样次数」估算试跑总数；金额按最近一批 ¥${unitCost.toFixed(3)}/试次 的均价推算，仅作参考，实际以报告 usage 为准。`} />
            </div>
            <div className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-text-tertiary">
              <span>{selectedCount} 个用例 × {trials} 次 = <span className="font-medium text-text-primary">{plannedTrials}</span> 个试次</span>
              {unitCost > 0 && <span>预估成本 ≈ <span className="font-medium text-text-primary">¥{estimate.toFixed(2)}</span></span>}
              {trials > 0 && trials < 5 && <span className="text-status-warning">低于 5 次，显著性门禁不会生效</span>}
            </div>
          </div>
        )}

        {!validateOnly && judgeCaseCount > 0 && !judge && (
          <div className="flex items-start gap-2 rounded-lg border border-status-warning/30 bg-status-warning/5 px-3 py-2 text-xs text-status-warning">
            <AlertTriangle size={13} className="mt-0.5 shrink-0" />
            <span>
              本次包含 {judgeCaseCount} 个 Judge 用例；未启用 LLM Judge 时它们的 rubric 记为 skip，等同于空跑。
              <button type="button" className="ml-1 underline" onClick={() => { setJudge(true); setShowAdvanced(true) }}>一键启用</button>
            </span>
          </div>
        )}
        {!validateOnly && exampleCount > 0 && (
          <div className="flex items-start gap-2 rounded-lg border border-border-secondary bg-bg-tertiary/30 px-3 py-2 text-[11px] text-text-tertiary">
            <Info size={12} className="mt-0.5 shrink-0" />
            <span>{includeExamples ? '已包含' : '已排除'} {exampleCount} 个教学示例用例，可在高级选项切换。</span>
          </div>
        )}

        <button onClick={() => setShowAdvanced((v) => !v)} className="flex items-center gap-1.5 text-xs text-text-secondary hover:text-text-primary">
          <SlidersHorizontal size={12} /> 高级选项 {showAdvanced ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
        </button>
        {showAdvanced && (
          <div className="space-y-3 rounded-lg border border-border-secondary bg-bg-tertiary/30 p-3">
            <Input label="类别（逗号分隔，与用例取交集）" placeholder="core, boundary" value={categoriesText} onChange={(e) => setCategoriesText(e.target.value)} />
            {!validateOnly && (
              <div className="flex flex-wrap gap-x-5 gap-y-2">
                <label className="flex items-center gap-2 text-xs text-text-secondary"><input type="checkbox" checked={judge} onChange={(e) => setJudge(e.target.checked)} />启用 LLM Judge（开放问答用）</label>
                <label className="flex items-center gap-2 text-xs text-text-secondary"><input type="checkbox" checked={includeExamples} onChange={(e) => setIncludeExamples(e.target.checked)} />包含教学示例用例</label>
                <label className="flex items-center gap-2 text-xs text-text-secondary"><input type="checkbox" checked={stopOnFailure} onChange={(e) => setStopOnFailure(e.target.checked)} />失败即停（强制串行）</label>
              </div>
            )}
            <Input label="标签（可选）" placeholder="例如 prompt-v2" value={label} onChange={(e) => setLabel(e.target.value)} />
          </div>
        )}

        {error && <div className="rounded-lg border border-status-error/30 bg-status-error/10 px-3 py-2 text-xs text-status-error">{error}</div>}
      </div>
    </Modal>
  )
}

export function splitList(text: string): string[] {
  return text.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean)
}

export function RunPanel({ runs, onViewReport }: { runs: EvalRunStatus[]; onViewReport: (runId: string) => void }) {
  const [openLog, setOpenLog] = useState('')
  return (
    <div className="mb-5 space-y-2">
      {runs.map((run) => {
        const progress = run.total > 0 ? Math.min(100, (run.completed / run.total) * 100) : 0
        return (
          <div key={run.run_id} className="rounded-xl border border-border-primary bg-bg-secondary p-3">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Badge variant={run.status === 'running' ? 'info' : run.status === 'completed' ? 'success' : 'error'}>
                {run.status === 'running' ? `运行中 ${run.elapsed_s}s` : run.status === 'completed' ? '已完成' : `失败（exit ${run.exit_code}）`}
              </Badge>
              <span className="font-mono text-text-tertiary">{run.run_id}</span>
              {run.label && <span>{run.label}</span>}
              {run.validate_only && <Badge variant="default">仅校验</Badge>}
              {!run.validate_only && (
                <span className="text-text-tertiary">
                  {run.cases.length ? `用例 ${run.cases.join('、')}` : '全部用例'}
                  {run.trials > 1 ? ` × ${run.trials}` : ''}{run.parallel > 1 ? ` · 并发 ${run.parallel}` : ''}{run.judge ? ' · Judge' : ''}
                </span>
              )}
              <div className="ml-auto flex items-center gap-2">
                <button onClick={() => setOpenLog((prev) => (prev === run.run_id ? '' : run.run_id))} className="text-text-secondary hover:text-text-primary">日志</button>
                {run.status === 'completed' && !run.validate_only && <Button variant="secondary" onClick={() => onViewReport(run.run_id)}>查看报告</Button>}
              </div>
            </div>
            {!run.validate_only && run.total > 0 && (
              <div className="mt-2.5 flex items-center gap-2">
                <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-bg-tertiary">
                  <div className={`h-full rounded-full transition-all ${run.status === 'failed' ? 'bg-status-error' : 'bg-status-success'}`} style={{ width: `${progress}%` }} />
                </div>
                <span className="flex w-24 shrink-0 items-center justify-end gap-1 text-[11px] text-text-tertiary"><Clock size={11} />{run.completed}/{run.total} 试次</span>
              </div>
            )}
            {openLog === run.run_id && (
              <pre className="mt-2 max-h-48 overflow-y-auto whitespace-pre-wrap rounded-lg bg-bg-tertiary p-2.5 font-mono text-[11px] text-text-secondary">{run.log_tail || '（暂无输出）'}</pre>
            )}
          </div>
        )
      })}
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* 通用小组件                                                           */
/* ------------------------------------------------------------------ */
