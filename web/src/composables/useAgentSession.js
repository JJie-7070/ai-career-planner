import { ref } from 'vue'

// Agent 会话全局状态（工作台第二批改造）：
// AgentPanel（执行侧）与 App.vue 侧边栏历史区（入口侧）共享。
// activeSessionId —— 当前会话 ID（null = 新会话），同步 localStorage 供刷新恢复
// sessionAction   —— 侧边栏 → AgentPanel 的操作指令（switch/new），AgentPanel 消费后置 null
// sessionsVersion —— 会话列表变更计数，侧边栏 watch 它重拉列表
export const activeSessionId = ref(null)
export const activeSessionTitle = ref('')

export const sessionAction = ref(null)
let actionSeq = 0

export const sessionsVersion = ref(0)

export function setActiveSession(id) {
  activeSessionId.value = id || null
  if (activeSessionId.value) {
    localStorage.setItem('agent_session_id', String(activeSessionId.value))
  } else {
    localStorage.removeItem('agent_session_id')
  }
}

export function requestSessionAction(type, id = null) {
  actionSeq += 1
  sessionAction.value = { seq: actionSeq, type, id }
}

export function touchSessions() {
  sessionsVersion.value += 1
}
