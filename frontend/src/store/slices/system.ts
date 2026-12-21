import type { StateCreator } from 'zustand'
import type { AppState } from '../useAppStore'
import type { Tool } from '../../types'
import { systemApi } from '../../api'

let toastId = 0

export interface SystemSlice {
  tools: Tool[]
  fetchTools: () => Promise<void>

  health: { ok: boolean; workdir: string }
  checkHealth: () => Promise<void>

  toast: { id: number; type: 'success' | 'error' | 'info'; msg: string } | null
  showToast: (type: 'success' | 'error' | 'info', msg: string) => void
  clearToast: () => void
}

export const createSystemSlice: StateCreator<AppState, [['zustand/immer', never]], [], SystemSlice> = (set, get) => ({
  tools: [],
  fetchTools: async () => {
    try {
      const res = await systemApi.tools()
      set({ tools: res.tools || [] })
    } catch (e: any) {
      set({ tools: [] })
    }
  },
  health: { ok: false, workdir: '' },
  checkHealth: async () => {
    try {
      const res = await systemApi.health()
      set({ health: { ok: res.status === 'ok', workdir: res.workdir } })
    } catch {
      set({ health: { ok: false, workdir: '' } })
    }
  },
  toast: null,
  showToast: (type, msg) => {
    const id = ++toastId
    set({ toast: { id, type, msg } })
    setTimeout(() => {
      if (get().toast?.id === id) set({ toast: null })
    }, 3000)
  },
  clearToast: () => set({ toast: null }),
})
