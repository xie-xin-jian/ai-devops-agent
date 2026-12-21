import { useState } from 'react'
import { ChevronRight, Loader2, Terminal } from 'lucide-react'
import type { ToolCallRecord } from '../../store/useAppStore'
import { toolCommand } from './toolCommand'

const PREVIEW_LINES = 5

export function ToolActivity({
  records,
  streaming = false,
}: {
  records: ToolCallRecord[]
  streaming?: boolean
}) {
  const [expanded, setExpanded] = useState(false)
  if (records.length === 0) return null

  const active = [...records]
    .reverse()
    .find((record) => record.status === 'running' || record.status === 'pending')
  const latest = records[records.length - 1]
  const current = active || latest
  const command = toolCommand(current.input)
  const duration = records.reduce(
    (total, record) => total + (record.duration_ms || 0),
    0
  )
  const failed = records.some((record) => record.status === 'error')

  return (
    <div className="tool-activity mb-4">
      <button
        onClick={() => setExpanded((value) => !value)}
        className="tool-activity-head"
      >
        {streaming && active ? (
          <Loader2 size={12} className="shrink-0 animate-spin text-text-tertiary" />
        ) : (
          <Terminal size={12} className="shrink-0 text-text-tertiary" />
        )}
        <span className="shrink-0 text-[11.5px] font-medium text-text-secondary">
          {active ? '正在执行' : failed ? '执行完成（有错误）' : '执行完成'}
        </span>
        <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-text-secondary">
          {command}
        </span>
        <span className="hidden shrink-0 text-[10px] text-text-tertiary sm:inline">
          {records.length > 1 ? `${records.length} 步` : ''}
          {duration > 0 ? ` · ${formatDuration(duration)}` : ''}
        </span>
        <ChevronRight
          size={11}
          className={`shrink-0 text-text-tertiary transition-transform ${
            expanded ? 'rotate-90' : ''
          }`}
        />
      </button>
      {expanded && (
        <div className="tool-activity-body">
          {records.map((record, index) => (
            <ToolActivityRow
              key={`${record.turn}-${index}-${record.tool}`}
              record={record}
            />
          ))}
        </div>
      )}
    </div>
  )
}

function ToolActivityRow({ record }: { record: ToolCallRecord }) {
  const [expanded, setExpanded] = useState(false)
  const command = toolCommand(record.input)
  const all = (record.output || '').replace(/\s+$/, '').split('\n')
  const hasOutput = Boolean(record.output && record.output.trim())
  const total = hasOutput ? all.length : 0
  const headCount = expanded ? total : Math.min(PREVIEW_LINES, total)
  const tailCount = expanded ? 0 : Math.min(PREVIEW_LINES, Math.max(0, total - headCount))
  const omitted = total - headCount - tailCount
  const headLines = all.slice(0, headCount)
  const tailLines = tailCount > 0 ? all.slice(total - tailCount) : []

  const running = record.status === 'running' || record.status === 'pending'
  const failed = record.status === 'error'
  const verb = running ? 'Running' : failed ? 'Failed' : 'Ran'

  return (
    <div className="tool-activity-row">
      <button
        onClick={() => setExpanded(!expanded)}
        className="flex w-full items-center gap-2 px-2 py-1.5 text-left"
      >
        <ChevronRight
          size={10}
          className={`shrink-0 text-text-tertiary transition-transform ${
            expanded ? 'rotate-90' : ''
          }`}
        />
        <span className={`shrink-0 text-[10.5px] ${
          failed ? 'text-status-error' : running ? 'text-status-warning' : 'text-text-tertiary'
        }`}>{verb}</span>
        <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-text-secondary">
          {command}
        </span>
        {record.duration_ms !== undefined && (
          <span className="shrink-0 font-mono text-[9.5px] text-text-tertiary">
            {formatDuration(record.duration_ms)}
          </span>
        )}
      </button>
      {hasOutput && expanded && (
        <pre
          className={`mx-2 mb-2 rounded-md border border-border-secondary bg-bg-primary px-2.5 py-2 font-mono text-[10.5px] leading-[1.6] text-text-secondary ${
            expanded ? 'max-h-80 overflow-auto' : ''
          }`}
        >
          {headLines.join('\n')}
          {omitted > 0 ? `\n… +${omitted} lines` : ''}
          {tailLines.length > 0 ? `\n${tailLines.join('\n')}` : ''}
        </pre>
      )}
      {!hasOutput && !running && expanded && (
        <div className="px-6 pb-1.5 font-mono text-[10px] text-text-tertiary">
          (no output)
        </div>
      )}
    </div>
  )
}

function formatDuration(value: number) {
  if (value < 1000) return `${value}ms`
  return `${(value / 1000).toFixed(1)}s`
}
