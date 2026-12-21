import { describe, expect, it } from 'vitest'
import {
  DEFAULT_VIEW,
  VIEW_IDS,
  VIEW_PATHS,
  pathForView,
  viewFromPath,
  viewFromSearch,
} from '../routes'

describe('routes', () => {
  it('每个页面都有唯一路径且可往返解析', () => {
    expect(VIEW_IDS).toHaveLength(12)
    const paths = new Set(VIEW_IDS.map((id) => VIEW_PATHS[id]))
    expect(paths.size).toBe(12)
    for (const id of VIEW_IDS) {
      expect(viewFromPath(pathForView(id))).toBe(id)
    }
  })

  it('尾斜杠与未知路径', () => {
    expect(viewFromPath('/tasks/')).toBe('tasks')
    expect(viewFromPath('/nope')).toBeNull()
    expect(pathForView(DEFAULT_VIEW)).toBe('/chat')
  })

  it('兼容旧 ?view= 参数', () => {
    expect(viewFromSearch('?view=eval')).toBe('eval')
    expect(viewFromSearch('?view=unknown')).toBeNull()
    expect(viewFromSearch('')).toBeNull()
  })
})
