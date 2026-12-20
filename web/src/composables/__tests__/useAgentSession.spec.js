import { beforeEach, describe, expect, it, vi } from 'vitest'

describe('useAgentSession 会话共享状态', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.resetModules()
  })

  it('setActiveSession 持久化当前会话并在清空时移除', async () => {
    const { activeSessionId, setActiveSession } = await import('../useAgentSession.js')
    setActiveSession(12)
    expect(activeSessionId.value).toBe(12)
    expect(localStorage.getItem('agent_session_id')).toBe('12')
    setActiveSession(null)
    expect(activeSessionId.value).toBeNull()
    expect(localStorage.getItem('agent_session_id')).toBeNull()
  })

  it('requestSessionAction 生成递增序号并携带参数', async () => {
    const { sessionAction, requestSessionAction } = await import('../useAgentSession.js')
    requestSessionAction('switch', 8)
    const first = sessionAction.value
    expect(first).toMatchObject({ type: 'switch', id: 8 })
    requestSessionAction('new')
    expect(sessionAction.value.seq).toBe(first.seq + 1)
    expect(sessionAction.value).toMatchObject({ type: 'new', id: null })
  })

  it('touchSessions 递增版本号触发侧栏重拉列表', async () => {
    const { sessionsVersion, touchSessions } = await import('../useAgentSession.js')
    const before = sessionsVersion.value
    touchSessions()
    expect(sessionsVersion.value).toBe(before + 1)
  })
})
