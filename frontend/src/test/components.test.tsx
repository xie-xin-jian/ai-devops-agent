import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import MarkdownText from '../components/MarkdownText'
import Modal from '../components/Modal'

describe('Modal (Radix Dialog)', () => {
  it('渲染标题/内容/底部，关闭按钮触发 onClose', () => {
    const onClose = vi.fn()
    render(
      <Modal open onClose={onClose} title="确认操作" footer={<button>保存</button>}>
        <p>正文内容</p>
      </Modal>,
    )
    expect(screen.getByText('确认操作')).toBeTruthy()
    expect(screen.getByText('正文内容')).toBeTruthy()
    expect(screen.getByText('保存')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('关闭'))
    expect(onClose).toHaveBeenCalled()
  })

  it('open=false 时不渲染内容', () => {
    render(
      <Modal open={false} onClose={() => {}} title="隐藏">
        <p>不可见</p>
      </Modal>,
    )
    expect(screen.queryByText('不可见')).toBeNull()
  })
})

describe('MarkdownText (react-markdown + gfm)', () => {
  it('渲染标题/粗体/行内代码/表格/代码块/外链', () => {
    const md = [
      '# 标题',
      '',
      '**粗体** and `code`',
      '',
      '| A | B |',
      '| --- | --- |',
      '| 1 | 2 |',
      '',
      '```python',
      'print(1)',
      '```',
      '',
      '[链接](https://example.com)',
    ].join('\n')
    const { container } = render(<MarkdownText text={md} />)
    expect(container.querySelector('h1')?.textContent).toBe('标题')
    expect(container.querySelector('strong')?.textContent).toBe('粗体')
    expect(container.querySelector('code')?.textContent).toBe('code')
    expect(container.querySelector('.md-table-wrap table')).toBeTruthy()
    expect(container.querySelector('.md-code-lang')?.textContent).toBe('python')
    const link = container.querySelector('a')
    expect(link?.getAttribute('href')).toBe('https://example.com')
    expect(link?.getAttribute('target')).toBe('_blank')
  })
})
