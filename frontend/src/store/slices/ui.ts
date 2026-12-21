import type { StateCreator } from 'zustand'
import type { AppState } from '../useAppStore'
import type { View } from '../types'

function initialTheme(): 'dark' | 'light' {
  const migrated = localStorage.getItem('theme_version') === '2'
  return migrated && localStorage.getItem('theme') === 'dark'
    ? 'dark'
    : 'light'
}

export interface UiSlice {
  view: View
  setView: (v: View) => void

  theme: 'dark' | 'light'
  toggleTheme: () => void
}

export const createUiSlice: StateCreator<AppState, [['zustand/immer', never]], [], UiSlice> = (set, get) => ({
  view: 'chat',
  setView: (v) => set({ view: v }),

  theme: initialTheme(),
  toggleTheme: () => {
    const next = get().theme === 'dark' ? 'light' : 'dark'
    document.documentElement.classList.toggle('dark', next === 'dark')
    document.documentElement.classList.toggle('light', next === 'light')
    set({ theme: next })
    localStorage.setItem('theme', next)
  },
})
