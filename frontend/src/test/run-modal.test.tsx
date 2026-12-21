import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { RunModal } from '../pages/evaluation/RunModal'
import type { EvalRunPayload } from '../api'
import type { EvalCase, EvalCaseCatalog } from '../types/eval'

function makeCase(id: string, extra: Partial<EvalCase> = {}): EvalCase {
  return {
    id,
    category: 'ops',
    topic: `主题 ${id}`,
    severity: 'high',
    prompt: '',
    fixture: '',
    service: '',
    approvals: '',
    timeout_seconds: 60,
    max_turns: 5,
    expect_count: 0,
    expect_rules: [],
    tags: [],
    notes: '',
    has_judge: false,
    is_example: false,
    source: '',
    last_pass_rate: null,
    last_trials: 0,
    last_batch_id: '',
    ...extra,
  }
}

const catalog: EvalCaseCatalog = {
  cases: [
    makeCase('case_a'),
    makeCase('case_b', { is_example: true }),
    makeCase('case_c', { has_judge: true }),
  ],
  categories: ['ops'],
  total: 3,
  errors: [],
}

function renderModal(overrides: Partial<Parameters<typeof RunModal>[0]> = {}) {
  const onSubmit = vi.fn(async (_payload: EvalRunPayload) => {})
  render(
    <RunModal
      open
      onClose={() => {}}
      onSubmit={onSubmit}
      error=""
      catalog={catalog}
      prefill={null}
      batches={[]}
      {...overrides}
    />,
  )
  return { onSubmit }
}

describe('RunModal (react-hook-form + zod)', () => {
  afterEach(cleanup)

  it('prefill validateOnly 时预选指定用例并提交校验载荷', async () => {
    const { onSubmit } = renderModal({
      prefill: { cases: ['case_a'], validateOnly: true },
    })
    expect(screen.getByText('已选 1 个')).toBeTruthy()
    const submit = screen.getByRole('button', { name: '校验（免费）' }) as HTMLButtonElement
    expect(submit.disabled).toBe(false)
    fireEvent.click(submit)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit.mock.calls[0][0]).toEqual({
      validate_only: true,
      cases: ['case_a'],
      categories: [],
      trials: 3,
      parallel: 1,
      judge: false,
      include_examples: false,
      stop_on_failure: false,
      label: '',
    })
  })

  it('全部用例默认排除教学示例，一键启用 Judge 并带上标签提交', async () => {
    const { onSubmit } = renderModal()
    expect(screen.getByText('共 2 个用例')).toBeTruthy()
    expect(screen.getByText(/本次包含 1 个 Judge 用例/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '一键启用' }))
    const labelInput = screen.getByPlaceholderText('例如 prompt-v2')
    fireEvent.change(labelInput, { target: { value: ' nightly ' } })
    const trialsInputs = screen.getAllByRole('spinbutton')
    fireEvent.change(trialsInputs[0], { target: { value: '5' } })
    const submit = screen.getByRole('button', { name: '启动（将调模型 API）' }) as HTMLButtonElement
    expect(submit.disabled).toBe(false)
    fireEvent.click(submit)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      validate_only: false,
      cases: [],
      trials: 5,
      judge: true,
      label: 'nightly',
    })
  })

  it('指定用例模式只提交勾选的用例', async () => {
    const { onSubmit } = renderModal()
    fireEvent.click(screen.getByRole('button', { name: '指定用例' }))
    const checkbox = screen.getByText('case_a').closest('label')!.querySelector('input')!
    fireEvent.click(checkbox)
    expect(screen.getByText('已选 1 个')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '启动（将调模型 API）' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ cases: ['case_a'], categories: [] })
  })

  it('按类别未选择类别时禁止提交，选择后可提交', async () => {
    const { onSubmit } = renderModal()
    fireEvent.click(screen.getByRole('button', { name: '按类别' }))
    const submit = screen.getByRole('button', { name: '启动（将调模型 API）' }) as HTMLButtonElement
    expect(submit.disabled).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'ops (2)' }))
    expect(submit.disabled).toBe(false)
    fireEvent.click(submit)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ cases: [], categories: ['ops'] })
  })
})
