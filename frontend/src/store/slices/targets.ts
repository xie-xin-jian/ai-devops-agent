import type { StateCreator } from 'zustand'
import type { AppState } from '../useAppStore'
import type { Target } from '../../types'
import { targetApi } from '../../api'

export interface TargetsSlice {
  targets: Target[]
  activeTargetId: string
  fetchTargets: () => Promise<void>
  createTarget: (payload: Partial<Target>) => Promise<Target>
  updateTarget: (targetId: string, payload: Partial<Target>) => Promise<Target>
  activateTarget: (targetId: string) => Promise<void>
  deleteTarget: (targetId: string) => Promise<void>
}

export const createTargetsSlice: StateCreator<AppState, [['zustand/immer', never]], [], TargetsSlice> = (set, get) => ({
  targets: [],
  activeTargetId: '',
  fetchTargets: async () => {
    try {
      const res = await targetApi.list(get().sessionId)
      const activeTargetId = res.active_target_id || ''
      set({
        targets: res.targets || [],
        activeTargetId,
      })
    } catch {
      set({ targets: [] })
    }
  },

  createTarget: async (payload) => {
    const target = await targetApi.create(payload)
    set((state) => ({
      targets: [...state.targets, target].sort((a, b) => a.name.localeCompare(b.name)),
    }))
    return target
  },

  updateTarget: async (targetId, payload) => {
    const target = await targetApi.update(targetId, payload)
    set((state) => ({
      targets: state.targets
        .map((item) => (item.id === targetId ? target : item))
        .sort((a, b) => a.name.localeCompare(b.name)),
    }))
    return target
  },

  activateTarget: async (targetId) => {
    if (!targetId) {
      set({ activeTargetId: '', currentStatus: '未选择运维项目' })
      return
    }
    const result = await targetApi.activate(targetId, get().sessionId)
    if (result.session_id && result.session_id !== get().sessionId) {
      localStorage.setItem('session_id', result.session_id)
      set({ sessionId: result.session_id })
    }
    set({
      activeTargetId: targetId,
      currentStatus: `当前项目：${result.target.name}`,
    })
  },

  deleteTarget: async (targetId) => {
    await targetApi.remove(targetId)
    set((state) => ({
      targets: state.targets.filter((target) => target.id !== targetId),
      activeTargetId: state.activeTargetId === targetId ? '' : state.activeTargetId,
    }))
  },

})
