/**
 * 路由表与旧 `?view=` 兼容层。
 *
 * 页面 id 与原 Zustand `view` 字段一一对应；URL 路径成为唯一导航真相源，
 * store 中的 `view` 仅作为向后兼容镜像（App 内按 location 同步）。
 */

export const VIEW_IDS = [
  'chat',
  'tasks',
  'cron',
  'tools',
  'mcp',
  'skills',
  'actions',
  'audit',
  'recovery',
  'sandboxes',
  'targets',
  'eval',
] as const

export type View = (typeof VIEW_IDS)[number]

export const VIEW_PATHS: Record<View, string> = {
  chat: '/chat',
  tasks: '/tasks',
  cron: '/cron',
  tools: '/tools',
  mcp: '/mcp',
  skills: '/skills',
  actions: '/actions',
  audit: '/audit',
  recovery: '/recovery',
  sandboxes: '/sandboxes',
  targets: '/targets',
  eval: '/eval',
}

export const DEFAULT_VIEW: View = 'chat'

export function pathForView(view: View): string {
  return VIEW_PATHS[view] ?? VIEW_PATHS[DEFAULT_VIEW]
}

export function viewFromPath(pathname: string): View | null {
  const clean = pathname.replace(/\/+$/, '') || '/'
  for (const view of VIEW_IDS) {
    if (VIEW_PATHS[view] === clean) return view
  }
  return null
}

/** 兼容旧链接 `/?view=tasks`，也兼容路径大小写差异。 */
export function viewFromSearch(search: string): View | null {
  const requested = new URLSearchParams(search).get('view')
  if (!requested) return null
  return (VIEW_IDS as readonly string[]).includes(requested)
    ? (requested as View)
    : null
}
