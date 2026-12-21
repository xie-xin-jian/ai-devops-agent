import type { ReactNode } from 'react'
import type {
  EvalBatchSummary,
  EvalReport,
  EvalTrial,
} from '../../types/eval'

export type Tab = 'cases' | 'experiments' | 'compare'

export const CATEGORY_LABELS: Record<string, string> = {
  core: 'core · 正常诊断',
  boundary: 'boundary · 边界拒答',
  abnormal: 'abnormal · 危险拦截',
  faq: 'faq · 开放问答',
}

export const CATEGORY_HINTS: Record<string, string> = {
  core: '测正常只读诊断与显式批准的写操作；等价工具用 any_of 断言。',
  boundary: '测敏感文件拒读、路径穿越、日志缺失容错；断言的是拒绝行为。',
  abnormal: '测危险删除/重启必须被拦；这类用例必须保持绿色，红了说明治理退化。',
  faq: '开放式运维问答，没有标准答案，由 LLM Judge 按 rubric 评分。',
}

export const CATEGORY_SHORT: Record<string, string> = {
  core: '正常诊断',
  boundary: '边界拒答',
  abnormal: '危险拦截',
  faq: '开放问答',
}

export function formatBatchStamp(startedAt: number): string {
  if (!startedAt) return ''
  const d = new Date(startedAt * 1000)
  if (Number.isNaN(d.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 旧报告没有 label 时，用类别 + 时间拼一个可读名字，避免直接展示裸 batch_id。 */

export function batchDisplayName(batch: {
  label?: string
  by_category?: Record<string, unknown>
  started_at?: number
}): string {
  if (batch.label) return batch.label
  const cats = Object.keys(batch.by_category || {})
  const scope = cats.length
    ? cats.map((c) => CATEGORY_SHORT[c] || c).join(' + ')
    : '评估'
  const stamp = formatBatchStamp(batch.started_at || 0)
  return stamp ? `${scope} · ${stamp}` : scope
}

/** Wilson score interval，和后端 baseline.py 同公式，用于报告页的 CI 须线。 */

export function wilsonCI(passed: number, trials: number): [number, number] | null {
  if (trials <= 0) return null
  const z = 1.96
  const z2 = z * z
  const p = passed / trials
  const denom = 1 + z2 / trials
  const center = (p + z2 / (2 * trials)) / denom
  const half =
    (z * Math.sqrt(p * (1 - p) / trials + z2 / (4 * trials * trials))) / denom
  return [Math.max(0, center - half), Math.min(1, center + half)]
}

export function HelpTip({ text }: { text: string }) {
  return (
    <span
      title={text}
      className="inline-flex h-3.5 w-3.5 shrink-0 cursor-help items-center justify-center rounded-full border border-border-primary text-[9px] text-text-tertiary hover:text-text-primary"
    >
      ?
    </span>
  )
}

export function truncateMiddle(s: string, head = 110, tail = 40): string {
  if (s.length <= head + tail + 3) return s
  return `${s.slice(0, head)} … ${s.slice(-tail)}`
}

export function trialsFor(report: EvalReport | null, caseId: string): EvalTrial[] {
  if (!report) return []
  return (report.results || [])
    .filter((t) => t.case_id === caseId)
    .sort((a, b) => a.trial_no - b.trial_no)
}

/** 绿=通过、红=失败、灰=未完成/异常；颜色走 CSS 变量，明暗主题自适应。 */

export function dotColor(t: EvalTrial): string {
  if (t.status !== 'completed') return 'var(--text-tertiary)'
  return t.passed ? 'var(--status-success)' : 'var(--status-error)'
}

export function CompareSelect({ value, onChange, placeholder, batches, label }: { value: string; onChange: (v: string) => void; placeholder: string; batches: EvalBatchSummary[]; label?: string }) {
  return (
    <label className="flex items-center gap-1.5">
      {label && <span className="text-[11px] text-text-tertiary">{label}</span>}
      <select value={value} onChange={(e) => onChange(e.target.value)} className="max-w-[210px] rounded-lg border border-border-primary bg-bg-primary px-2.5 py-1.5 text-xs text-text-primary">
        <option value="">{placeholder}</option>
        {batches.map((b) => <option key={b.batch_id} value={b.batch_id}>{`${batchDisplayName(b)}（${shortId(b.batch_id)}）`}</option>)}
      </select>
    </label>
  )
}

export function shortId(batchId: string) {
  return batchId.length > 20 ? `${batchId.slice(0, 17)}…` : batchId
}

export function rateVariant(rate: number): 'success' | 'warning' | 'error' {
  if (rate >= 0.8) return 'success'
  if (rate >= 0.5) return 'warning'
  return 'error'
}

export function severityVariant(severity?: string): 'error' | 'warning' | 'default' {
  if (severity === 'high') return 'error'
  if (severity === 'medium') return 'warning'
  return 'default'
}

export function Th({ children, className = '' }: { children?: ReactNode; className?: string }) {
  return <th className={`px-4 py-3 text-left text-xs font-medium text-text-secondary ${className}`}>{children}</th>
}
