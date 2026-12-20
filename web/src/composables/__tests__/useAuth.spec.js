import { describe, it, expect, beforeEach } from 'vitest'
import { authState, clearAuth, setAuth } from '../useAuth'

describe('useAuth 登录态', () => {
  beforeEach(() => {
    clearAuth()
    localStorage.clear()
  })

  it('登录后写入状态与 localStorage', () => {
    setAuth({ token: 't-123', user: { id: 1, username: 'alice' } })
    expect(authState.token).toBe('t-123')
    expect(authState.user.username).toBe('alice')
    expect(localStorage.getItem('auth_token')).toBe('t-123')
    expect(JSON.parse(localStorage.getItem('auth_user')).username).toBe('alice')
  })

  it('退出后清空状态与存储', () => {
    setAuth({ token: 't-123', user: { id: 1, username: 'alice' } })
    clearAuth()
    expect(authState.token).toBe('')
    expect(authState.user).toBeNull()
    expect(localStorage.getItem('auth_token')).toBeNull()
    expect(localStorage.getItem('auth_user')).toBeNull()
  })
})
