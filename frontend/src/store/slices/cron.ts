import type { StateCreator } from 'zustand'
import type { AppState } from '../useAppStore'
import type { CronJob } from '../../types'
import { cronApi } from '../../api'

export interface CronSlice {
  cronJobs: CronJob[]
  fetchCronJobs: () => Promise<void>
  createCronJob: (j: Partial<CronJob>) => Promise<void>
  deleteCronJob: (id: string) => Promise<void>
}

export const createCronSlice: StateCreator<AppState, [['zustand/immer', never]], [], CronSlice> = (set, get) => ({
  cronJobs: [],
  fetchCronJobs: async () => {
    try {
      const res = await cronApi.list()
      set({ cronJobs: res.jobs || [] })
    } catch (e: any) {
      set({ cronJobs: [] })
      get().showToast('error', e.message || '加载定时任务失败')
    }
  },
  createCronJob: async (j) => {
    try {
      await cronApi.create(j)
      await get().fetchCronJobs()
      get().showToast('success', '定时任务创建成功')
    } catch (e: any) {
      get().showToast('error', e.message || '创建失败')
    }
  },
  deleteCronJob: async (id) => {
    try {
      await cronApi.remove(id)
      await get().fetchCronJobs()
      get().showToast('success', '定时任务已删除')
    } catch (e: any) {
      get().showToast('error', e.message || '删除失败')
    }
  },
})
