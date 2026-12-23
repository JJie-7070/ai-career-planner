import { describe, expect, it } from 'vitest'
import { GUIDE_CONTENT, getGuideContent } from '../guideContent.js'

const ROUTES = ['workbench', 'student', 'explore', 'match', 'reports', 'prep', 'interview', 'plan']

describe('guideContent 页面提示配置', () => {
  it('覆盖全部主页面路由', () => {
    ROUTES.forEach((name) => {
      expect(GUIDE_CONTENT[name]).toBeTruthy()
      expect(GUIDE_CONTENT[name].title).toBeTruthy()
      expect(GUIDE_CONTENT[name].tips.length).toBeGreaterThan(0)
    })
  })

  it('未知路由回退到页面未找到提示', () => {
    expect(getGuideContent('unknown-route').title).toBe('页面未找到')
  })

  it('提示文案不包含内部术语与开发口吻', () => {
    const forbidden = ['写操作', '证据链', '权重', '校准', '点亮', '同步', '口径', 'LLM', 'Skill']
    const allTips = Object.values(GUIDE_CONTENT).flatMap((item) => item.tips)
    allTips.forEach((tip) => {
      forbidden.forEach((word) => expect(tip).not.toContain(word))
    })
  })

  it('模拟面试不自动展开，其余主页面自动展开', () => {
    expect(GUIDE_CONTENT.interview.autoExpand).toBe(false)
    ROUTES.filter((name) => name !== 'interview').forEach((name) => {
      expect(GUIDE_CONTENT[name].autoExpand).toBe(true)
    })
  })
})
