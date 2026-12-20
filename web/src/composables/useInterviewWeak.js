const PREFIX = 'interview_weak_'

// 面试演练薄弱项：统一按 学生×岗位 写入 sessionStorage；读取/清理按学生聚合所有岗位
export function interviewWeakKey(studentId, jobCode) {
  return `${PREFIX}${studentId}_${jobCode || ''}`
}

export function writeWeakSkills(studentId, jobCode, skills) {
  try {
    sessionStorage.setItem(interviewWeakKey(studentId, jobCode), JSON.stringify(skills))
  } catch {
    // 存储不可用时仅放弃持久化，不影响演练
  }
}

export function readWeakSkills(studentId) {
  if (!studentId) return []
  const prefix = `${PREFIX}${studentId}_`
  const out = []
  try {
    for (let i = 0; i < sessionStorage.length; i++) {
      const key = sessionStorage.key(i)
      if (!key || !key.startsWith(prefix)) continue
      const list = JSON.parse(sessionStorage.getItem(key) || '[]')
      for (const s of list) {
        if (s && !out.includes(s)) out.push(s)
      }
    }
  } catch {
    return out
  }
  return out
}

export function clearWeakSkills(studentId) {
  if (!studentId) return
  const prefix = `${PREFIX}${studentId}_`
  try {
    const keys = []
    for (let i = 0; i < sessionStorage.length; i++) {
      const key = sessionStorage.key(i)
      if (key && key.startsWith(prefix)) keys.push(key)
    }
    for (const key of keys) sessionStorage.removeItem(key)
  } catch {
    // 忽略存储清理失败
  }
}
