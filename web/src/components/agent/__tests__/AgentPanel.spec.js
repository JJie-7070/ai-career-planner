import { nextTick } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  history: vi.fn(),
  sessions: vi.fn(),
  chat: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.push }),
}))
vi.mock('element-plus', () => ({
  ElMessage: { warning: vi.fn(), info: vi.fn(), success: vi.fn() },
  ElMessageBox: { confirm: vi.fn() },
}))
vi.mock('../../../api', () => ({
  agentConfirm: vi.fn(),
  agentChat: mocks.chat,
  agentHistory: mocks.history,
  agentRenameSession: vi.fn(),
  agentSessions: mocks.sessions,
  uploadAgentAttachment: vi.fn(),
}))
vi.mock('../../../api/sse', () => ({ readSse: vi.fn() }))

import AgentPanel from '../AgentPanel.vue'

const stubs = {
  'el-input': {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<textarea :value="modelValue" />',
  },
  'el-button': {
    props: ['disabled'],
    template: '<button :disabled="disabled"><slot /></button>',
  },
  'el-icon': { template: '<span><slot /></span>' },
  'el-progress': { template: '<span />' },
  Document: { template: '<span />' },
  UploadFilled: { template: '<span />' },
  Upload: { template: '<span />' },
  Promotion: { template: '<span />' },
  VideoPause: { template: '<span />' },
  ArrowDown: { template: '<span />' },
  Edit: { template: '<span />' },
}

const mountPanel = (props = { studentId: null }) =>
  mount(AgentPanel, {
    props,
    global: { stubs },
  })

const fireDrag = async (el, type, files = []) => {
  const ev = new Event(type, { bubbles: true, cancelable: true })
  Object.defineProperty(ev, 'dataTransfer', {
    value: { types: ['Files'], files, dropEffect: '' },
  })
  el.dispatchEvent(ev)
  await nextTick()
}

describe('AgentPanel 拖入简历与附件占位', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    mocks.push.mockReset()
    mocks.history.mockReset()
    mocks.sessions.mockReset()
    mocks.chat.mockReset()
  })

  it('拖入简历文件显示投放遮罩，松开后展示明显的附件卡片并可直接发送', async () => {
    const wrapper = mountPanel()
    const root = wrapper.find('.ap').element

    await fireDrag(root, 'dragenter')
    expect(wrapper.find('.ap-drop-mask').exists()).toBe(true)
    expect(wrapper.text()).toContain('松开即可上传简历')

    const file = new File(['resume'], '简历_测试.pdf', { type: 'application/pdf' })
    await fireDrag(root, 'drop', [file])
    expect(wrapper.find('.ap-drop-mask').exists()).toBe(false)
    expect(wrapper.find('.ap-attach-chip').exists()).toBe(true)
    expect(wrapper.text()).toContain('已选择简历')
    expect(wrapper.text()).toContain('简历_测试.pdf')
    // 仅选择附件、未输入文字时也可点击发送
    const sendBtn = wrapper.find('.ap-send-btn')
    expect(sendBtn.exists()).toBe(true)
    expect(sendBtn.attributes('disabled')).toBeUndefined()
  })

  it('拖入不支持的文件类型时不生成附件卡片', async () => {
    const wrapper = mountPanel()
    const root = wrapper.find('.ap').element
    const bad = new File(['x'], '说明.txt', { type: 'text/plain' })
    await fireDrag(root, 'drop', [bad])
    expect(wrapper.find('.ap-attach-chip').exists()).toBe(false)
  })
})

describe('AgentPanel 历史重放与预测提问交互', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    mocks.push.mockReset()
    mocks.history.mockReset()
    mocks.sessions.mockReset()
    mocks.chat.mockReset()
    localStorage.setItem('agent_session_id', '9')
    mocks.sessions.mockResolvedValue({ items: [{ id: 9 }] })
    mocks.history.mockResolvedValue({
      title: '帮我推荐岗位',
      session: { status: 'done' },
      messages: [
        { role: 'user', content: '帮我推荐两个适合我的岗位' },
        {
          role: 'assistant',
          content: '',
          tool_calls: [{ id: 'c1', name: 'get_match_detail', arguments: '{}' }],
        },
        {
          role: 'tool',
          tool_name: 'get_match_detail',
          card_type: 'match',
          display: 'silent',
          payload: { status: 'done', 岗位: 'Agent开发工程师', 总分: 65.4 },
        },
        {
          role: 'assistant',
          content: '根据匹配结果，建议为这个岗位生成一份生涯报告。',
          tool_calls: [{ id: 'c2', name: 'create_report', arguments: '{}' }],
        },
        {
          role: 'tool',
          tool_name: 'create_report',
          card_type: 'report',
          display: 'card',
          payload: { status: 'done', 报告id: 3, complete: true },
        },
        {
          role: 'assistant',
          content: '### 推荐结果\n\nAgent开发工程师更匹配。',
          meta: {
            predictions: ['帮我对比这两个岗位的差距', '把第一个岗位生成生涯报告', '还需要补哪些技能'],
            routes: [{ label: '查看得分依据', route: '/match?match_id=12' }],
          },
        },
      ],
    })
  })

  it('重放分段正文、预测提问与快捷跳转，信息类卡片不重放，动作类卡片保留', async () => {
    const wrapper = mountPanel({ studentId: 7 })
    await flushPromises()
    await nextTick()

    expect(wrapper.text()).toContain('推荐结果')
    expect(wrapper.text()).toContain('Agent开发工程师更匹配')
    // 写操作前的分析说明随历史重放保留
    expect(wrapper.text()).toContain('建议为这个岗位生成一份生涯报告')
    // 信息类工具（silent）不重放卡片
    expect(wrapper.find('.tc-head').text()).toContain('生涯报告')
    expect(wrapper.text()).not.toContain('人岗匹配 · Agent开发工程师')

    const predictItems = wrapper.findAll('.ap-predict-item')
    expect(predictItems.length).toBe(3)
    expect(predictItems[0].find('.ap-predict-fill').attributes('title')).toBe('填入对话框')
    expect(predictItems[0].find('.ap-predict-send').attributes('title')).toBe('立即发送')
    expect(wrapper.find('.ap-routes').text()).toContain('查看得分依据')

    // 点击预测提问正文/“填入对话框”：只填入输入框，不发送
    await predictItems[0].find('.ap-predict-main').trigger('click')
    await nextTick()
    const textarea = wrapper.find('textarea').element
    expect(textarea.value).toBe('帮我对比这两个岗位的差距')
    expect(mocks.chat).not.toHaveBeenCalled()

    // 点击“立即发送”箭头：直接发送该预测提问
    mocks.chat.mockResolvedValue({ ok: true })
    await predictItems[1].find('.ap-predict-send').trigger('click')
    await flushPromises()
    expect(mocks.chat).toHaveBeenCalledTimes(1)
    expect(mocks.chat.mock.calls[0][0].message).toBe('把第一个岗位生成生涯报告')

    // 点击快捷跳转：执行路由跳转
    await wrapper.find('.ap-route-btn').trigger('click')
    expect(mocks.push).toHaveBeenCalledWith('/match?match_id=12')
  })

  it('无画像会话返回工作台时也能恢复历史回答与预测提问', async () => {
    mocks.history.mockResolvedValue({
      title: '怎么生成画像',
      session: { status: 'done' },
      messages: [
        { role: 'user', content: '怎么生成画像' },
        {
          role: 'assistant',
          content: '点输入框右下角「上传简历」即可生成画像。',
          meta: {
            predictions: ['上传简历后能识别哪些信息', '手动填写需要填什么', '建好后能做什么'],
            routes: [{ label: '我的画像', route: '/student' }],
          },
        },
      ],
    })
    const wrapper = mountPanel({ studentId: null })
    await flushPromises()
    await nextTick()

    expect(wrapper.text()).toContain('点输入框右下角')
    expect(wrapper.findAll('.ap-predict-item').length).toBe(3)
    expect(wrapper.find('.ap-route-btn').text()).toBe('我的画像')
    expect(mocks.sessions).not.toHaveBeenCalled()
  })
})
