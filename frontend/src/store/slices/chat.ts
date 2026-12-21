import type { StateCreator } from 'zustand'
import type { AppState } from '../useAppStore'
import type { ChatSession, ToolCallRecord } from '../types'
import type { Message, PendingAction } from '../../types'
import type { StreamEvent } from '../../api'
import { chatApi, systemApi } from '../../api'

function loadChatSessions(): ChatSession[] {
  try {
    const raw = localStorage.getItem('chat_sessions')
    const parsed = raw ? JSON.parse(raw) : []
    return Array.isArray(parsed) ? parsed : []
  } catch {
    return []
  }
}

function persistChatSessions(sessions: ChatSession[]) {
  localStorage.setItem('chat_sessions', JSON.stringify(sessions.slice(0, 50)))
}

function upsertChatSession(
  sessionId: string,
  title: string,
  set: (partial: Partial<AppState>) => void,
  get: () => AppState,
) {
  const cleanTitle = title.replace(/\s+/g, ' ').trim().slice(0, 32) || '新对话'
  const existing = get().chatSessions.find((item) => item.id === sessionId)
  const next = [
    {
      id: sessionId,
      title: existing?.title && existing.title !== '新对话'
        ? existing.title
        : cleanTitle,
      updatedAt: Date.now(),
      targetId: existing?.targetId || get().activeTargetId || '',
    },
    ...get().chatSessions.filter((item) => item.id !== sessionId),
  ].sort((a, b) => b.updatedAt - a.updatedAt)
  set({ chatSessions: next })
  persistChatSessions(next)
}

function updateSessionTitle(
  sessionId: string,
  title: string,
  set: (partial: Partial<AppState>) => void,
  get: () => AppState,
) {
  upsertChatSession(sessionId, title, set, get)
}

export interface ChatSlice {
  messages: Message[]
  isLoading: boolean
  sessionId: string
  chatSessions: ChatSession[]
  fetchChatSessions: () => Promise<void>
  sendMessage: (msg: string) => Promise<void>
  fetchMessages: () => Promise<void>
  resetMessages: () => Promise<void>
  newChat: () => void
  switchChat: (sessionId: string) => Promise<void>
  renameChat: (sessionId: string, title: string) => Promise<void>
  deleteChat: (sessionId: string) => Promise<void>

  isStreaming: boolean
  currentTurn: number
  toolHistory: ToolCallRecord[]
  liveText: string
  currentStatus: string
  streamAbortController: AbortController | null
  stopStreaming: () => void
}

export const createChatSlice: StateCreator<AppState, [['zustand/immer', never]], [], ChatSlice> = (set, get) => ({
  messages: [],
  isLoading: false,
  sessionId: localStorage.getItem('session_id') || '',
  chatSessions: loadChatSessions(),
  fetchChatSessions: async () => {
    try {
      const res = await chatApi.sessions()
      const local = get().chatSessions
      const merged = (res.sessions || []).map((session) => {
        const existing = local.find((item) => item.id === session.id)
        return {
          id: session.id,
          title: existing?.title || session.title || '新对话',
          updatedAt: session.updated_at * 1000,
          targetId: session.target_id || existing?.targetId || '',
        }
      })
      // 服务端列表是唯一事实来源：已不存在的会话不能靠本地缓存继续留在侧边栏，
      // 否则点进去只会得到一屏空白。本地只保留"标题覆盖"与离线兜底。
      const next = merged
        .sort((a, b) => b.updatedAt - a.updatedAt)
        .slice(0, 50)
      set({ chatSessions: next })
      persistChatSessions(next)

      // 当前选中的会话如果已经不存在（被删除或合并），回到空白新对话，
      // 否则页面会一直停在"什么都没加载出来"的状态。
      const current = get().sessionId
      if (current && !next.some((item) => item.id === current)) {
        localStorage.removeItem('session_id')
        set({ sessionId: '', messages: [], toolHistory: [] })
      }
    } catch {
      // Keep the local session index if server-side discovery is unavailable.
    }
  },
  isStreaming: false,
  currentTurn: 0,
  toolHistory: [],
  liveText: '',
  currentStatus: '',
  streamAbortController: null,
  fetchMessages: async () => {
    const sessionId = get().sessionId
    if (!sessionId) return
    try {
      const res = await systemApi.messages(sessionId)
      if (!get().isStreaming) {
        set({ messages: res.messages || [] })
        const firstUser = (res.messages || []).find((item: Message) => item.role === 'user')
        if (firstUser?.content) {
          updateSessionTitle(sessionId, firstUser.content, set, get)
        }
      }
    } catch {
      // History restoration should not block the chat page from loading.
    }
  },

  sendMessage: async (msg: string) => {
    if (!msg.trim() || get().isStreaming) return
    const userMsg: Message = { role: 'user', content: msg, timestamp: Date.now() }
    set((s) => ({
      messages: [...s.messages, userMsg],
      isStreaming: true,
      isLoading: true,
      toolHistory: [],
      liveText: '',
      currentStatus: '准备中...',
      currentTurn: 0,
    }))
    if (get().sessionId) {
      updateSessionTitle(get().sessionId, msg, set, get)
    }

    const controller = new AbortController()
    set({ streamAbortController: controller })

    try {
      const nextSessionId = await chatApi.stream(
        msg,
        get().sessionId,
        (event: StreamEvent) => {
          switch (event.type) {
            case 'pending_action':
              set((state) => {
                const pending = event.pending_action
                if (!pending) {
                  state.currentStatus = '已生成待审批动作'
                  return
                }
                const nextAction = pending as PendingAction
                if (!state.pendingActions.some((item) => item.id === nextAction.id)) {
                  state.pendingActions.push(nextAction)
                }
                state.currentStatus = `待审批：${pending.title}`
              })
              break
            case 'status':
              set({ currentStatus: event.message || '', currentTurn: event.turn || 0 })
              break
            case 'thinking':
              set({ currentStatus: `第 ${event.turn} 轮：思考中...` })
              break
            case 'tool_use':
              set((state) => {
                state.toolHistory.push({
                  turn: event.turn!,
                  tool: event.tool!,
                  input: event.input,
                  status: 'running',
                })
                state.currentStatus = `正在调用 ${event.tool}`
              })
              break
            case 'tool_result':
              set((state) => {
                const record = state.toolHistory.find(
                  (t) => t.turn === event.turn && t.tool === event.tool
                )
                if (record) {
                  record.output = event.output
                  record.duration_ms = event.duration_ms
                  record.status = 'done'
                }
                state.currentStatus = `${event.tool} 完成 (${event.duration_ms}ms)`
              })
              break
            case 'compaction':
              set({
                currentStatus:
                  event.phase === 'started'
                    ? `第 ${event.window ?? 1} 次压缩上下文（当前 ${event.before ?? 0} 字符）…`
                    : `上下文已压缩：${event.before ?? 0} → ${event.after ?? 0} 字符`,
              })
              break
            case 'text_delta':
              set((state) => {
                state.liveText += event.delta ?? ''
              })
              break
            case 'error':
              set({ currentStatus: `错误: ${event.message}` })
              break
            case 'done':
              set((state) => {
                state.messages.push({
                  role: 'assistant',
                  content: event.text || state.liveText,
                  timestamp: Date.now(),
                })
                state.liveText = ''
                state.isStreaming = false
                state.isLoading = false
                state.currentStatus = `完成，共 ${event.total_turns} 轮`
              })
              void get().fetchPendingActions()
              break
            case 'cancelled':
              set((state) => {
                if (event.text) {
                  state.messages.push({
                    role: 'assistant',
                    content: event.text,
                    timestamp: Date.now(),
                  })
                }
                state.liveText = ''
                state.isStreaming = false
                state.isLoading = false
                state.currentStatus = '已停止'
              })
              break
          }
        },
        (sessionId) => {
          if (sessionId) {
            upsertChatSession(sessionId, msg, set, get)
          }
          if (sessionId && sessionId !== get().sessionId) {
            localStorage.setItem('session_id', sessionId)
            set({ sessionId })
          }
        },
        get().activeTargetId,
        controller.signal,
      )
      if (nextSessionId && nextSessionId !== get().sessionId) {
        localStorage.setItem('session_id', nextSessionId)
        set({ sessionId: nextSessionId })
      }
      if (nextSessionId) {
        upsertChatSession(nextSessionId, msg, set, get)
      }
    } catch (e: any) {
      if (e?.name !== 'AbortError') {
        set({ isStreaming: false, isLoading: false, currentStatus: '请求失败' })
        get().showToast('error', e.message || '发送失败')
      }
    } finally {
      set({ streamAbortController: null })
    }
  },

  stopStreaming: () => {
    const sessionId = get().sessionId
    const ctrl = get().streamAbortController
    if (sessionId) {
      systemApi.cancel(sessionId).catch(() => {
        // The local abort still stops the visible stream if cancellation fails.
      })
    }
    if (ctrl) ctrl.abort()
    set({ isStreaming: false, isLoading: false, currentStatus: '已停止' })
  },
  resetMessages: async () => {
    try {
      await systemApi.reset(get().sessionId)
      set({ messages: [] })
      get().showToast('success', '对话已重置')
    } catch (e: any) {
      get().showToast('error', e.message || '重置失败')
    }
  },
  newChat: () => {
    if (get().isStreaming) {
      get().stopStreaming()
    }
    set({
      sessionId: '',
      messages: [],
      liveText: '',
      currentStatus: '',
      currentTurn: 0,
      toolHistory: [],
      isStreaming: false,
      isLoading: false,
      pendingActions: [],
    })
    localStorage.removeItem('session_id')
  },

  switchChat: async (sessionId) => {
    if (!sessionId || sessionId === get().sessionId) return
    if (get().isStreaming) {
      get().stopStreaming()
    }
    set({
      sessionId,
      messages: [],
      liveText: '',
      currentStatus: '正在加载会话...',
      currentTurn: 0,
      toolHistory: [],
    })
    localStorage.setItem('session_id', sessionId)
    await get().fetchMessages()
    await get().fetchTargets()
    await get().fetchPendingActions()
    set({ currentStatus: '' })
  },

  deleteChat: async (sessionId) => {
    systemApi.reset(sessionId).catch(() => {
      // Local removal still works if the backend session has expired.
    })
    const next = get().chatSessions.filter((item) => item.id !== sessionId)
    set({ chatSessions: next })
    persistChatSessions(next)
    if (get().sessionId === sessionId) {
      get().newChat()
    }
  },

  renameChat: async (sessionId, title) => {
    const clean = title.replace(/\s+/g, ' ').trim().slice(0, 64)
    if (!clean) return
    try {
      await chatApi.renameSession(sessionId, clean)
    } catch (e: any) {
      get().showToast('error', e.message || '重命名失败')
      return
    }
    // 就地更新标题，不改变列表顺序
    const next = get().chatSessions.map((item) =>
      item.id === sessionId ? { ...item, title: clean } : item
    )
    set({ chatSessions: next })
    persistChatSessions(next)
  },
})
