import { beforeEach, describe, expect, it } from 'vitest'
import { clearAuth, setAuth } from '../../composables/useAuth'
import { describeProfileAccessError } from '../profileAccess'

describe('describeProfileAccessError', () => {
  beforeEach(() => clearAuth())

  it('未登录访问绑定账号的画像时提示登录，而不是画像失效', () => {
    const info = describeProfileAccessError({ response: { status: 403 } })
    expect(info.kind).toBe('anonymous')
    expect(info.message).toContain('未登录')
    expect(info.action).toEqual({ label: '去登录', kind: 'login' })
  })

  it('已登录但访问其他账号画像时提示账号不匹配', () => {
    setAuth({ token: 't-1', user: { id: 1, username: 'alice' } })
    const info = describeProfileAccessError({ response: { status: 403 } })
    expect(info.kind).toBe('forbidden')
    expect(info.message).toContain('不属于当前账号')
    expect(info.action).toMatchObject({ label: '切换账号', kind: 'login', switching: true })
  })

  it('已登录且画像不存在时保留画像失效提示', () => {
    setAuth({ token: 't-1', user: { id: 1, username: 'alice' } })
    const info = describeProfileAccessError({ response: { status: 404 } }, '原学生画像已失效')
    expect(info.kind).toBe('invalid')
    expect(info.message).toBe('原学生画像已失效')
    expect(info.action).toEqual({ label: '前往学生画像', to: '/student' })
  })
})
