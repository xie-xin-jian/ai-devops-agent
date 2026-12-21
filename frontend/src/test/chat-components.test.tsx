import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { ApprovalPanel } from '../pages/chat/ApprovalPanel'
import { ToolActivity } from '../pages/chat/ToolActivity'
import { toolCommand } from '../pages/chat/toolCommand'
import type { ToolCallRecord } from '../store/useAppStore'
import type { PendingAction } from '../types'

const record: ToolCallRecord = {
  turn: 1,
  tool: 'bash',
  input: { command: 'ls -la' },
  output: 'line1\nline2',
  duration_ms: 1200,
  status: 'done',
}

describe('Chat 子组件拆分', () => {
  afterEach(cleanup)

  it('toolCommand 优先 command/cmd，其次 path，再 JSON', () => {
    expect(toolCommand({ command: 'docker ps' })).toBe('docker ps')
    expect(toolCommand({ cmd: 'kubectl get pods' })).toBe('kubectl get pods')
    expect(toolCommand({ path: '/etc/hosts' })).toBe('/etc/hosts')
    expect(toolCommand({ a: 1 })).toBe('{"a":1}')
    expect(toolCommand({})).toBe('')
    expect(toolCommand()).toBe('')
  })

  it('ToolActivity 折叠汇总，展开后逐行显示输出', () => {
    render(<ToolActivity records={[record]} />)
    expect(screen.getByText('ls -la')).toBeTruthy()
    expect(screen.getByText('执行完成')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /执行完成/ }))
    fireEvent.click(screen.getByRole('button', { name: /Ran/ }))
    expect(screen.getByText(/line1/)).toBeTruthy()
  })

  it('ApprovalPanel 展示动作并触发批准/拒绝', () => {
    const onConfirm = vi.fn(async () => {})
    const onCancel = vi.fn(async () => {})
    const action = {
      id: 'act-1',
      title: '高危命令',
      action_code: 'tool.bash',
      payload: { tool: 'bash', input: { command: 'rm -rf /' } },
      summary: '',
      steps: [],
      target_id: '',
      risk_level: 'high',
    } as unknown as PendingAction
    render(
      <ApprovalPanel actions={[action]} busyId="" onConfirm={onConfirm} onCancel={onCancel} />,
    )
    expect(screen.getByText(/需要审批 · 高危命令/)).toBeTruthy()
    expect(screen.getByText('rm -rf /')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '批准并执行' }))
    expect(onConfirm).toHaveBeenCalledWith('act-1')
    fireEvent.click(screen.getByRole('button', { name: '拒绝' }))
    expect(onCancel).toHaveBeenCalledWith('act-1', 'Rejected from chat')
  })
})
