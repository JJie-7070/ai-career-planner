import { beforeEach, describe, expect, it, vi } from 'vitest'

describe('useGuideAssistant 全局开关与按页面首次提示', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    vi.resetModules()
  })

  it('默认开启，关闭后持久化，重新开启可恢复', async () => {
    const mod = await import('../useGuideAssistant.js')
    expect(mod.useGuideAssistant().enabled.value).toBe(true)

    mod.setGuideEnabled(false)
    expect(mod.useGuideAssistant().enabled.value).toBe(false)
    expect(localStorage.getItem(mod.GUIDE_ENABLED_KEY)).toBe('0')

    mod.setGuideEnabled(true)
    expect(mod.useGuideAssistant().enabled.value).toBe(true)
    expect(localStorage.getItem(mod.GUIDE_ENABLED_KEY)).toBe('1')
  })

  it('模块初始化读取关闭状态', async () => {
    localStorage.setItem('guide_assistant_enabled', '0')
    const mod = await import('../useGuideAssistant.js')
    expect(mod.useGuideAssistant().enabled.value).toBe(false)
  })

  it('每个页面首次进入自动提示一次，其他页面仍可提示', async () => {
    const mod = await import('../useGuideAssistant.js')
    expect(mod.hasAutoPrompted('workbench')).toBe(false)

    mod.markAutoPrompted('workbench')
    expect(mod.hasAutoPrompted('workbench')).toBe(true)
    expect(mod.hasAutoPrompted('student')).toBe(false)

    mod.markAutoPrompted('workbench')
    expect(JSON.parse(sessionStorage.getItem(mod.GUIDE_SEEN_ROUTES_KEY))).toEqual(['workbench'])

    mod.markAutoPrompted('student')
    expect(JSON.parse(sessionStorage.getItem(mod.GUIDE_SEEN_ROUTES_KEY))).toEqual(['workbench', 'student'])
  })

  it('页面级提示可写入与清除，空提示自动归一为空', async () => {
    const mod = await import('../useGuideAssistant.js')
    expect(mod.guideNotice.value).toBe(null)

    mod.setGuideNotice({
      title: '请先完成前置项',
      message: '尚未生成学生画像，请先上传简历或填写信息',
      action: { label: '前往学生画像', to: '/student' },
    })
    expect(mod.guideNotice.value.message).toContain('尚未生成学生画像')
    expect(mod.guideNotice.value.action).toEqual({ label: '前往学生画像', to: '/student' })

    mod.setGuideNotice({})
    expect(mod.guideNotice.value).toBe(null)

    mod.setGuideNotice({ message: '原画像已失效' })
    expect(mod.guideNotice.value.action).toBe(null)

    mod.setGuideNotice({
      message: '当前未登录，该画像属于登录账号，登录后才能查看',
      action: { label: '去登录', kind: 'login' },
    })
    expect(mod.guideNotice.value.action).toEqual({ label: '去登录', kind: 'login', switching: false })
    mod.clearGuideNotice()
    expect(mod.guideNotice.value).toBe(null)
  })

  it('存储不可用时安全回退为未提示', async () => {
    const spy = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('storage blocked')
    })
    const mod = await import('../useGuideAssistant.js')
    expect(mod.hasAutoPrompted('workbench')).toBe(false)
    spy.mockRestore()
  })
})
