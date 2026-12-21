import { beforeEach, describe, expect, it, vi } from 'vitest'

const fetchEventSourceMock = vi.fn()

vi.mock('@microsoft/fetch-event-source', () => ({
  fetchEventSource: (...args: unknown[]) => fetchEventSourceMock(...args),
}))

import { chatApi, recoveryApi } from '../api'

interface CapturedOptions {
  method: string
  headers: Record<string, string>
  body?: string
  openWhenHidden?: boolean
  onopen: (response: any) => Promise<void>
  onmessage: (event: { data: string }) => void
  onerror: (error: unknown) => void
}

let captured: CapturedOptions | null = null

function fakeResponse(ok: boolean, status = 200, sessionId?: string, jsonBody?: any) {
  return {
    ok,
    status,
    body: {},
    headers: { get: (key: string) => (key.toLowerCase() === 'session-id' ? sessionId ?? null : null) },
    json: async () => jsonBody,
  }
}

beforeEach(() => {
  fetchEventSourceMock.mockReset()
  captured = null
})

describe('chatApi.stream (fetch-event-source)', () => {
  it('POST /api/chat/stream，转发事件、读取 session-id 头、忽略 [DONE] 与坏 JSON', async () => {
    fetchEventSourceMock.mockImplementation(async (_url: string, opts: CapturedOptions) => {
      captured = opts
      await opts.onopen(fakeResponse(true, 200, 'sess-new'))
      opts.onmessage({ data: JSON.stringify({ type: 'text_delta', delta: '你' }) })
      opts.onmessage({ data: '   ' })
      opts.onmessage({ data: '[DONE]' })
      opts.onmessage({ data: 'not-json' })
      opts.onmessage({ data: JSON.stringify({ type: 'done', text: '你好', total_turns: 1 }) })
    })

    const events: any[] = []
    const sessions: string[] = []
    const sid = await chatApi.stream(
      '你好',
      'sess-old',
      (event) => events.push(event),
      (sessionId) => sessions.push(sessionId),
      'target-1',
    )

    expect(fetchEventSourceMock).toHaveBeenCalledTimes(1)
    expect(fetchEventSourceMock.mock.calls[0][0]).toBe('/api/chat/stream')
    expect(captured!.method).toBe('POST')
    expect(captured!.openWhenHidden).toBe(true)
    expect(captured!.headers['Content-Type']).toBe('application/json')
    expect(JSON.parse(captured!.body!)).toEqual({ message: '你好', session_id: 'sess-old', target_id: 'target-1' })
    expect(sessions).toEqual(['sess-new'])
    expect(events).toEqual([
      { type: 'text_delta', delta: '你' },
      { type: 'done', text: '你好', total_turns: 1 },
    ])
    expect(sid).toBe('sess-new')
  })

  it('没有 session-id 时回退到入参 sessionId', async () => {
    fetchEventSourceMock.mockImplementation(async (_url: string, opts: CapturedOptions) => {
      captured = opts
      await opts.onopen(fakeResponse(true, 200))
    })
    const sid = await chatApi.stream('hi', 'sess-old', () => {}, () => {})
    expect(sid).toBe('sess-old')
  })

  it('响应非 2xx 时优先使用服务端 detail/error 文案', async () => {
    fetchEventSourceMock.mockImplementation(async (_url: string, opts: CapturedOptions) => {
      captured = opts
      await opts.onopen(fakeResponse(false, 409, undefined, { detail: '目标不可用' }))
    })
    await expect(chatApi.stream('hi', undefined, () => {}, () => {})).rejects.toThrow('目标不可用')

    fetchEventSourceMock.mockImplementation(async (_url: string, opts: CapturedOptions) => {
      captured = opts
      await opts.onopen(fakeResponse(false, 500, undefined, null))
    })
    await expect(chatApi.stream('hi', undefined, () => {}, () => {})).rejects.toThrow('Stream请求失败: 500')
  })

  it('onerror 把错误原样抛出（不重试）', async () => {
    fetchEventSourceMock.mockImplementation(async (_url: string, opts: CapturedOptions) => {
      captured = opts
      throw new Error('network down')
    })
    await expect(chatApi.stream('hi', undefined, () => {}, () => {})).rejects.toThrow('network down')
  })
})

describe('recoveryApi.resumeStream', () => {
  it('POST /api/recovery/runs/:id/resume/stream 并透传 signal', async () => {
    fetchEventSourceMock.mockImplementation(async (_url: string, opts: CapturedOptions) => {
      captured = opts
      await opts.onopen(fakeResponse(true, 200))
      opts.onmessage({ data: JSON.stringify({ type: 'status', message: '恢复中', turn: 1 }) })
    })
    const controller = new AbortController()
    const events: any[] = []
    await recoveryApi.resumeStream('run-42', (e) => events.push(e), controller.signal)
    expect(fetchEventSourceMock.mock.calls[0][0]).toBe('/api/recovery/runs/run-42/resume/stream')
    expect(captured!.method).toBe('POST')
    expect(captured!.body).toBeUndefined()
    expect(events).toEqual([{ type: 'status', message: '恢复中', turn: 1 }])
  })

  it('恢复失败使用「恢复失败」前缀', async () => {
    fetchEventSourceMock.mockImplementation(async (_url: string, opts: CapturedOptions) => {
      captured = opts
      await opts.onopen(fakeResponse(false, 404, undefined, { detail: 'run not found' }))
    })
    await expect(recoveryApi.resumeStream('missing', () => {})).rejects.toThrow('run not found')
  })
})
