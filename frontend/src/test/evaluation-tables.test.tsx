import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { CaseTable } from '../pages/evaluation/ExperimentsTab'
import { DiffTable } from '../pages/evaluation/CompareTab'
import { Sparkline } from '../pages/evaluation/CasesTab'
import type { EvalMetricPoint } from '../types/eval'

describe('CaseTable (TanStack Table v9)', () => {
  const group = {
    caseId: 'ops_core_001',
    category: 'ops',
    severity: 'high',
    trials: [],
    completed: 1,
    passed: 2,
    passRate: 1,
    ci: [0.5, 1] as [number, number],
  }

  it('渲染表头与用例行，点击行触发 onToggle', () => {
    const onToggle = vi.fn()
    render(<CaseTable groups={[group]} expandedCase="" onToggle={onToggle} />)
    expect(screen.getByText('用例')).toBeTruthy()
    expect(screen.getByText('通过率')).toBeTruthy()
    const row = screen.getByText('ops_core_001')
    fireEvent.click(row)
    expect(onToggle).toHaveBeenCalledWith('ops_core_001')
  })

  it('空数据展示 emptyHint', () => {
    render(<CaseTable groups={[]} expandedCase="" onToggle={() => {}} emptyHint="还没有用例" />)
    expect(screen.getByText('还没有用例')).toBeTruthy()
  })
})

describe('DiffTable (TanStack Table v9)', () => {
  it('空数据展示占位文案', () => {
    render(
      <DiffTable
        rows={[]}
        expanded=""
        onToggle={() => {}}
        tracePair={{ base: null, cur: null }}
        traceLoading={false}
        traceError=""
      />,
    )
    expect(screen.getByText('该筛选下没有用例')).toBeTruthy()
  })
})

describe('Sparkline (recharts)', () => {
  const points: EvalMetricPoint[] = [
    { batch_id: 'b1', label: '第一批', pass_rate: 0.85, cases: 10, trials: 20, started_at: 1700000000, total_cost_cny: 0.1 },
    { batch_id: 'b2', label: '第二批', pass_rate: 0.9, cases: 10, trials: 20, started_at: 1700001000, total_cost_cny: 0.2 },
  ]

  it('≥2 个批次点渲染趋势容器', () => {
    render(<Sparkline points={points} highlightId="b2" baselineId="b1" />)
    expect(screen.getByRole('img', { name: '各批次通过率趋势' })).toBeTruthy()
  })

  it('少于 2 个点不渲染', () => {
    const { container } = render(<Sparkline points={points.slice(0, 1)} />)
    expect(container.firstChild).toBeNull()
  })
})
