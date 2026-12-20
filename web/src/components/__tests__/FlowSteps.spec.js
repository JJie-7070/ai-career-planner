import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

const { pushMock, warningMock, routeState } = vi.hoisted(() => ({
  pushMock: vi.fn(),
  warningMock: vi.fn(),
  routeState: { name: 'student' },
}))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push: pushMock }),
}))

vi.mock('element-plus', () => ({
  ElMessage: { warning: warningMock },
}))

const stepStub = {
  props: ['title', 'description', 'status'],
  template: '<button class="step" :data-status="status">{{ title }}</button>',
}

const stubs = {
  'el-steps': { template: '<div class="steps"><slot /></div>' },
  'el-step': stepStub,
}

async function mountSteps() {
  const { clearFlow, setFlow } = await import('../../composables/useFlow.js')
  clearFlow()
  return { setFlow, ...(await mountStepsRaw()) }
}

async function mountStepsRaw() {
  const FlowSteps = (await import('../FlowSteps.vue')).default
  return { wrapper: mount(FlowSteps, { global: { stubs } }) }
}

function statuses(wrapper) {
  return wrapper.findAll('.step').map((n) => n.attributes('data-status'))
}

describe('FlowSteps 主链路步骤条', () => {
  beforeEach(() => {
    pushMock.mockReset()
    warningMock.mockReset()
    routeState.name = 'student'
  })

  it('未完成学生画像时，匹配/报告页前置校验拦截并提示', async () => {
    const { wrapper, setFlow } = await mountSteps()
    routeState.name = 'student'
    await wrapper.vm.$nextTick()
    // 学生与匹配步骤处于未完成态
    const matchBtn = wrapper.findAll('.step')[2]
    await matchBtn.trigger('click')
    expect(warningMock).toHaveBeenCalledWith(expect.stringContaining('学生画像'))
    expect(pushMock).not.toHaveBeenCalled()
    setFlow({})
  })

  it('完成前置项后状态转为 success，点击可跳转', async () => {
    const { wrapper, setFlow } = await mountSteps()
    setFlow({ student_id: 6, match_done: true, report_done: true })
    routeState.name = 'match'
    await wrapper.vm.$nextTick()
    const list = statuses(wrapper)
    expect(list[0]).toBe('success') // 我的画像
    expect(list[2]).toBe('success') // 人岗匹配
    expect(list[3]).toBe('success') // 生涯报告
    const reportBtn = wrapper.findAll('.step')[3]
    await reportBtn.trigger('click')
    expect(pushMock).toHaveBeenCalledWith('/reports')
  })

  it('当前处于未完成前置的匹配页时标记为 error', async () => {
    routeState.name = 'match'
    const { wrapper } = await mountSteps()
    await wrapper.vm.$nextTick()
    expect(statuses(wrapper)[2]).toBe('error')
  })
})
