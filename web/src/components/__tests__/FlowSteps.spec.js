import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const { pushMock, warningMock, routeState, progressMock } = vi.hoisted(() => ({
  pushMock: vi.fn(),
  warningMock: vi.fn(),
  routeState: { name: 'student', query: {} },
  progressMock: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: pushMock }),
}))

vi.mock('element-plus', () => ({
  ElMessage: { warning: warningMock },
}))

vi.mock('../../api', () => ({
  getStudentProgress: progressMock,
}))

const stepStub = {
  props: ['title', 'description', 'status'],
  template: '<button class="step" :data-status="status">{{ title }}</button>',
}

const stubs = {
  'el-steps': { template: '<div class="steps"><slot /></div>' },
  'el-step': stepStub,
}

async function mountSteps(facts = {}) {
  const { clearFlow } = await import('../../composables/useFlow.js')
  const { setCurrentStudent } = await import('../../composables/useStudent.js')
  clearFlow()
  setCurrentStudent(facts.student_id || null)
  progressMock.mockReset()
  progressMock.mockResolvedValue({
    student_id: facts.student_id || 0,
    has_profile: !!facts.has_profile,
    has_match: !!facts.has_match,
    has_report: !!facts.has_report,
  })
  const FlowSteps = (await import('../FlowSteps.vue')).default
  const wrapper = mount(FlowSteps, { global: { stubs } })
  await flushPromises()
  return { wrapper }
}

function statuses(wrapper) {
  return wrapper.findAll('.step').map((n) => n.attributes('data-status'))
}

describe('FlowSteps 核心链路步骤条（3 节点）', () => {
  beforeEach(() => {
    pushMock.mockReset()
    warningMock.mockReset()
    routeState.name = 'student'
    routeState.query = {}
  })

  it('仅渲染我的画像/人岗匹配/生涯报告三个核心节点', async () => {
    const { wrapper } = await mountSteps()
    expect(wrapper.findAll('.step').map((n) => n.text())).toEqual(['我的画像', '人岗匹配', '生涯报告'])
  })

  it('无画像时点击匹配被拦截，未完成节点不显示 error', async () => {
    const { wrapper } = await mountSteps()
    expect(statuses(wrapper)).toEqual(['process', 'wait', 'wait'])
    await wrapper.findAll('.step')[1].trigger('click')
    expect(warningMock).toHaveBeenCalledWith(expect.stringContaining('我的画像'))
    expect(pushMock).not.toHaveBeenCalled()
  })

  it('只有画像时点击报告被前置拦截，直接进入报告页显示进行中而非报错', async () => {
    const { wrapper } = await mountSteps({ student_id: 6, has_profile: true })
    expect(statuses(wrapper)).toEqual(['success', 'wait', 'wait'])
    await wrapper.findAll('.step')[2].trigger('click')
    expect(warningMock).toHaveBeenCalledWith(expect.stringContaining('人岗匹配'))
    expect(pushMock).not.toHaveBeenCalled()

    routeState.name = 'match'
    const { wrapper: direct } = await mountSteps({ student_id: 6, has_profile: true })
    // 统一生涯报告页：未生成报告时高亮“人岗匹配”节点，报告节点等待
    expect(statuses(direct)).toEqual(['success', 'process', 'wait'])
  })

  it('状态由后端事实驱动，不依赖 sessionStorage 流程状态', async () => {
    routeState.name = 'match'
    const { wrapper } = await mountSteps({ student_id: 6, has_profile: true, has_match: true, has_report: true })
    expect(statuses(wrapper)).toEqual(['success', 'success', 'success'])
    routeState.name = 'student'
    await wrapper.findAll('.step')[2].trigger('click')
    expect(pushMock).toHaveBeenCalledWith('/match')
  })
})
