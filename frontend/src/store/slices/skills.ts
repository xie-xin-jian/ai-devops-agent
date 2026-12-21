import type { StateCreator } from 'zustand'
import type { AppState } from '../useAppStore'
import type { Skill, SkillDetail } from '../../types'
import { skillApi } from '../../api'

export interface SkillsSlice {
  skills: Skill[]
  selectedSkill: SkillDetail | null
  fetchSkills: () => Promise<void>
  fetchSkillDetail: (name: string) => Promise<void>
  clearSelectedSkill: () => void
}

export const createSkillsSlice: StateCreator<AppState, [['zustand/immer', never]], [], SkillsSlice> = (set, get) => ({
  skills: [],
  selectedSkill: null,
  fetchSkills: async () => {
    try {
      const res = await skillApi.list()
      set({ skills: res.skills || [] })
    } catch (e: any) {
      set({ skills: [] })
    }
  },
  fetchSkillDetail: async (name) => {
    try {
      const res = await skillApi.get(name)
      set({ selectedSkill: res })
    } catch (e: any) {
      set({ selectedSkill: null })
      get().showToast('error', '加载技能详情失败')
    }
  },
  clearSelectedSkill: () => set({ selectedSkill: null }),
})
