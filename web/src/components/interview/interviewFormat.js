// 模拟面试展示层工具：维度常量、分数配色、作答过程指标、历史同岗位趋势。
export const DIMENSIONS = ['专业准确性', '项目深度', '表达结构', '岗位契合度']

export const scoreColor = (v) => (v >= 80 ? '#67c23a' : v >= 60 ? '#e6a23c' : '#f56c6c')

// 语音作答参考指标（不计入评分）：仅对足够长的作答计算语速与填充词。
export const processStats = (t) => {
  const text = String(t.answer_text || '')
  const duration = Number(t.duration_s || 0)
  if (t.skipped || duration < 3 || text.replace(/\s/g, '').length < 10) return null
  const chars = text.replace(/\s/g, '').length
  const rate = Math.round((chars / duration) * 60)
  const fillers = (text.match(/(嗯|啊|额|呃|那个|就是说|然后呢)/g) || []).length
  return {
    rate,
    fillers,
    text: `语音作答参考指标（不计入评分）：语速约 ${rate} 字/分钟，口头禅/填充词约 ${fillers} 次。`,
  }
}

// 同岗位历史面试趋势：按时间升序算相邻分差，取最近 6 条并倒序展示（最新在前）。
export const buildTrendRows = (history, current) => {
  if (!current?.evaluation) return []
  const rows = (history || []).filter(
    (h) =>
      h.job_code === current.job_code &&
      h.status === 'finished' &&
      h.overall_score !== null &&
      h.overall_score !== undefined
  )
  const asc = [...rows].sort(
    (a, b) =>
      String(a.created_at || '').localeCompare(String(b.created_at || '')) ||
      Number(a.session_id) - Number(b.session_id)
  )
  return asc
    .map((r, i) => {
      const prev = i > 0 ? asc[i - 1] : null
      const delta =
        prev && prev.overall_score != null && r.overall_score != null
          ? Number(r.overall_score) - Number(prev.overall_score)
          : null
      return { ...r, delta }
    })
    .slice(-6)
    .reverse()
}
