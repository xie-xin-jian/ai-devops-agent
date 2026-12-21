import { describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { usePolling } from '../lib/query'

function wrapperFor(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
}

describe('usePolling', () => {
  it('挂载即拉取并返回数据', async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const fn = vi.fn(async () => ({ ok: true }))
    const { result } = renderHook(
      () => usePolling(['demo'], fn, 10_000),
      { wrapper: wrapperFor(client) },
    )
    await waitFor(() => expect(result.current.data).toEqual({ ok: true }))
    expect(fn).toHaveBeenCalledTimes(1)
  })

  it('enabled=false 时不拉取', async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const fn = vi.fn(async () => ({ ok: true }))
    const { result } = renderHook(
      () => usePolling(['demo-off'], fn, 10_000, { enabled: false }),
      { wrapper: wrapperFor(client) },
    )
    expect(result.current.fetchStatus).toBe('idle')
    expect(fn).not.toHaveBeenCalled()
  })
})
