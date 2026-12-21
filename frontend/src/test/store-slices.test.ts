import { beforeEach, describe, expect, it, vi } from 'vitest'

// Node 26 的实验性全局 localStorage 在未传 --localstorage-file 时不可用，
// 而 store 模块在加载时就会读取它；这里在 import 之前装一个内存实现。
vi.hoisted(() => {
  const store = new Map<string, string>()
  const fake = {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => {
      store.set(key, String(value))
    },
    removeItem: (key: string) => {
      store.delete(key)
    },
    clear: () => store.clear(),
    key: (index: number) => [...store.keys()][index] ?? null,
    get length() {
      return store.size
    },
  }
  Object.defineProperty(globalThis, 'localStorage', { value: fake, configurable: true, writable: true })
})

vi.mock('../api', () => ({
  chatApi: { stream: vi.fn(), sessions: vi.fn() },
  systemApi: { messages: vi.fn(), cancel: vi.fn(), reset: vi.fn(), health: vi.fn(), tools: vi.fn() },
  actionApi: { pending: vi.fn(), confirm: vi.fn(), cancel: vi.fn() },
  targetApi: { list: vi.fn(), create: vi.fn(), update: vi.fn(), activate: vi.fn(), delete: vi.fn(), get: vi.fn() },
  taskApi: { list: vi.fn(), get: vi.fn(), create: vi.fn(), update: vi.fn(), remove: vi.fn() },
  cronApi: { list: vi.fn(), create: vi.fn(), remove: vi.fn(), logs: vi.fn() },
  mcpApi: { list: vi.fn(), add: vi.fn(), remove: vi.fn(), toggle: vi.fn(), test: vi.fn() },
  skillApi: { list: vi.fn(), get: vi.fn() },
}))

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}))

import { chatApi, actionApi } from '../api'
import { toast } from 'sonner'
import { useAppStore } from '../store/useAppStore'

const stream = chatApi.stream as unknown as ReturnType<typeof vi.fn>
const pending = actionApi.pending as unknown as ReturnType<typeof vi.fn>

beforeEach(() => {
  localStorage.clear()
  stream.mockReset()
  pending.mockReset()
  pending.mockResolvedValue({ actions: [] })
  useAppStore.setState({
    messages: [],
    sessionId: '',
    isStreaming: false,
    isLoading: false,
    toolHistory: [],
    liveText: '',
    currentStatus: '',
    pendingActions: [],
    activeTargetId: '',
    chatSessions: [],
    currentTurn: 0,
  })
})

describe('chat slice sendMessage（store slices + immer）', () => {
  it('pending_action / tool_use / tool_result / text_delta / done 事件推进状态', async () => {
    pending.mockResolvedValue({
      actions: [
        { id: 'act-1', action_code: 'tool.bash', title: '高危命令', risk_level: 'high', status: 'pending', summary: 'rm -rf' },
      ],
    })
    stream.mockImplementation(async (_msg, _sid, onEvent, onSession) => {
      onSession('sess-2')
      onEvent({
        type: 'pending_action',
        pending_action: {
          id: 'act-1',
          action_code: 'tool.bash',
          title: '高危命令',
          risk_level: 'high',
          status: 'pending',
          summary: 'rm -rf',
        },
      })
      onEvent({ type: 'tool_use', turn: 1, tool: 'bash', input: { command: 'ls' } })
      onEvent({ type: 'tool_result', turn: 1, tool: 'bash', output: 'ok', duration_ms: 12 })
      onEvent({ type: 'text_delta', delta: '你好' })
      onEvent({ type: 'text_delta', delta: '，世界' })
      onEvent({ type: 'done', text: '你好，世界', total_turns: 1 })
      return 'sess-2'
    })

    await useAppStore.getState().sendMessage('hi')

    const state = useAppStore.getState()
    expect(state.messages).toHaveLength(2)
    expect(state.messages[0]).toMatchObject({ role: 'user', content: 'hi' })
    expect(state.messages[1]).toMatchObject({ role: 'assistant', content: '你好，世界' })
    expect(state.pendingActions).toHaveLength(1)
    expect(state.pendingActions[0].id).toBe('act-1')
    expect(state.toolHistory).toHaveLength(1)
    expect(state.toolHistory[0]).toMatchObject({ tool: 'bash', status: 'done', output: 'ok', duration_ms: 12 })
    expect(state.liveText).toBe('')
    expect(state.isStreaming).toBe(false)
    expect(state.isLoading).toBe(false)
    expect(state.currentStatus).toBe('完成，共 1 轮')
    expect(state.sessionId).toBe('sess-2')
    expect(pending).toHaveBeenCalledTimes(1)
  })

  it('cancelled 事件保留已生成文本并结束流状态', async () => {
    stream.mockImplementation(async (_msg, _sid, onEvent) => {
      onEvent({ type: 'text_delta', delta: '半个回答' })
      onEvent({ type: 'cancelled', text: '半个回答' })
      return 'sess-3'
    })

    await useAppStore.getState().sendMessage('hi')

    const state = useAppStore.getState()
    expect(state.messages).toHaveLength(2)
    expect(state.messages[1].content).toBe('半个回答')
    expect(state.isStreaming).toBe(false)
    expect(state.currentStatus).toBe('已停止')
    expect(state.liveText).toBe('')
  })

  it('stream 抛错时结束流状态并 toast 错误文案', async () => {
    stream.mockRejectedValue(new Error('目标不可用'))

    await useAppStore.getState().sendMessage('hi')

    const state = useAppStore.getState()
    expect(state.isStreaming).toBe(false)
    expect(state.isLoading).toBe(false)
    expect(state.currentStatus).toBe('请求失败')
    expect(toast.error).toHaveBeenCalledWith('目标不可用')
  })

  it('流式进行中重复发送被忽略', async () => {
    let resolveStream: (value: string) => void = () => {}
    stream.mockImplementation(() => new Promise<string>((resolve) => { resolveStream = resolve }))

    const first = useAppStore.getState().sendMessage('one')
    expect(stream).toHaveBeenCalledTimes(1)
    await useAppStore.getState().sendMessage('two')
    expect(stream).toHaveBeenCalledTimes(1)
    resolveStream('sess-4')
    await first
  })

  it('compaction 事件更新当前状态文案（不落消息）', async () => {
    stream.mockImplementation(async (_msg, _sid, onEvent) => {
      onEvent({ type: 'compaction', phase: 'started', window: 2, before: 30000 })
      onEvent({ type: 'compaction', phase: 'finished', window: 2, before: 30000, after: 8000 })
      onEvent({ type: 'done', text: 'ok', total_turns: 2 })
      return 'sess-5'
    })
    await useAppStore.getState().sendMessage('hi')
    const state = useAppStore.getState()
    expect(state.messages).toHaveLength(2)
    expect(state.currentStatus).toBe('完成，共 2 轮')
  })
})
