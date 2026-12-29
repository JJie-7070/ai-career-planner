// 画像读取失败提示：区分“未登录”“账号不匹配”“画像确实失效”，避免未登录误报画像失效
import { authState } from '../composables/useAuth'

export function describeProfileAccessError(err, fallbackMessage = '原学生画像已失效，请重新生成画像') {
  const status = Number(err?.response?.status || 0)
  const loggedIn = Boolean(authState.token)
  if (!loggedIn || status === 401) {
    return {
      kind: 'anonymous',
      message: '当前未登录，该画像属于登录账号，登录后才能查看',
      action: { label: '去登录', kind: 'login' },
    }
  }
  if (status === 403) {
    return {
      kind: 'forbidden',
      message: '该画像不属于当前账号，请切换账号或重新生成画像',
      action: { label: '切换账号', kind: 'login', switching: true },
    }
  }
  return {
    kind: 'invalid',
    message: fallbackMessage,
    action: { label: '前往学生画像', to: '/student' },
  }
}
