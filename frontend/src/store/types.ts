export type View =
  | 'chat'
  | 'tasks'
  | 'cron'
  | 'tools'
  | 'mcp'
  | 'skills'
  | 'actions'
  | 'audit'
  | 'recovery'
  | 'sandboxes'
  | 'targets'
  | 'eval'

export interface ToolCallRecord {
  turn: number
  tool: string
  input?: Record<string, any>
  output?: string
  duration_ms?: number
  status: 'pending' | 'running' | 'done' | 'error'
}

export interface ChatSession {
  id: string
  title: string
  updatedAt: number
  targetId?: string
}
