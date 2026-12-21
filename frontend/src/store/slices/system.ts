import type { StateCreator } from 'zustand'
import { toast } from 'sonner'
import type { AppState } from '../useAppStore'
import type { Tool } from '../../types'
import { systemApi } from '../../api'

export interface SystemSlice {
  tools: Tool[]
  fetchTools: () => Promise<void>

  health: { ok: boolean; workdir: string }
  checkHealth: () => Promise<void>

  showToast: (type: 'success' | 'error' | 'info', msg: string) => void
}

export const createSystemSlice: StateCreator<AppState, [['zustand/immer', never]], [], SystemSlice> = (set) => ({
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
  showToast: (type, msg) => {
    if (type === 'success') toast.success(msg)
    else if (type === 'error') toast.error(msg)
    else toast.info(msg)
  },
})
