import { useState } from 'react'
import { afterEach, describe, expect, it } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { Tabs } from '../components/Tabs'
import type { TabItem } from '../components/Tabs'

function Demo() {
  const [tab, setTab] = useState<'a' | 'b'>('a')
  const items: TabItem<'a' | 'b'>[] = [
    { key: 'a', label: '甲', hint: 1 },
    { key: 'b', label: '乙', hint: 2 },
  ]
  return (
    <>
      <Tabs value={tab} onChange={setTab} items={items} ariaLabel="演示" extra="提示" />
      <span>当前:{tab}</span>
    </>
  )
}

describe('Tabs (Radix)', () => {
  afterEach(cleanup)

  it('渲染 tab 语义、点击切换并展示提示', () => {
    render(<Demo />)
    const tabs = screen.getAllByRole('tab')
    expect(tabs).toHaveLength(2)
    expect(tabs[0].getAttribute('aria-selected')).toBe('true')
    // Radix Tabs 在 mousedown 时激活（符合 WAI-ARIA 手动指针操作语义）
    fireEvent.mouseDown(tabs[1], { button: 0 })
    expect(screen.getByText('当前:b')).toBeTruthy()
    expect(tabs[1].getAttribute('aria-selected')).toBe('true')
    expect(screen.getByText('提示')).toBeTruthy()
    expect(screen.getByRole('tablist').getAttribute('aria-label')).toBe('演示')
  })

  it('方向键在 tab 间移动并自动激活', async () => {
    render(<Demo />)
    const first = screen.getByRole('tab', { name: /甲/ })
    first.focus()
    fireEvent.keyDown(first, { key: 'ArrowRight', code: 'ArrowRight' })
    // RovingFocusGroup 在 setTimeout 中移动焦点，随后 onFocus 自动激活
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(screen.getByText('当前:b')).toBeTruthy()
  })
})
