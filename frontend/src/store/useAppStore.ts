import { create } from 'zustand'
import { immer } from 'zustand/middleware/immer'
import { createUiSlice, type UiSlice } from './slices/ui'
import { createChatSlice, type ChatSlice } from './slices/chat'
import { createTargetsSlice, type TargetsSlice } from './slices/targets'
import { createPendingActionsSlice, type PendingActionsSlice } from './slices/pendingActions'
import { createTasksSlice, type TasksSlice } from './slices/tasks'
import { createCronSlice, type CronSlice } from './slices/cron'
import { createMcpSlice, type McpSlice } from './slices/mcp'
import { createSkillsSlice, type SkillsSlice } from './slices/skills'
import { createSystemSlice, type SystemSlice } from './slices/system'

export type { View, ToolCallRecord, ChatSession } from './types'

export type AppState = UiSlice &
  ChatSlice &
  TargetsSlice &
  PendingActionsSlice &
  TasksSlice &
  CronSlice &
  McpSlice &
  SkillsSlice &
  SystemSlice

export const useAppStore = create<AppState>()(
  immer((...a) => ({
    ...createUiSlice(...a),
    ...createChatSlice(...a),
    ...createTargetsSlice(...a),
    ...createPendingActionsSlice(...a),
    ...createTasksSlice(...a),
    ...createCronSlice(...a),
    ...createMcpSlice(...a),
    ...createSkillsSlice(...a),
    ...createSystemSlice(...a),
  })),
)
