import type { PendingAction } from '../../types'

export function ApprovalPanel({
  actions,
  busyId,
  onConfirm,
  onCancel,
}: {
  actions: PendingAction[]
  busyId: string
  onConfirm: (actionId: string) => Promise<void>
  onCancel: (actionId: string, reason?: string) => Promise<void>
}) {
  const action = actions[0]
  if (!action) return null

  return (
    <div className="mb-3 overflow-hidden rounded-xl border border-status-warning/30">
      <div className="flex items-center justify-between border-b border-status-warning/20 bg-status-warning/5 px-3 py-2 text-[12px]">
        <span className="text-status-warning">需要审批 · {action.title}</span>
        <span className="shrink-0 text-text-tertiary">{actions.length} 条待处理</span>
      </div>
      <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-words px-3 py-2 font-mono text-[12px] text-text-secondary">
        {formatActionCommand(action)}
      </pre>
      <div className="flex items-center gap-4 border-t border-status-warning/20 px-3 py-2 text-[12px]">
        <button
          disabled={busyId === action.id}
          onClick={() => onConfirm(action.id)}
          className="text-text-primary hover:underline disabled:opacity-50"
        >
          {busyId === action.id ? '执行中…' : '批准并执行'}
        </button>
        <button
          disabled={busyId === action.id}
          onClick={() => onCancel(action.id, 'Rejected from chat')}
          className="text-text-tertiary hover:underline disabled:opacity-50"
        >
          拒绝
        </button>
        <span className="ml-auto truncate text-[11px] text-text-tertiary">
          {action.target_id || 'global'} · {action.risk_level || 'approval'}
        </span>
      </div>
    </div>
  )
}

function formatActionCommand(action: PendingAction) {
  const tool = action.payload?.tool || action.steps?.[0]?.tool || action.action_code
  const input = action.payload?.input || action.steps?.[0]?.input || {}
  if (tool === 'bash') {
    return String(input.command || '(no command)')
  }
  if (tool === 'target_write_file') {
    const content = String(input.content || '')
    return `写入文件: ${input.path}\n大小: ${new Blob([content]).size} bytes\n\n${content.slice(0, 1000)}${content.length > 1000 ? '\n... (truncated)' : ''}`
  }
  if (tool === 'target_edit_file') {
    return `编辑文件: ${input.path}\n\n替换前:\n${String(input.old_text || '').slice(0, 1000)}\n\n替换后:\n${String(input.new_text || '').slice(0, 1000)}`
  }
  if (tool === 'target_restart') {
    return action.summary || '重启当前运维项目服务'
  }
  if (tool === 'target_deploy') {
    return action.summary || '执行当前项目配置的部署命令'
  }
  return `${tool}\n${JSON.stringify(input, null, 2)}`
}
