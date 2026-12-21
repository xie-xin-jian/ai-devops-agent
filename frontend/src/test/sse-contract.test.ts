import { describe, expect, it } from 'vitest'
import golden from '../../../contracts/golden/events.json'
import { STREAM_EVENT_TYPES } from '../api'

describe('SSE 事件契约（contracts/golden/events.json）', () => {
  it('前端事件类型集合与后端 golden 完全一致', () => {
    const goldenTypes = golden.items.map((item) => item.type as string).sort()
    expect([...STREAM_EVENT_TYPES].sort()).toEqual(goldenTypes)
  })

  it('golden 事件类型无重复且前端标记齐全', () => {
    expect(new Set(golden.items.map((item) => item.type)).size).toBe(13)
    expect(STREAM_EVENT_TYPES).toContain('text')
    expect(STREAM_EVENT_TYPES).toContain('eval_approval')
    expect(STREAM_EVENT_TYPES).toContain('eval_exception')
  })
})
