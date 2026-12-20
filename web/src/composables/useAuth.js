// 本地登录态（P2-1 最小用户体系）：token 与用户名持久化到 localStorage，
// 全局单例 reactive 供 App.vue 账号入口与 api 请求拦截器共享。
import { reactive } from 'vue'

const TOKEN_KEY = 'auth_token'
const USER_KEY = 'auth_user'

const readUser = () => {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || 'null')
  } catch {
    return null
  }
}

export const authState = reactive({
  token: localStorage.getItem(TOKEN_KEY) || '',
  user: readUser(),
})

export const setAuth = ({ token, user }) => {
  authState.token = token || ''
  authState.user = user || null
  if (authState.token) localStorage.setItem(TOKEN_KEY, authState.token)
  else localStorage.removeItem(TOKEN_KEY)
  if (authState.user) localStorage.setItem(USER_KEY, JSON.stringify(authState.user))
  else localStorage.removeItem(USER_KEY)
}

export const clearAuth = () => setAuth({ token: '', user: null })
