import type { StateCreator } from 'zustand'
import type { AppState } from '../useAppStore'
import type { PendingAction } from '../../types'
import { actionApi } from '../../api'

export interface PendingActionsSlice {
  pendingActions: PendingAction[]
  pendingActionBusyId: string
  fetchPendingActions: () => Promise<void>
  confirmPendingAction: (actionId: string) => Promise<void>
  cancelPendingAction: (actionId: string, reason?: string) => Promise<void>
}

export const createPendingActionsSlice: StateCreator<AppState, [['zustand/immer', never]], [], PendingActionsSlice> = (set, get) => ({
  pendingActions: [],
  pendingActionBusyId: '',
  fetchPendingActions: async () => {
    const sessionId = get().sessionId
    if (!sessionId) {
      set({ pendingActions: [] })
      return
    }
    try {
      const result = await actionApi.pending(sessionId, 'pending')
      set({
        pendingActions: [...(result.actions || [])].sort(
          (a, b) => a.created_at - b.created_at
        ),
      })
    } catch {
      // Approval discovery should not block the chat view.
    }
  },

  confirmPendingAction: async (actionId) => {
    set({ pendingActionBusyId: actionId })
    try {
      await actionApi.confirm(actionId)
      set((state) => ({
        pendingActions: state.pendingActions.filter(
          (action) => action.id !== actionId
        ),
        currentStatus: '审批已提交，Agent 继续执行...',
      }))
      if (!get().isStreaming) {
        await get().fetchMessages()
        await get().fetchPendingActions()
      }
      get().showToast('success', '命令已批准并执行')
    } catch (error: any) {
      get().showToast('error', error.message || '审批执行失败')
    } finally {
      set({ pendingActionBusyId: '' })
    }
  },

  cancelPendingAction: async (actionId, reason = 'Rejected from chat') => {
    set({ pendingActionBusyId: actionId })
    try {
      await actionApi.cancel(actionId, 'api-user', reason)
      set((state) => ({
        pendingActions: state.pendingActions.filter(
          (action) => action.id !== actionId
        ),
      }))
      get().showToast('success', '命令已拒绝')
    } catch (error: any) {
      get().showToast('error', error.message || '拒绝失败')
    } finally {
      set({ pendingActionBusyId: '' })
    }
  },
})
