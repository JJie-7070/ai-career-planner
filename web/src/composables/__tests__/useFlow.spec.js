import { beforeEach, describe, expect, it, vi } from 'vitest'

describe('useFlow 主链路流程状态', () => {
  beforeEach(() => {
    sessionStorage.clear()
    vi.resetModules()
  })

  it('setFlow 合并字段并同步到 sessionStorage', async () => {
    const { flow, setFlow } = await import('../useFlow.js')
    setFlow({ student_id: 6, job_code: 'J1' })
    setFlow({ match_done: true })
    expect(flow.student_id).toBe(6)
    expect(flow.job_code).toBe('J1')
    expect(flow.match_done).toBe(true)
    const saved = JSON.parse(sessionStorage.getItem('career_flow'))
    expect(saved).toMatchObject({ student_id: 6, job_code: 'J1', match_done: true })
  })

  it('clearFlow 清空响应式字段与存储，避免切换学生后状态残留', async () => {
    const { flow, setFlow, clearFlow } = await import('../useFlow.js')
    setFlow({ student_id: 5, report_done: true })
    clearFlow()
    expect(Object.keys(flow)).toHaveLength(0)
    expect(sessionStorage.getItem('career_flow')).toBeNull()
  })
})
