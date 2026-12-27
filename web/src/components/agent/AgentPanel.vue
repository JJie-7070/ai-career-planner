<template>
  <div
    class="ap"
    :class="{ 'is-dragging-file': dragActive }"
    @dragenter.prevent="onDragEnter"
    @dragover.prevent="onDragOver"
    @dragleave.prevent="onDragLeave"
    @drop.prevent="onDropFile"
  >
    <!-- 对话标题：默认取首条用户消息，支持自定义重命名；工作台嵌入时由外层标题栏展示 -->
    <header v-if="!hideHeader" class="ap-head">
      <div class="ap-head-inner">
        <template v-if="!editingTitle">
          <span class="ap-title" :title="sessionTitle || '新对话'">{{ sessionTitle || '新对话' }}</span>
          <el-button
            v-if="sessionId"
            class="ap-title-edit"
            link
            size="small"
            title="重命名对话"
            aria-label="重命名对话"
            @click="startTitleEdit"
          >
            <el-icon><Edit /></el-icon>
          </el-button>
        </template>
        <div v-else class="ap-title-form">
          <el-input
            ref="titleInputRef"
            v-model="titleDraft"
            class="ap-title-input"
            size="small"
            maxlength="40"
            placeholder="输入对话标题，留空恢复默认"
            @keyup.enter="saveTitle"
            @keyup.esc="cancelTitleEdit"
          />
          <el-button size="small" type="primary" :loading="titleSaving" @click="saveTitle">保存</el-button>
          <el-button size="small" @click="cancelTitleEdit">取消</el-button>
        </div>
      </div>
    </header>

    <!-- 消息流（内部路由链接由 onMsgClick 统一拦截为 router.push） -->
    <div class="ap-body">
      <div ref="flowEl" class="ap-flow" @click="onMsgClick" @scroll.passive="onFlowScroll">
        <div class="ap-flow-inner">
          <div v-if="!ready" class="ap-loading">正在加载对话…</div>
          <div v-else-if="!messages.length" class="ap-empty">
            <div class="ap-empty-title">{{ studentId ? '今天想规划什么？' : '上传简历创建画像，或直接问我' }}</div>
            <div class="ap-empty-desc">
              {{ studentId
                ? '对我说目标即可，例如“帮我匹配 Java 岗”“把最合适的岗位生成报告”。'
                : '点输入框右下角“上传简历”，或直接把简历拖到这里即可生成画像；也可以到「我的画像」填写表单，或直接问平台怎么用。' }}
            </div>
          </div>
          <AgentMessage
            v-for="(m, i) in messages"
            :key="i"
            :m="m"
            :sending="sending"
            @confirm="answerConfirm"
            @prediction="applyPrediction"
            @prediction-send="sendPrediction"
            @route="runRoute"
            @pick-job="$emit('pick-job', $event)"
          />
          <div v-if="sending" class="ap-typing">AI 处理中…</div>
        </div>
      </div>
      <transition name="ap-jump">
        <button
          v-if="!autoScroll && messages.length"
          class="ap-jump-bottom"
          title="回到最新消息"
          aria-label="回到最新消息"
          @click="scrollToBottom"
        >
          <el-icon><ArrowDown /></el-icon>
        </button>
      </transition>
    </div>

    <!-- 输入区：圆角输入坞，快捷操作与发送控制收进底部工具条 -->
    <div class="ap-composer">
      <div v-if="attachmentFile" class="ap-attach-chip">
        <span class="ap-attach-badge" aria-hidden="true">
          <el-icon><Document /></el-icon>
        </span>
        <div class="ap-attach-info">
          <div class="ap-attach-title">已选择简历 · 发送后自动解析建档</div>
          <div class="ap-attach-name" :title="attachmentFile.name">
            {{ attachmentFile.name }}
            <span class="ap-attach-size">{{ formatSize(attachmentFile.size) }}</span>
          </div>
        </div>
        <button type="button" class="ap-attach-remove" @click="clearAttachment">移除</button>
      </div>
      <div class="ap-composer-box">
        <el-input
          ref="composerInput"
          v-model="draft"
          type="textarea"
          class="ap-textarea"
          :autosize="{ minRows: 1, maxRows: 5 }"
          resize="none"
          placeholder="发消息，或把简历拖到这里…"
          @keydown="onComposerKeydown"
        />
        <div class="ap-composer-foot">
          <div class="ap-quick-chips">
            <template v-if="!studentId">
              <span class="ap-chip" @click="$router.push('/student')">去我的画像</span>
              <span class="ap-chip" @click="fill('怎么生成画像？')">怎么生成画像</span>
              <span class="ap-chip" @click="fill('这个平台怎么用？')">平台怎么用</span>
            </template>
            <template v-else>
              <span class="ap-chip" @click="$router.push('/match')">发起匹配</span>
              <span class="ap-chip" @click="$router.push('/reports')">生成报告</span>
              <span class="ap-chip" @click="$router.push('/explore')">探方向</span>
              <span class="ap-chip" @click="fill('帮我匹配 Java 岗')">匹配 Java 岗</span>
              <span class="ap-chip" @click="fill('我不知道自己能投什么方向')">方向推荐</span>
            </template>
          </div>
          <div class="ap-composer-actions">
            <span class="ap-key-hint">Enter 发送 · Shift+Enter 换行</span>
            <el-button
              size="small"
              round
              class="ap-attach-trigger"
              :disabled="sending"
              title="上传简历生成或更新画像（也可直接把简历拖入）"
              @click="fileInput?.click()"
            >
              <el-icon class="ap-attach-icon"><Upload /></el-icon>上传简历
            </el-button>
            <input
              ref="fileInput"
              type="file"
              accept=".docx,.pdf"
              style="display: none"
              @change="onPickFile"
            />
            <el-button v-if="sending" class="ap-stop-btn" round @click="stopGenerating">
              <el-icon><VideoPause /></el-icon>停止生成
            </el-button>
            <el-button
              v-else
              type="primary"
              circle
              class="ap-send-btn"
              :disabled="!draft.trim() && !attachmentFile"
              title="发送"
              aria-label="发送"
              @click="send"
            >
              <el-icon><Promotion /></el-icon>
            </el-button>
          </div>
        </div>
      </div>
    </div>

    <!-- 拖入简历时的投放提示遮罩 -->
    <transition name="ap-drop">
      <div v-if="dragActive" class="ap-drop-mask">
        <div class="ap-drop-card">
          <el-icon class="ap-drop-icon"><UploadFilled /></el-icon>
          <div class="ap-drop-title">松开即可上传简历</div>
          <div class="ap-drop-desc">支持 .docx / .pdf，10MB 以内</div>
        </div>
      </div>
    </transition>
  </div>
</template>

<script setup>
// Agent 对话面板（第二批改造）：SSE 消费 + 任务卡/速览卡/确认卡渲染 + 多会话管理。
// 第三批：token 级流式（answer_delta 逐字渲染）+ Markdown 渲染与站内路由拦截
// （marked + DOMPurify，模型输出的表格/链接渲染为真实元素，内部链接拦截为 router.push）
// + followups 快捷操作 chips（fill 预填话术 / route 站内跳转）。
// 会话状态走 useAgentSession 全局单例：侧边栏历史区可发起 switch/new 指令，
// 本面板消费指令前先 abort 进行中的 SSE 流，防止串流与消息错位。
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  agentConfirm,
  agentChat,
  agentHistory,
  agentRenameSession,
  agentSessions,
  uploadAgentAttachment,
} from '../../api'
import { readSse } from '../../api/sse'
import AgentMessage from './AgentMessage.vue'
import { stripStreamTail, toolLabel } from './agentFormat'
import {
  activeSessionId,
  activeSessionTitle,
  sessionAction,
  setActiveSession,
  touchSessions,
} from '../../composables/useAgentSession'

const props = defineProps({
  studentId: { type: Number, default: null },
  hideHeader: { type: Boolean, default: false },
})
const emit = defineEmits(['refresh', 'pick-job', 'student-bound'])
const router = useRouter()

const messages = ref([])
const draft = ref('')
const sending = ref(false)
const ready = ref(false)
const fileInput = ref(null)
const composerInput = ref(null)
const attachmentFile = ref(null)
let selfBoundStudentId = null
// 全局当前会话 ID（侧边栏高亮与 AgentPanel 渲染共用同一个 ref）
const sessionId = activeSessionId
// 已加载渲染的会话 ID（switch 指令据此判断是否需要重放历史）
const loadedSessionId = ref(null)
// 进行中 SSE 的中断控制器；AbortError 静默处理（主动切换），不当作故障
let abortCtrl = null
const flowEl = ref(null)
// 当前对话标题：全局共享，工作台顶部标题栏与面板共用；新建会话为空（显示新对话）
const sessionTitle = activeSessionTitle
const editingTitle = ref(false)
const titleDraft = ref('')
const titleSaving = ref(false)
const titleInputRef = ref(null)

// 仅在用户停留在底部附近时自动吸底；上滚回看历史时不被流式输出拽回
const autoScroll = ref(true)
const onFlowScroll = () => {
  const el = flowEl.value
  if (!el) return
  autoScroll.value = el.scrollHeight - el.scrollTop - el.clientHeight < 40
}
const scrollBottom = (force = false) => nextTick(() => {
  const el = flowEl.value
  if (!el) return
  if (force || autoScroll.value) el.scrollTop = el.scrollHeight
})

// 流式渲染节流滚动（answer_delta 高频，全量 scrollBottom 开销大）
let scrollTimer = 0
const scheduleScroll = () => {
  if (!autoScroll.value || scrollTimer) return
  scrollTimer = setTimeout(() => { scrollTimer = 0; scrollBottom() }, 120)
}

const fill = (text) => { draft.value = text }

const clearAttachment = () => {
  attachmentFile.value = null
  if (fileInput.value) fileInput.value.value = ''
}

const formatSize = (bytes) => {
  const n = Number(bytes) || 0
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

// 选择与拖入共用同一套校验：仅支持 docx/pdf、10MB 以内
const pickResumeFile = (file) => {
  if (!file) return
  if (!/\.(docx|pdf)$/i.test(file.name)) {
    ElMessage.warning('仅支持 .docx / .pdf 简历文件')
    return
  }
  if (file.size > 10 * 1024 * 1024) {
    ElMessage.warning('文件超过 10MB 限制')
    return
  }
  attachmentFile.value = file
}

const onPickFile = (event) => {
  const input = event.target
  const file = input?.files?.[0]
  if (file) pickResumeFile(file)
  // 清空 input 值，允许移除后重新选择同一个文件
  if (input) input.value = ''
}

// ---- 拖入简历：整块工作台对话区都可投放，避免只能点按钮 ----
const dragActive = ref(false)
let dragDepth = 0
const hasDraggedFiles = (e) => Array.from(e.dataTransfer?.types || []).includes('Files')

const onDragEnter = (e) => {
  if (sending.value || !hasDraggedFiles(e)) return
  dragDepth += 1
  dragActive.value = true
}
const onDragOver = (e) => {
  if (!hasDraggedFiles(e)) return
  if (e.dataTransfer) e.dataTransfer.dropEffect = sending.value ? 'none' : 'copy'
  if (!sending.value) dragActive.value = true
}
const onDragLeave = () => {
  if (!dragActive.value) return
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) dragActive.value = false
}
const onDropFile = (e) => {
  dragDepth = 0
  dragActive.value = false
  if (sending.value) return
  const files = Array.from(e.dataTransfer?.files || [])
  if (!files.length) return
  pickResumeFile(files[0])
  if (files.length > 1) ElMessage.info('一次只支持上传一份简历，已选择第一个文件')
}
// 防止文件拖到工作台外时被浏览器直接打开
const preventWindowFileDrop = (e) => {
  if (hasDraggedFiles(e)) e.preventDefault()
}

// ---- 对话标题：默认首条用户消息，支持自定义标题（留空恢复默认） ----
const startTitleEdit = async () => {
  if (!sessionId.value) return
  titleDraft.value = sessionTitle.value || ''
  editingTitle.value = true
  await nextTick()
  titleInputRef.value?.focus?.()
}
const cancelTitleEdit = () => {
  editingTitle.value = false
  titleDraft.value = ''
}
const saveTitle = async () => {
  if (!sessionId.value || titleSaving.value) return
  titleSaving.value = true
  try {
    const res = await agentRenameSession(sessionId.value, {
      student_id: props.studentId,
      title: titleDraft.value,
    })
    sessionTitle.value = res.title || '新对话'
    editingTitle.value = false
    titleDraft.value = ''
    touchSessions()
    ElMessage.success('标题已更新')
  } catch {
    // 请求拦截器已展示错误，保留编辑态便于修改后重试
  } finally {
    titleSaving.value = false
  }
}

// 输入框键盘：Enter 发送，Shift+Enter 换行；输入法组词期间不触发发送
const onComposerKeydown = (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault()
    if (!sending.value) send()
  }
}

const scrollToBottom = () => {
  autoScroll.value = true
  scrollBottom(true)
}

// 站内链接拦截：/ 开头的 href 走 router.push（携带 query 定位证据链），外链默认行为
const onMsgClick = (ev) => {
  const a = ev.target?.closest?.('a')
  if (!a) return
  const href = a.getAttribute('href') || ''
  if (href.startsWith('/')) {
    ev.preventDefault()
    router.push(href)
  }
}

// 预测提问：只填入输入框并聚焦，由用户二次修改确认后再发送
const applyPrediction = async (text) => {
  if (!text) return
  draft.value = text
  await nextTick()
  const el = composerInput.value
  el?.focus?.()
  const ta = el?.textarea || el?.$el?.querySelector?.('textarea')
  if (ta?.setSelectionRange) {
    const end = draft.value.length
    ta.setSelectionRange(end, end)
  }
}

// 预测提问立即发送：填入后直接发送；若当前挂着简历附件则仅填入，避免误上传
const sendPrediction = async (text) => {
  if (!text || sending.value) return
  if (attachmentFile.value) {
    await applyPrediction(text)
    return
  }
  draft.value = text
  await nextTick()
  send()
}

// 快捷跳转按钮：直接进入对应站内页面
const runRoute = (r) => {
  if (!r?.route) return
  router.push(r.route)
}

// 流式气泡收尾：tool_start 前把进行中的流式文本固化为普通文本消息
const finalizeStream = () => {
  const last = messages.value[messages.value.length - 1]
  if (last && last.kind === 'stream') last.kind = 'text'
}

const abortStream = () => {
  if (abortCtrl) {
    abortCtrl.abort()
    abortCtrl = null
  }
}

const push = (m) => { messages.value.push(m); scrollBottom() }

// tool_done payload → 结果卡消息（实时事件与历史重放共用同一映射）
const buildCardMessage = (cardType, payload) => {
  if (!payload || typeof payload !== 'object') return null
  if (payload.status === 'error') {
    return { kind: 'error', text: `任务失败：${payload.detail || '未知错误'}` }
  }
  if (payload.status === 'ambiguous') return { kind: 'ambiguous', payload }
  if (cardType === 'navigate') return { kind: 'nav', route: payload.route || '' }
  if (cardType === 'match' && payload.status === 'done') return { kind: 'match', payload }
  if (cardType === 'report' && payload['报告id']) return { kind: 'report', payload }
  if (cardType === 'directions') return { kind: 'directions', payload }
  if (cardType === 'sync') return { kind: 'sync', payload }
  if (cardType === 'resume') return { kind: 'resume', payload }
  if (cardType === 'interview') return { kind: 'interview', payload }
  if (cardType === 'profile') return { kind: 'profile', payload }
  if (cardType === 'plan') return { kind: 'plan', payload }
  return null
}

// ---- 事件 → 渲染消息 ----
function handleEvent(e) {
  if (e.type === 'session') {
    // 流首事件回传会话 ID 与标题：新会话（此前无 ID）创建后通知侧边栏刷新列表
    const isNew = !sessionId.value
    setActiveSession(e.session_id)
    loadedSessionId.value = e.session_id
    if (e.title) sessionTitle.value = e.title
    if (isNew) touchSessions()
  } else if (e.type === 'answer_delta') {
    // token 级流式：按原始文本累积，渲染时剥离尾部后续操作块，节流滚动
    const last = messages.value[messages.value.length - 1]
    if (last && last.kind === 'stream') {
      last.raw += e.text
      last.text = stripStreamTail(last.raw)
    } else {
      const raw = e.text
      messages.value.push({ kind: 'stream', raw, text: stripStreamTail(raw) })
    }
    scheduleScroll()
  } else if (e.type === 'tool_start') {
    finalizeStream()
    push({ kind: 'progress', title: `执行 ${toolLabel(e.tool)}`, stage: '任务开始', progress: 1 })
  } else if (e.type === 'tool_progress') {
    const last = [...messages.value].reverse().find((m) => m.kind === 'progress')
    if (last) {
      last.stage = e.stage || last.stage
      last.progress = e.progress ?? last.progress
    }
  } else if (e.type === 'tool_done') {
    // 移除进行中卡；信息类工具（display=silent）不渲染卡片，结果由最终分段回答统一呈现
    const idx = messages.value.findIndex((m) => m.kind === 'progress')
    if (idx >= 0) messages.value.splice(idx, 1)
    const cardType = e.card_type
    const display = e.display || 'card'
    if (display !== 'silent') {
      if (cardType === 'navigate') {
        // 带参路由跳转（如 /match?match_id=N）：直接定位证据链页面
        finalizeStream()
        if (e.payload?.route) router.push(e.payload.route)
        push({ kind: 'nav', route: e.payload?.route || '' })
      } else {
        const card = buildCardMessage(cardType, e.payload)
        if (card) {
          push(card)
          if (
            e.tool === 'create_profile_from_upload' &&
            e.payload?.status === 'done' &&
            e.payload?.student_id &&
            Number(e.payload.student_id) !== Number(props.studentId)
          ) {
            selfBoundStudentId = Number(e.payload.student_id)
            emit('student-bound', Number(e.payload.student_id))
          }
        }
      }
    }
    emit('refresh', e)
  } else if (e.type === 'need_confirmation') {
    finalizeStream()
    push({ kind: 'confirm', tool: e.tool, arguments: e.arguments, 描述: e.描述, handled: false })
    sending.value = false
    emit('refresh', e)
  } else if (e.type === 'final_answer') {
    // 流式气泡收尾：用净化后的最终文本 + 预测提问 + 快捷跳转替换
    const predictions = e.predictions || []
    const routes = e.routes || []
    const last = messages.value[messages.value.length - 1]
    if (last && last.kind === 'stream') {
      last.kind = 'text'
      last.text = e.text
      last.predictions = predictions
      last.routes = routes
    } else {
      push({ kind: 'text', text: e.text, predictions, routes })
    }
    scrollBottom()
    sending.value = false
    emit('refresh', e)
  } else if (e.type === 'error') {
    finalizeStream()
    push({ kind: 'error', text: e.detail })
    sending.value = false
  }
}

async function runStream(makeFetch) {
  sending.value = true
  try {
    const resp = await makeFetch()
    if (!resp.ok) {
      let detail = `请求失败（${resp.status}）`
      try {
        const j = await resp.json()
        detail = j.detail || detail
      } catch { /* 保留默认 */ }
      push({ kind: 'error', text: detail })
      return false
    }
    await readSse(resp, handleEvent)
    return true
  } catch (exc) {
    // 主动中断（切换/新建/删除会话、停止生成）产生 AbortError：静默收尾，不算故障
    if (exc?.name === 'AbortError') {
      finalizeStream()
      return false
    }
    push({ kind: 'error', text: `连接中断：${exc?.message || exc}` })
    return false
  } finally {
    sending.value = false
  }
}

const stopGenerating = () => {
  abortStream()
  finalizeStream()
  sending.value = false
}

const send = async () => {
  const text = draft.value.trim()
  const file = attachmentFile.value
  if ((!text && !file) || sending.value) return
  let mode = 'new'
  if (file && props.studentId) {
    try {
      await ElMessageBox.confirm(
        '你已有当前画像。上传这份简历是更新当前画像，还是新建一份画像档案？',
        '上传简历',
        {
          confirmButtonText: '更新当前画像',
          cancelButtonText: '新建画像档案',
          distinguishCancelAndClose: true,
          type: 'info',
        }
      )
      mode = 'update'
    } catch (action) {
      if (action !== 'cancel') return
      mode = 'new'
    }
  }
  const message = text || (file ? `请根据我上传的简历（${file.name}）生成我的画像` : '')
  if (!message) return
  draft.value = ''
  autoScroll.value = true
  push({ kind: 'user', text: message })
  sending.value = true
  let uploaded = null
  if (file) {
    const progressMsg = { kind: 'progress', title: '上传简历', stage: '正在上传并解析', progress: 15 }
    messages.value.push(progressMsg)
    scrollBottom()
    try {
      uploaded = await uploadAgentAttachment(file, {
        sessionId: sessionId.value,
        studentId: props.studentId,
        mode,
      })
      clearAttachment()
    } catch (err) {
      const idx = messages.value.indexOf(progressMsg)
      if (idx >= 0) messages.value.splice(idx, 1)
      push({ kind: 'error', text: err?.response?.data?.detail || err?.message || '简历上传失败' })
      sending.value = false
      return
    }
    const idx = messages.value.indexOf(progressMsg)
    if (idx >= 0) messages.value.splice(idx, 1)
  }
  abortCtrl = new AbortController()
  const ctrl = abortCtrl
  await runStream(() =>
    agentChat(
      {
        session_id: uploaded?.session_id || sessionId.value,
        student_id: props.studentId,
        message,
        ...(uploaded ? { attachment_id: uploaded.attachment_id } : {}),
      },
      { signal: ctrl.signal }
    )
  )
}

const answerConfirm = async (m, approved) => {
  if (sending.value) return
  m.approved = approved
  sending.value = true
  abortCtrl = new AbortController()
  const ctrl = abortCtrl
  const ok = await runStream(() =>
    agentConfirm(
      { session_id: sessionId.value, approved, note: '', student_id: props.studentId },
      { signal: ctrl.signal }
    )
  )
  // 仅在确认请求成功完成后再把卡片标记为已处理；失败保留按钮可重试
  if (ok) m.handled = true
  else m.approved = false
}

// 历史重放：恢复 user/assistant 文本（含预测提问/快捷跳转）与动作/产物类卡片；
// 信息类工具（display=silent）只保留最终结构化回答，不重放卡片。
async function loadHistory(id) {
  cancelTitleEdit()
  try {
    const data = await agentHistory(id, props.studentId)
    const msgs = []
    for (const m of data.messages || []) {
      if (m.role === 'user') {
        msgs.push({ kind: 'user', text: m.content })
      } else if (m.role === 'assistant' && !m.tool_calls && m.content) {
        const meta = m.meta && typeof m.meta === 'object' ? m.meta : {}
        msgs.push({
          kind: 'text',
          text: m.content,
          predictions: Array.isArray(meta.predictions) ? meta.predictions : [],
          routes: Array.isArray(meta.routes) ? meta.routes : [],
        })
      } else if (m.role === 'assistant' && m.tool_calls && m.content) {
        // 写操作前的分析说明（调用工具轮附带的正文）同样需要重放
        msgs.push({ kind: 'text', text: m.content, predictions: [], routes: [] })
      } else if (m.role === 'tool' && (m.display || 'card') !== 'silent') {
        const card = buildCardMessage(m.card_type || '', m.payload)
        if (card) msgs.push(card)
      }
    }
    messages.value = msgs
    sessionTitle.value = data.title || ''
    loadedSessionId.value = id
    setActiveSession(id)
    autoScroll.value = true
    scrollBottom(true)
    if (data.session?.status === 'awaiting_confirm') {
      // 恢复挂起的确认卡：用户可直接确认或取消，不再进入无法继续对话的死路
      if (data.pending?.tool) {
        push({
          kind: 'confirm',
          tool: data.pending.tool,
          arguments: data.pending.arguments || {},
          描述: data.pending.描述 || '',
          handled: false,
        })
      } else {
        push({ kind: 'error', text: '该会话有未完成的确认操作，请重新发起对应请求' })
      }
    }
  } catch {
    // 会话可能已被删除：清空回到新会话态
    setActiveSession(null)
    messages.value = []
    sessionTitle.value = ''
    loadedSessionId.value = null
  }
}

// 学生切换 → 中断流 + 清空现场 + 清全局会话（上下文随顶部切换器走）
// 例外：本会话刚通过上传简历绑定新学生时保留当前会话与消息
watch(() => props.studentId, (newId) => {
  if (selfBoundStudentId && Number(newId) === Number(selfBoundStudentId)) {
    selfBoundStudentId = null
    return
  }
  selfBoundStudentId = null
  abortStream()
  sending.value = false
  messages.value = []
  sessionTitle.value = ''
  cancelTitleEdit()
  loadedSessionId.value = null
  ready.value = true
  setActiveSession(null)
})

// 侧边栏历史区 → 面板的会话指令（switch/new）
const applySessionAction = async (a) => {
  if (!a) return
  sessionAction.value = null
  abortStream()
  sending.value = false
  if (a.type === 'new') {
    messages.value = []
    sessionTitle.value = ''
    cancelTitleEdit()
    loadedSessionId.value = null
    setActiveSession(null)
    autoScroll.value = true
  } else if (a.type === 'switch') {
    await loadHistory(a.id)
  }
}
watch(sessionAction, applySessionAction)

// 离开工作台时中止进行中的 SSE：避免后台继续生成/扣额度与返回后会话状态错位
onBeforeUnmount(() => {
  abortStream()
  if (scrollTimer) {
    clearTimeout(scrollTimer)
    scrollTimer = 0
  }
  window.removeEventListener('dragover', preventWindowFileDrop)
  window.removeEventListener('drop', preventWindowFileDrop)
})

onMounted(async () => {
  window.addEventListener('dragover', preventWindowFileDrop)
  window.addEventListener('drop', preventWindowFileDrop)
  try {
    // 挂载前侧边栏已发出的切换指令优先消费（跨页面点击历史 → 跳回工作台）
    if (sessionAction.value) {
      await applySessionAction(sessionAction.value)
      return
    }
    // 会话恢复：localStorage 的会话必须属于当前学生（列表校验），防止串学生恢复
    const saved = Number(localStorage.getItem('agent_session_id') || 0)
    if (!props.studentId) {
      // 无画像会话（如“怎么生成画像”问答）不依赖学生列表，直接按会话归属校验恢复
      if (saved) await loadHistory(saved)
      return
    }
    try {
      const data = await agentSessions(props.studentId)
      const items = data.items || []
      if (saved && items.some((i) => i.id === saved)) {
        await loadHistory(saved)
      } else {
        setActiveSession(null)
        sessionTitle.value = ''
      }
    } catch {
      setActiveSession(null)
      sessionTitle.value = ''
    }
  } finally {
    ready.value = true
  }
})
</script>

<style scoped>
/* 对话面板：顶部对话标题 + 居中消息列 + 底部圆角输入坞 */
.ap {
  position: relative;
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: transparent;
}
.ap-head {
  flex-shrink: 0;
  height: 44px;
  display: flex;
  align-items: center;
  padding: 0 20px;
  border-bottom: 1px solid #eef0f3;
  background: rgba(255, 255, 255, 0.78);
  backdrop-filter: blur(8px);
}
.ap-head-inner {
  width: 100%;
  max-width: 820px;
  margin: 0 auto;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 0;
}
.ap-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--warm-text);
  max-width: 70%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 44px;
}
.ap-title-edit {
  color: var(--warm-text-muted);
  opacity: 0.55;
  padding: 2px;
  transition: opacity 0.12s ease, color 0.12s ease;
}
.ap-title-edit:hover { opacity: 1; color: var(--warm-text); }
.ap-title-form {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
}
.ap-title-input { width: 280px; }
.ap-body {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.ap-flow { flex: 1; overflow-y: auto; min-height: 0; padding: 0; }
.ap-flow-inner {
  max-width: 820px;
  margin: 0 auto;
  padding: 18px 24px 12px;
}
.ap-loading {
  text-align: center;
  color: var(--warm-text-muted);
  font-size: 14px;
  padding: 72px 0 0;
}
.ap-empty {
  max-width: 460px;
  margin: 72px auto 0;
  text-align: center;
  color: var(--warm-text-muted);
  font-size: 13.5px;
  line-height: 1.9;
}
.ap-empty-title {
  font-size: 18px;
  font-weight: 600;
  color: var(--warm-text);
  margin-bottom: 8px;
}
.ap-empty-desc { line-height: 1.9; }

/* 消息气泡/任务卡样式随渲染子组件 AgentMessage.vue 拆分，此处仅保留面板级样式 */
.ap-typing { font-size: 14px; color: var(--warm-text-muted); padding: 4px 0 8px; }

/* 回到底部悬浮按钮 */
.ap-jump-bottom {
  position: absolute;
  left: 50%;
  bottom: 12px;
  transform: translateX(-50%);
  width: 34px;
  height: 34px;
  border-radius: 50%;
  border: 1px solid #e5e7eb;
  background: #fff;
  color: var(--warm-text-secondary);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  box-shadow: 0 3px 10px rgba(16, 24, 40, 0.1);
  z-index: 3;
  transition: color 0.12s ease, border-color 0.12s ease;
}
.ap-jump-bottom:hover { color: var(--warm-text); border-color: #cfd4dc; }
.ap-jump-bottom :deep(.el-icon) { font-size: 16px; }
.ap-jump-enter-active, .ap-jump-leave-active { transition: opacity 0.15s ease, transform 0.15s ease; }
.ap-jump-enter-from, .ap-jump-leave-to { opacity: 0; transform: translateX(-50%) translateY(4px); }

/* 底部圆角输入坞：输入框 + 快捷指令 + 发送/停止 */
.ap-composer {
  flex-shrink: 0;
  padding: 6px 24px 4px;
}
.ap-attach-chip {
  max-width: 820px;
  margin: 0 auto 8px;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid #b9d4ff;
  background: #f0f6ff;
  box-shadow: 0 2px 8px rgba(31, 94, 208, 0.08);
}
.ap-attach-badge {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: #1f2329;
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.ap-attach-badge :deep(.el-icon) { font-size: 17px; }
.ap-attach-info { flex: 1; min-width: 0; }
.ap-attach-title {
  font-size: 13px;
  font-weight: 600;
  color: #1d4f9c;
  line-height: 1.5;
}
.ap-attach-name {
  font-size: 14px;
  color: #1f2329;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 1.6;
}
.ap-attach-size {
  margin-left: 6px;
  font-size: 13px;
  color: #667085;
  font-weight: 400;
}
.ap-attach-remove {
  border: 1px solid #c7ccd4;
  border-radius: 999px;
  background: #fff;
  color: var(--warm-text-secondary);
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  padding: 5px 10px;
  flex-shrink: 0;
  transition: border-color 0.12s ease, color 0.12s ease;
}
.ap-attach-remove:hover { border-color: #1f2329; color: #1f2329; }
.ap-attach-trigger {
  height: 28px;
  padding: 0 12px;
  border-color: #cfd4dc;
  background: #fff;
  color: var(--warm-text);
  font-size: 13px;
  font-weight: 500;
}
.ap-attach-trigger:hover:not(.is-disabled) {
  border-color: #1f2329;
  background: #f5f6f8;
  color: #1f2329;
}
.ap-attach-trigger .ap-attach-icon {
  margin-right: 4px;
  font-size: 14px;
}
.ap-composer-box {
  max-width: 820px;
  margin: 0 auto;
  background: #fff;
  border: 1px solid #e5e7eb;
  border-radius: 18px;
  padding: 10px 12px 8px 16px;
  box-shadow: 0 4px 18px rgba(16, 24, 40, 0.06);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.ap-composer-box:focus-within {
  border-color: #c7ccd4;
  box-shadow: 0 6px 22px rgba(16, 24, 40, 0.09);
}
.ap-textarea :deep(.el-textarea__inner) {
  border: none;
  box-shadow: none;
  padding: 2px 0;
  background: transparent;
  font-size: 15px;
  line-height: 1.7;
  color: var(--warm-text);
  resize: none;
  font-family: inherit;
}
.ap-textarea :deep(.el-textarea__inner:focus) {
  border: none;
  box-shadow: none;
}
.ap-textarea :deep(.el-textarea__inner::placeholder) { color: #a9afb8; }
.ap-composer-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 6px;
  padding-top: 4px;
}
.ap-quick-chips {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  min-width: 0;
}
.ap-chip {
  font-size: 13px;
  line-height: 20px;
  padding: 4px 10px;
  border-radius: 999px;
  background: #f5f6f8;
  color: var(--warm-text-secondary);
  cursor: pointer;
  user-select: none;
  transition: background 0.12s ease, color 0.12s ease;
}
.ap-chip:hover { background: #e9ebee; color: var(--warm-text); }
.ap-composer-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
.ap-key-hint { font-size: 13px; color: #667085; white-space: nowrap; }
.ap-send-btn {
  width: 34px;
  height: 34px;
  padding: 0;
  border-radius: 50%;
  border-color: #1f2329;
  background: #1f2329;
  color: #fff;
  flex-shrink: 0;
}
.ap-send-btn:hover:not(.is-disabled) { background: #303640; border-color: #303640; }
.ap-send-btn.is-disabled { background: #d8dce2; border-color: #d8dce2; color: #fff; opacity: 1; }
.ap-send-btn :deep(.el-icon) { font-size: 16px; }
.ap-stop-btn { height: 32px; padding: 0 12px; font-size: 13px; border-radius: 999px; display: inline-flex; align-items: center; gap: 4px; }
.ap-stop-btn .el-icon { margin-right: 0; }

/* 拖入简历遮罩：覆盖整个对话区，松开即投放 */
.ap-drop-mask {
  position: absolute;
  inset: 0;
  z-index: 20;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(240, 246, 255, 0.86);
  backdrop-filter: blur(2px);
  border: 2px dashed #3b74d9;
  border-radius: 12px;
  pointer-events: none;
}
.ap-drop-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 22px 34px;
  border-radius: 16px;
  background: #fff;
  border: 1px solid #b9d4ff;
  box-shadow: 0 10px 28px rgba(31, 94, 208, 0.14);
}
.ap-drop-icon { font-size: 30px; color: #1f5ed0; }
.ap-drop-title { font-size: 15px; font-weight: 600; color: #1f2329; }
.ap-drop-desc { font-size: 13px; color: #667085; }
.ap-drop-enter-active, .ap-drop-leave-active { transition: opacity 0.14s ease; }
.ap-drop-enter-from, .ap-drop-leave-to { opacity: 0; }

@media (max-width: 768px) {
  .ap-head { padding: 0 12px; }
  .ap-title-input { width: 180px; }
  .ap-flow-inner { padding: 14px 14px 8px; }
  .ap-composer { padding: 6px 12px 4px; }
  .ap-key-hint { display: none; }
  .ap-quick-chips { gap: 4px; }
}
</style>
