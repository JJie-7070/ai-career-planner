import { reactive } from 'vue'

const KEY = 'career_flow'

function load() {
  try {
    return JSON.parse(sessionStorage.getItem(KEY)) || {}
  } catch {
    return {}
  }
}

// 响应式流程状态单例（同步 sessionStorage，关闭标签页失效）
// 字段：student_id / student_name / job_code / job_name / match_done / report_done
export const flow = reactive(load())

export function setFlow(patch) {
  Object.assign(flow, patch)
  sessionStorage.setItem(KEY, JSON.stringify(flow))
}

export function clearFlow() {
  for (const k of Object.keys(flow)) delete flow[k]
  sessionStorage.removeItem(KEY)
}
