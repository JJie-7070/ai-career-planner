import { describe, it, expect } from 'vitest'
import { buildTrendRows, processStats, scoreColor } from '../interviewFormat'

describe('interviewFormat', () => {
  it('scoreColor 按 80/60 分档', () => {
    expect(scoreColor(85)).toBe('#67c23a')
    expect(scoreColor(60)).toBe('#e6a23c')
    expect(scoreColor(59)).toBe('#f56c6c')
  })

  it('processStats 仅在足够长且未跳过的作答上计算', () => {
    expect(processStats({ skipped: true, answer_text: 'x'.repeat(50), duration_s: 10 })).toBeNull()
    expect(processStats({ answer_text: '太短', duration_s: 10 })).toBeNull()
    const s = processStats({ answer_text: '我'.repeat(60), duration_s: 30, skipped: false })
    expect(s.rate).toBe(120)
    expect(s.text).toContain('语速约 120 字/分钟')
  })

  it('buildTrendRows 只保留同岗位已结束记录并计算相邻分差', () => {
    const current = { job_code: 'J1', evaluation: {} }
    const history = [
      { session_id: 1, job_code: 'J1', status: 'finished', overall_score: 60, created_at: '2026-01-01' },
      { session_id: 2, job_code: 'J2', status: 'finished', overall_score: 90, created_at: '2026-01-02' },
      { session_id: 3, job_code: 'J1', status: 'finished', overall_score: 70, created_at: '2026-01-03' },
      { session_id: 4, job_code: 'J1', status: 'in_progress', overall_score: null, created_at: '2026-01-04' },
    ]
    const rows = buildTrendRows(history, current)
    expect(rows.map((r) => r.session_id)).toEqual([3, 1])
    expect(rows[0].delta).toBe(10)
    expect(rows[1].delta).toBeNull()
    expect(buildTrendRows(history, { job_code: 'J1' })).toEqual([])
  })
})
