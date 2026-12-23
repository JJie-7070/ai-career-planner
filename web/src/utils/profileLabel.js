// 画像档案展示名：优先用备注区分同名档案，没有备注时回退专业
export const profileLabel = (s) => {
  if (!s) return '暂无画像'
  const name = s.name || `学生 ${s.student_id || ''}`
  const tag = s.remark || s.专业 || '专业未填'
  return `${name}（${tag}）`
}
