import { beforeEach, describe, expect, it, vi } from 'vitest'

const { errorMock } = vi.hoisted(() => ({ errorMock: vi.fn() }))

vi.mock('element-plus', () => ({ ElMessage: { error: errorMock } }))

const importHttp = async () => import('../index.js')
const importAuth = async () => import('../../composables/useAuth.js')

const rejectWithStatus = (status, detail) => (config) =>
  Promise.reject({
    config,
    response: { status, data: { detail } },
    message: 'Request failed',
    name: 'AxiosError',
  })

describe('API 请求拦截器', () => {
  let http
  let auth

  beforeEach(async () => {
    vi.resetModules()
    localStorage.clear()
    errorMock.mockClear()
    const api = await importHttp()
    http = api.default
    auth = await importAuth()
  })

  it('登录后自动附带 Bearer 令牌', async () => {
    auth.setAuth({ token: 't-123', user: { id: 1, username: 'alice' } })
    let captured = null
    http.defaults.adapter = async (config) => {
      captured = config
      return { data: { items: [] }, status: 200, statusText: 'OK', headers: {}, config }
    }
    await http.get('/students')
    expect(captured.headers.Authorization).toBe('Bearer t-123')
  })

  it('携带失效令牌收到 401 时清理本地登录态并提示重新登录', async () => {
    auth.setAuth({ token: 'old-token', user: { id: 1, username: 'alice' } })
    http.defaults.adapter = rejectWithStatus(401, '登录已失效，请重新登录')
    await expect(http.get('/students')).rejects.toBeTruthy()
    expect(auth.authState.token).toBe('')
    expect(auth.authState.user).toBeNull()
    expect(localStorage.getItem('auth_token')).toBeNull()
    expect(errorMock).toHaveBeenCalledWith('登录已失效，请重新登录')
  })

  it('登录接口 401 展示后端提示且不误清其他状态', async () => {
    http.defaults.adapter = rejectWithStatus(401, '用户名或密码错误')
    await expect(http.post('/auth/login', { username: 'alice', password: 'x' })).rejects.toBeTruthy()
    expect(errorMock).toHaveBeenCalledWith('用户名或密码错误')
  })
})
