import axios from 'axios'
import { ElMessage } from 'element-plus'
import { authState, clearAuth } from '../composables/useAuth'

const http = axios.create({
  baseURL: '/api',
  timeout: 60000, // 长耗时操作已异步化，普通接口 60s 足够
})

// 登录后自动附带 Bearer 令牌（SSE 的 fetch 请求单独补齐同一请求头）
http.interceptors.request.use((config) => {
  if (authState.token) {
    config.headers = { ...(config.headers || {}), Authorization: `Bearer ${authState.token}` }
  }
  return config
})

const authHeaders = (base = {}) =>
  authState.token ? { ...base, Authorization: `Bearer ${authState.token}` } : base

http.interceptors.response.use(
  (resp) => resp.data,
  (err) => {
    // 主动取消的请求（如取消语音转写）不弹全局错误提示
    if (err.code === 'ERR_CANCELED' || err.name === 'CanceledError') {
      return Promise.reject(err)
    }
    // 幂等 GET 网络抖动自动重试一次（M9）；非 GET / 已重试过 / HTTP 错误不重试
    const cfg = err.config
    const retryable =
      cfg &&
      cfg.method === 'get' &&
      !cfg.__retried &&
      ['ECONNABORTED', 'ERR_NETWORK', 'ECONNREFUSED'].includes(err.code)
    if (retryable) {
      cfg.__retried = true
      return http.request(cfg)
    }
    // 登录态失效：清理本地令牌并提示重新登录，避免旧 token 阻塞后续请求
    const status = err.response?.status
    const url = String(cfg?.url || '')
    if (status === 401 && !url.includes('/auth/login') && !url.includes('/auth/register')) {
      if (authState.token) {
        clearAuth()
        ElMessage.error('登录已失效，请重新登录')
      }
      return Promise.reject(err)
    }
    if (cfg?.silent) return Promise.reject(err)
    const detail = err.response?.data?.detail || err.message || '请求失败'
    ElMessage.error(String(detail))
    return Promise.reject(err)
  }
)

// ---------- 用户认证（P2-1） ----------
export const authRegister = (payload) => http.post('/auth/register', payload)
export const authLogin = (payload) => http.post('/auth/login', payload)
export const authMe = () => http.get('/auth/me')

// ---------- 异步任务 ----------
export const getTask = (id) => http.get(`/tasks/${id}`)

/**
 * 轮询任务直至终态（M2：真实进度回调）。
 * @param {number} taskId 任务 ID
 * @param {(task: object) => void} [onUpdate] 每次轮询的快照回调（status/progress/stage）
 * @param {object} [opts] interval 轮询间隔 ms；timeout 超时 ms
 * @returns {Promise<object>} 任务结果（result_json）
 */
export const pollTask = (taskId, onUpdate, { interval = 1500, timeout = 300000 } = {}) =>
  new Promise((resolve, reject) => {
    const started = Date.now()
    const timer = setInterval(async () => {
      try {
        const task = await getTask(taskId)
        onUpdate?.(task)
        if (task.status === 'done') {
          clearInterval(timer)
          resolve(task.result)
        } else if (task.status === 'error') {
          clearInterval(timer)
          reject(new Error(task.error || '任务执行失败'))
        } else if (Date.now() - started > timeout) {
          clearInterval(timer)
          reject(new Error('任务超时，请稍后在列表中查看结果'))
        }
      } catch (err) {
        clearInterval(timer)
        reject(err)
      }
    }, interval)
  })

// ---------- 学生画像 ----------
export const uploadResume = (file) => {
  const form = new FormData()
  form.append('file', file)
  return http.post('/students/resume', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}
export const submitProfile = (form) => http.post('/students/profile', form)
export const getStudent = (id, config = {}) => http.get(`/students/${id}`, config)
export const getStudentProgress = (id) => http.get(`/students/${id}/progress`)
export const listStudents = (keyword) =>
  http.get('/students', { params: keyword ? { keyword } : {} })
export const deleteStudent = (id) => http.delete(`/students/${id}`)
export const updateStudentRemark = (id, remark) => http.patch(`/students/${id}/remark`, { remark })
export const removeStudentSkill = (id, skill) => http.post(`/students/${id}/skills/remove`, { skill })

// ---------- 岗位画像与发展路径 ----------
export const listPortraits = (params) => http.get('/jobs/portraits', { params })
export const getPortrait = (jobCode) => http.get(`/jobs/portraits/${jobCode}`)
export const getJobPaths = (jobName) => http.get('/jobs/paths', { params: { job_name: jobName } })

// ---------- 人岗匹配 ----------
export const getWeights = () => http.get('/match/weights')
export const runMatch = (payload) => http.post('/match', payload)
export const compareMatch = (payload) => http.post('/match/compare', payload)
export const getMatchHistory = (studentId, params = {}) =>
  http.get('/match/history', { params: { student_id: studentId, ...params } })
export const getMatchHistoryById = (id) => http.get(`/match/history/${id}`)
// ---------- 生涯报告 ----------
export const createReport = (payload) => http.post('/reports', payload)
export const listReports = (studentId) =>
  http.get('/reports', { params: studentId ? { student_id: studentId } : {} })
export const getReport = (id) => http.get(`/reports/${id}`)
export const deleteReport = (id) => http.delete(`/reports/${id}`)
export const patchReport = (id, updates) => http.patch(`/reports/${id}`, updates)
export const polishReport = (id, section) =>
  http.post(`/reports/${id}/polish`, { section })
// 导出下载走 axios blob，自动附着当前登录令牌
export const downloadReportExport = (id) =>
  http.get(`/reports/${id}/export`, { responseType: 'blob' })
// 报告历史版本与对比（P2-3）
export const listReportVersions = (id) => http.get(`/reports/${id}/versions`)
export const getReportVersion = (id, versionId) => http.get(`/reports/${id}/versions/${versionId}`)
export const compareReportVersion = (id, versionId) =>
  http.get(`/reports/${id}/compare`, { params: { version_id: versionId } })

// ---------- 群体洞察（二期） ----------
export const getDemand = () => http.get('/insights/demand')
export const getSupply = () => http.get('/insights/supply')
export const getGap = (topN = 15) => http.get('/insights/gap', { params: { top_n: topN } })
export const getMatrix = (limitStudents = 50) =>
  http.get('/insights/matrix', { params: { limit_students: limitStudents } })
export const precomputeMatrix = (limitStudents = 50) =>
  http.post('/insights/matrix/precompute', null, { params: { limit_students: limitStudents } })

// ---------- 行动闭环建议（三期） ----------
export const getResumeAdvice = (payload, opts = {}) => http.post('/advice/resume', payload, { timeout: 90000, ...opts })
export const prepInterview = (payload) => http.post('/advice/interview', payload)
export const answerFeedback = (payload) => http.post('/advice/interview/answer', payload)
export const downloadCheatsheet = (taskId) =>
  http.get(`/advice/interview/${taskId}/cheatsheet`, { responseType: 'blob' })

// ---------- Agent 工作台（前端形态改造批次 2/3） ----------
// chat/confirm 返回 SSE 流（POST fetch + ReadableStream 解析），封装为原始 Response
export const agentChat = (payload, opts = {}) =>
  fetch('/api/agent/chat', {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
    signal: opts.signal,
  })
export const agentConfirm = (payload, opts = {}) =>
  fetch('/api/agent/confirm', {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
    signal: opts.signal,
  })
export const uploadAgentAttachment = (file, { sessionId, studentId, mode = 'new' } = {}) => {
  const form = new FormData()
  form.append('file', file)
  form.append('mode', mode)
  if (sessionId) form.append('session_id', String(sessionId))
  if (studentId) form.append('student_id', String(studentId))
  return http.post('/agent/attachments/resume', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}
export const agentHistory = (sessionId, studentId) =>
  http.get(`/agent/session/${sessionId}`, { params: studentId ? { student_id: studentId } : {} })
// 会话列表 / 删除（工作台第二批改造）；chat/confirm 支持传 signal 供切换会话时中断 SSE
export const agentSessions = (studentId) =>
  http.get('/agent/sessions', { params: { student_id: studentId } })
export const agentDeleteSession = (sessionId, studentId) =>
  http.delete(`/agent/sessions/${sessionId}`, { params: studentId ? { student_id: studentId } : {} })
export const agentRenameSession = (sessionId, payload) =>
  http.patch(`/agent/sessions/${sessionId}`, payload)

// ---------- 学习计划与成长对比（三期 3.3） ----------
export const createPlan = (payload) => http.post('/plans', payload, { timeout: 90000 })
export const regeneratePlan = (planId, payload) =>
  http.post(`/plans/${planId}/regenerate`, payload, { timeout: 90000 })
export const listPlans = (studentId) => http.get('/plans', { params: { student_id: studentId } })
export const getPlan = (planId) => http.get(`/plans/${planId}`)
export const addPlanTask = (planId, payload) => http.post(`/plans/${planId}/tasks`, payload)
export const appendInterviewTasks = (planId, payload) =>
  http.post(`/plans/${planId}/tasks/from-interview`, payload, { timeout: 90000 })
export const patchPlanTask = (planId, taskId, status) =>
  http.patch(`/plans/${planId}/tasks/${taskId}`, { status })
export const updatePlan = (planId, payload) => http.patch(`/plans/${planId}`, payload)
export const updatePlanTask = (planId, taskId, payload) =>
  http.patch(`/plans/${planId}/tasks/${taskId}`, payload)
export const deletePlanTask = (planId, taskId) => http.delete(`/plans/${planId}/tasks/${taskId}`)
export const deletePlan = (planId) => http.delete(`/plans/${planId}`)
export const reactivatePlan = (planId) => http.post(`/plans/${planId}/reactivate`)
// 任务完成事实同步学生画像（D5，确认式确定性增量更新）
export const syncTaskProfile = (planId, taskId) => http.post(`/plans/${planId}/tasks/${taskId}/sync-profile`)
export const reuploadResume = (studentId, file) => {
  const form = new FormData()
  form.append('file', file)
  return http.post(`/students/${studentId}/re-upload`, form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}
export const getGrowth = (studentId, jobCode) =>
  http.get(`/students/${studentId}/growth`, { params: jobCode ? { job_code: jobCode } : {} })

// ---------- 简历优化 Skill（阶段 C） ----------
export const getResumeTemplates = () => http.get('/resumes/templates')
export const getResumeOverview = (studentId) =>
  http.get('/resumes/overview', { params: { student_id: studentId } })
export const uploadResumeFile = (studentId, file) => {
  const form = new FormData()
  form.append('file', file)
  return http.post('/resumes/upload', form, {
    params: { student_id: studentId },
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}
export const optimizeResume = (payload) => http.post('/resumes/optimize', payload)
export const getResumeDocuments = (studentId) =>
  http.get('/resumes/documents', { params: { student_id: studentId } })
export const getResumeDocument = (id, studentId) =>
  http.get(`/resumes/documents/${id}`, { params: { student_id: studentId } })
export const applyResumeSuggestion = (docId, index, payload) =>
  http.post(`/resumes/documents/${docId}/suggestions/${index}/apply`, payload)
export const applyResumeSuggestionsBatch = (docId, payload) =>
  http.post(`/resumes/documents/${docId}/suggestions/apply`, payload)
export const ignoreResumeSuggestion = (docId, index, studentId) =>
  http.post(`/resumes/documents/${docId}/suggestions/${index}/ignore`, null, {
    params: { student_id: studentId },
  })
export const downloadResumeDocument = (id, studentId, format = 'docx') =>
  http.get(`/resumes/documents/${id}/download`, {
    params: { student_id: studentId, format },
    responseType: 'blob',
  })
export const generateResumePdf = (id, studentId) =>
  http.post(`/resumes/documents/${id}/pdf`, null, { params: { student_id: studentId } })

// ---------- 语音模拟面试（阶段 D） ----------
export const createInterviewSession = (payload) => http.post('/interview/sessions', payload)
export const getInterviewSession = (id, studentId) =>
  http.get(`/interview/sessions/${id}`, { params: { student_id: studentId } })
export const submitInterviewAnswer = (id, studentId, payload) =>
  http.post(`/interview/sessions/${id}/answer`, payload, { params: { student_id: studentId } })
export const transcribeInterviewAudio = (id, studentId, formData, opts = {}) =>
  http.post(`/interview/sessions/${id}/transcribe`, formData, {
    params: { student_id: studentId },
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000,
    ...opts,
  })
export const nextInterviewQuestion = (id, studentId) =>
  http.post(`/interview/sessions/${id}/next`, {}, { params: { student_id: studentId } })
export const finishInterview = (id, studentId) =>
  http.post(`/interview/sessions/${id}/finish`, {}, { params: { student_id: studentId } })
export const listInterviewSessions = (studentId) =>
  http.get('/interview/sessions', { params: { student_id: studentId } })
export const deleteInterviewSession = (id, studentId) =>
  http.delete(`/interview/sessions/${id}`, { params: { student_id: studentId } })
export const getInterviewTrends = (studentId, jobCode) =>
  http.get('/interview/trends', {
    params: { student_id: studentId, ...(jobCode ? { job_code: jobCode } : {}) },
  })
export const downloadInterviewExport = (id, studentId) =>
  http.get(`/interview/sessions/${id}/export`, { params: { student_id: studentId }, responseType: 'blob' })
export const getInterviewRealtimeCapabilities = () => http.get('/interview/realtime-capabilities')
export const getInterviewRealtimeTicket = (id, studentId, feedback = 1) =>
  http.post(`/interview/sessions/${id}/realtime-ticket`, {}, {
    params: { student_id: studentId, feedback: feedback ? 1 : 0 },
  })

export default http
