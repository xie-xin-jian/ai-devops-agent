import type { StateCreator } from 'zustand'
import type { AppState } from '../useAppStore'
import type { Task } from '../../types'
import { taskApi } from '../../api'

export interface TasksSlice {
  tasks: Task[]
  fetchTasks: () => Promise<void>
  createTask: (t: Partial<Task>) => Promise<void>
  claimTask: (id: string) => Promise<void>
  completeTask: (id: string, result?: string) => Promise<void>
  deleteTask: (id: string) => Promise<void>
}

export const createTasksSlice: StateCreator<AppState, [['zustand/immer', never]], [], TasksSlice> = (set, get) => ({
  tasks: [],
  fetchTasks: async () => {
    try {
      const res = await taskApi.list()
      const list = Array.isArray(res) ? res : (res.tasks || [])
      set({ tasks: list })
    } catch (e: any) {
      set({ tasks: [] })
      get().showToast('error', e.message || '加载任务失败')
    }
  },
  createTask: async (t) => {
    try {
      await taskApi.create(t)
      await get().fetchTasks()
      get().showToast('success', '任务创建成功')
    } catch (e: any) {
      get().showToast('error', e.message || '创建任务失败')
    }
  },
  claimTask: async (id) => {
    try {
      await taskApi.claim(id)
      await get().fetchTasks()
      get().showToast('success', '已认领任务')
    } catch (e: any) {
      get().showToast('error', e.message || '认领失败')
    }
  },
  completeTask: async (id, result) => {
    try {
      await taskApi.complete(id, result)
      await get().fetchTasks()
      get().showToast('success', '任务已完成')
    } catch (e: any) {
      get().showToast('error', e.message || '完成任务失败')
    }
  },
  deleteTask: async (id) => {
    try {
      await taskApi.remove(id)
      await get().fetchTasks()
      get().showToast('success', '任务已删除')
    } catch (e: any) {
      get().showToast('error', e.message || '删除失败')
    }
  },
})
