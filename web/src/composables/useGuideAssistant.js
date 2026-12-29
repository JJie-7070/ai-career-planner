import { ref } from 'vue'

export const GUIDE_ENABLED_KEY = 'guide_assistant_enabled'
export const GUIDE_SEEN_ROUTES_KEY = 'guide_assistant_seen_routes'

const readEnabled = () => {
  try {
    return localStorage.getItem(GUIDE_ENABLED_KEY) !== '0'
  } catch {
    return true
  }
}

const enabled = ref(readEnabled())
// 页面内有右侧面板等占用右下角时，临时隐藏引导浮球，避免遮挡内容
export const guideSuppressed = ref(false)
export const setGuideSuppressed = (value) => {
  guideSuppressed.value = !!value
}

export const setGuideEnabled = (value) => {
  enabled.value = !!value
  try {
    localStorage.setItem(GUIDE_ENABLED_KEY, enabled.value ? '1' : '0')
  } catch {
    // 存储不可用时仅在当前会话生效
  }
}

// 页面级提示（如前置条件未满足）：由页面写入，机器人助手优先展示并自动展开，不阻断页面操作
export const guideNotice = ref(null)
export const setGuideNotice = (notice) => {
  if (!notice?.message) {
    guideNotice.value = null
    return
  }
  let action = null
  if (notice.action?.to) {
    action = { label: notice.action.label || '前往', to: notice.action.to }
  } else if (notice.action?.kind === 'login') {
    action = {
      label: notice.action.label || '去登录',
      kind: 'login',
      switching: !!notice.action.switching,
    }
  }
  guideNotice.value = {
    title: notice.title || '',
    message: notice.message,
    action,
  }
}
export const clearGuideNotice = () => {
  guideNotice.value = null
}

const readSeenRoutes = () => {
  try {
    const raw = sessionStorage.getItem(GUIDE_SEEN_ROUTES_KEY) || '[]'
    const arr = JSON.parse(raw)
    return Array.isArray(arr) ? arr.filter((x) => typeof x === 'string') : []
  } catch {
    return []
  }
}

// 每个页面首次进入自动提示一次：按路由记录，而不是整个会话只提示一次
export const hasAutoPrompted = (routeName) => {
  if (!routeName) return true
  return readSeenRoutes().includes(routeName)
}

export const markAutoPrompted = (routeName) => {
  if (!routeName) return
  try {
    const seen = readSeenRoutes()
    if (!seen.includes(routeName)) {
      seen.push(routeName)
      sessionStorage.setItem(GUIDE_SEEN_ROUTES_KEY, JSON.stringify(seen))
    }
  } catch {
    // 存储不可用时退化为当前会话不记忆
  }
}

export const useGuideAssistant = () => ({
  enabled,
  guideSuppressed,
  setGuideEnabled,
})
