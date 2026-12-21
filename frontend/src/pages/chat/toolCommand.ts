/** 从工具入参中提取可用于标题栏展示的短命令/路径。 */
export function toolCommand(input?: Record<string, any>): string {
  if (!input) return ''
  const command = input.command ?? input.cmd
  if (typeof command === 'string' && command) return command
  const path = input.path
  if (typeof path === 'string' && path) return path
  if (Object.keys(input).length === 0) return ''
  return JSON.stringify(input)
}
