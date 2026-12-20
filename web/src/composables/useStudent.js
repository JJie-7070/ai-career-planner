import { ref } from 'vue'

const KEY = 'current_student_id'

function load() {
  try {
    const v = Number(localStorage.getItem(KEY))
    return Number.isInteger(v) && v > 0 ? v : null
  } catch {
    return null
  }
}

// 当前学生全局状态单例（工作台第二批改造）：
// workbench 切换器写入；侧边栏历史会话区、AgentPanel 默认值、右抽屉读取。
// 用 localStorage 而非 sessionStorage：历史会话区全局常驻，需跨标签页一致。
const initial = load()

export const currentStudentId = ref(initial)

export function setCurrentStudent(id) {
  const v = Number(id)
  currentStudentId.value = Number.isInteger(v) && v > 0 ? v : null
  if (currentStudentId.value === null) {
    localStorage.removeItem(KEY)
  } else {
    localStorage.setItem(KEY, String(currentStudentId.value))
  }
}

// 用服务端学生列表校验本地当前学生：数据清理/换环境后旧 ID 失效时自动回退到首个有效学生或清空，
// 避免残留 localStorage 触发“学生画像不存在”的 404 请求。
export function reconcileStudentList(items) {
  const ids = (items || [])
    .map((x) => Number(x && (x.student_id ?? x.id)))
    .filter((v) => Number.isInteger(v) && v > 0)
  if (ids.includes(Number(currentStudentId.value))) return currentStudentId.value
  const fallback = ids.length ? ids[0] : null
  setCurrentStudent(fallback)
  return fallback
}
