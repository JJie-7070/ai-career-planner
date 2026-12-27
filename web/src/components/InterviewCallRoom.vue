<template>
  <div class="call-room">
    <!-- 顶部信息栏 -->
    <div class="call-head">
      <div class="head-left">
        <span class="status-dot" :class="statusClass"></span>
        <b class="job-name">{{ session?.职位名称 || '模拟面试' }}</b>
        <el-tag v-if="session?.mode_label" size="small" effect="plain">{{ session.mode_label }}</el-tag>
        <el-tag v-if="session?.difficulty_label" size="small" effect="plain">{{ session.difficulty_label }}</el-tag>
        <span class="progress-text">第 {{ displaySeq }} / {{ total }} 题</span>
      </div>
      <div class="head-right">
        <span class="timer">{{ timeText }}</span>
        <el-button size="small" plain :disabled="phase === 'evaluating' || phase === 'finished'" @click="switchToClassic">
          改用文字/录音
        </el-button>
        <el-button
          size="small"
          type="primary"
          plain
          :loading="phase === 'evaluating'"
          :disabled="answered < 1 || phase === 'evaluating' || phase === 'finished'"
          @click="finishNow"
        >结束并评估</el-button>
      </div>
    </div>
    <div class="call-privacy">语音仅用于实时识别与播报，不保存录音文件；作答文字用于生成评估。</div>

    <el-alert
      v-if="reconnecting"
      type="warning"
      :title="'连接中断，正在尝试恢复当前题目…'"
      :closable="false"
      class="call-alert"
    />
    <el-alert
      v-if="micError"
      type="warning"
      :title="micError"
      :closable="false"
      class="call-alert"
    >
      <template #default>
        <div class="alert-actions">
          <el-button size="small" plain @click="retryCapture">重新开启麦克风</el-button>
          <el-button size="small" link type="primary" @click="switchToClassic">改用文字/录音模式</el-button>
        </div>
      </template>
    </el-alert>
    <el-alert v-if="noticeText" type="info" :title="noticeText" :show-icon class="call-alert" />
    <el-alert
      v-if="errorInfo"
      type="error"
      :title="errorInfo.message"
      :closable="false"
      class="call-alert"
    >
      <template #default>
        <div class="alert-actions">
          <el-button v-if="errorInfo.fallback === 'retry_next'" size="small" type="primary" plain @click="call.sendNext()">
            重试生成下一题
          </el-button>
          <el-button v-if="errorInfo.fallback === 'retry_finish'" size="small" type="primary" plain @click="call.sendFinish()">
            重试生成评估
          </el-button>
          <el-button size="small" plain @click="switchToClassic">
            {{ errorInfo.fallback === 'classic' ? '改用文字/录音模式继续' : '改用文字/录音' }}
          </el-button>
          <el-button v-if="errorInfo.recoverable" size="small" link @click="call.clearError()">知道了</el-button>
        </div>
      </template>
    </el-alert>

    <!-- 对话消息流 -->
    <div ref="flowRef" class="call-flow" @scroll="onFlowScroll">
      <div v-if="!messages.length && !connecting" class="flow-empty">正在接通面试官，稍候片刻…</div>

      <template v-for="m in messages" :key="m.id">
        <div v-if="m.role === 'assistant'" class="row assistant">
          <div class="avatar">面</div>
          <div class="bubble">
            <div class="bubble-meta">
              <el-tag size="small" type="primary" effect="plain">Q{{ m.seq }} · {{ m.meta?.question_type || '面试题' }}</el-tag>
              <el-tag v-if="m.meta?.is_followup" size="small" type="warning" effect="plain">追问</el-tag>
              <span v-if="m.meta?.focus" class="focus-text">考察：{{ m.meta.focus }}</span>
            </div>
            <div v-if="m.reaction" class="bubble-reaction">{{ m.reaction }}</div>
            <div class="bubble-text">{{ m.text }}</div>
          </div>
        </div>

        <div v-else-if="m.role === 'user'" class="row user">
          <div class="bubble user-bubble">
            <div class="user-text">{{ m.skipped ? '（本题标记不会，未作答）' : m.text }}</div>
            <div class="user-meta">
              <el-tag v-if="m.skipped" size="small" type="warning" effect="plain">标记不会</el-tag>
              <span v-else-if="m.saved" class="saved-text">已记录{{ m.duration ? ` · 作答约 ${Math.max(1, Math.round(m.duration))} 秒` : '' }}</span>
            </div>
          </div>
          <div class="avatar user-avatar">我</div>
        </div>

        <div v-else-if="m.role === 'system'" class="system-note">{{ m.text }}</div>

        <div v-else-if="m.role === 'feedback'" class="row assistant">
          <div class="avatar soft">评</div>
          <div class="feedback-bubble">
            <div class="fb-title">Q{{ m.seq }} 参考点评（不计入最终评分）</div>
            <div class="fb-comment">{{ m.feedback?.comment }}</div>
            <div v-if="m.feedback?.hits?.length" class="fb-line">
              <span class="fb-tag hit">得分点</span>{{ m.feedback.hits.join('；') }}
            </div>
            <div v-if="m.feedback?.missed?.length" class="fb-line">
              <span class="fb-tag miss">遗漏点</span>{{ m.feedback.missed.join('；') }}
            </div>
            <div v-if="m.feedback?.tip" class="fb-line">
              <span class="fb-tag tip">下次这样答</span>{{ m.feedback.tip }}
            </div>
          </div>
        </div>
      </template>

      <!-- 实时字幕（用户正在说的话） -->
      <div v-if="partialText || (phase === 'listening' && micReady && !muted)" class="row user">
        <div class="bubble user-bubble partial">
          <div class="user-text">
            <template v-if="partialText">{{ partialText }}</template>
            <span v-else class="listening-hint">正在聆听…</span>
          </div>
        </div>
        <div class="avatar user-avatar">我</div>
      </div>

      <!-- 状态提示 -->
      <div v-if="uiPhase === 'thinking'" class="row assistant">
        <div class="avatar">面</div>
        <div class="bubble thinking-bubble">
          <span class="typing-dots"><i></i><i></i><i></i></span>
          {{ answered >= total ? '正在整理面试结果…' : '面试官正在思考下一题…' }}
        </div>
      </div>
      <div v-if="uiPhase === 'evaluating'" class="row assistant">
        <div class="avatar">面</div>
        <div class="bubble thinking-bubble">正在生成面试评估、评分依据与逐题参考答法，请稍候…</div>
      </div>
      <div v-if="phase === 'awaiting_finish'" class="finish-card">
        <div class="finish-text">本场题目已全部完成（{{ answered }}/{{ total }}），可以生成面试评估了。</div>
        <el-button type="primary" :loading="phase === 'evaluating'" @click="finishNow">生成面试评估</el-button>
      </div>
      <div v-if="phase === 'awaiting_next' && !errorInfo" class="finish-card">
        <div class="finish-text">下一题暂未生成，你可以点击重试继续。</div>
        <el-button type="primary" plain @click="call.sendNext()">重试生成下一题</el-button>
      </div>
    </div>

    <!-- 底部控制区 -->
    <div class="call-dock">
      <div class="dock-status">
        <span class="state-pill" :class="statePillClass">{{ stateText }}</span>
        <div v-if="phase === 'listening' && !muted" class="level-meter" :title="'麦克风音量'">
          <span :style="{ width: Math.min(100, Math.round(audioLevel * 100)) + '%' }"></span>
        </div>
        <span v-if="phase === 'listening' && !muted && silenceRemainingMs > 0" class="silence-hint">
          停顿 {{ (silenceRemainingMs / 1000).toFixed(1) }} 秒后自动提交，继续说话可取消
        </span>
        <span v-else class="dock-hint">{{ dockHint }}</span>
      </div>
      <div class="dock-controls">
        <el-button
          size="small"
          :type="muted ? 'warning' : 'default'"
          plain
          :disabled="phase === 'finished' || phase === 'evaluating'"
          @click="call.toggleMute()"
        >{{ muted ? '取消静音' : '静音' }}</el-button>
        <el-button
          v-if="!closing && (phase === 'speaking' || playbackActive || browserSpeaking)"
          size="small"
          plain
          @click="call.sendInterrupt()"
        >打断播报</el-button>
        <el-button
          v-if="phase === 'listening' && !muted"
          size="small"
          type="primary"
          plain
          @click="call.sendSpeechEnd()"
        >说完了</el-button>
        <el-button
          size="small"
          type="warning"
          plain
          :disabled="closing || !(phase === 'listening' || phase === 'speaking')"
          @click="skipQuestion"
        >不会，跳过</el-button>
        <el-checkbox v-model="allowBargeInModel" size="small" class="half-toggle">允许播报时开口打断</el-checkbox>
      </div>
      <div class="dock-input-toggle">
        <el-button
          link
          size="small"
          type="primary"
          :disabled="closing || phase === 'finished' || phase === 'evaluating'"
          @click="textPanelOpen = !textPanelOpen"
        >{{ textPanelOpen ? '收起打字输入' : '改用文字回答' }}</el-button>
      </div>
      <div v-if="textPanelOpen" class="dock-input">
        <el-input
          v-model="textDraft"
          type="textarea"
          :rows="2"
          resize="none"
          maxlength="4000"
          :disabled="closing || phase === 'finished' || phase === 'evaluating'"
          placeholder="输入你的文字回答，回车或点击发送提交"
          @keydown.enter.exact.prevent="submitText"
        />
        <el-button
          type="primary"
          :disabled="closing || !textDraft.trim() || phase === 'finished' || phase === 'evaluating'"
          @click="submitText"
        >{{ phase === 'speaking' ? '发送并打断' : '发送回答' }}</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRealtimeCall } from '../composables/useRealtimeCall'

const props = defineProps({
  sessionId: { type: Number, required: true },
  studentId: { type: Number, required: true },
  wantFeedback: { type: Boolean, default: true },
  session: { type: Object, default: () => ({}) },
})

const emit = defineEmits(['finished', 'switch-classic'])

const call = useRealtimeCall({
  sessionId: props.sessionId,
  studentId: props.studentId,
  wantFeedback: props.wantFeedback,
  onFinished: (payload) => emit('finished', payload),
})

const textDraft = ref('')
const textPanelOpen = ref(false)
const flowRef = ref(null)
let stickToBottom = true

const phase = computed(() => call.phase.value)
const uiPhase = computed(() => call.uiPhase.value)
const total = computed(() => call.total.value)
const seq = computed(() => call.seq.value)
const answered = computed(() => call.answered.value)
const muted = computed(() => call.muted.value)
const closing = computed(() => call.closing.value)
const halfDuplex = computed(() => call.halfDuplex.value)
const messages = computed(() => call.messages.value)
const partialText = computed(() => call.partialText.value)
const errorInfo = computed(() => call.errorInfo.value)
const noticeText = computed(() => call.noticeText.value)
const micError = computed(() => call.micError.value)
const micReady = computed(() => call.micReady.value)
const audioLevel = computed(() => call.audioLevel.value)
const playbackActive = computed(() => call.playbackActive.value)
const browserSpeaking = computed(() => call.browserSpeaking.value)
const connecting = computed(() => call.connecting.value)
const reconnecting = computed(() => call.reconnecting.value)
const callSeconds = computed(() => call.callSeconds.value)
const silenceRemainingMs = computed(() => call.silenceRemainingMs.value)

watch(
  () => [call.micError.value, call.noticeText.value],
  () => {
    if (call.micError.value) textPanelOpen.value = true
    if ((call.noticeText.value || '').includes('文字')) textPanelOpen.value = true
  }
)

const allowBargeInModel = computed({
  get: () => !call.halfDuplex.value,
  set: (v) => {
    if (!!v === call.halfDuplex.value) call.toggleHalfDuplex()
  },
})

const displaySeq = computed(() => {
  if (!seq.value) return answered.value + 1
  if (['awaiting_finish', 'finished', 'evaluating'].includes(uiPhase.value)) return total.value || seq.value
  return seq.value
})

const timeText = computed(() => {
  const s = callSeconds.value || 0
  const mm = String(Math.floor(s / 60)).padStart(2, '0')
  const ss = String(s % 60).padStart(2, '0')
  return `${mm}:${ss}`
})

const start = () => call.start()
const retryCapture = () => call.retryCapture()

const statusClass = computed(() => {
  if (call.connected.value) return 'online'
  if (call.reconnecting.value || call.connecting.value) return 'connecting'
  return 'offline'
})

const statePillClass = computed(() => {
  if (call.muted.value) return 'muted'
  switch (call.uiPhase.value) {
    case 'listening': return 'listening'
    case 'speaking': return 'speaking'
    case 'thinking':
    case 'evaluating': return 'thinking'
    default: return 'idle'
  }
})

const stateText = computed(() => {
  if (call.micError.value) return '麦克风未就绪'
  if (call.reconnecting.value || call.connecting.value) return '连接中'
  if (call.phase.value === 'finished') return '已结束'
  if (call.phase.value === 'evaluating') return '正在生成评估'
  if (closing.value) return '面试官正在收尾'
  if (call.phase.value === 'awaiting_finish') return '已完成全部题目'
  if (call.phase.value === 'awaiting_next') return '等待下一题'
  if (call.muted.value) return '已静音'
  switch (call.uiPhase.value) {
    case 'listening': return call.micReady.value ? '正在聆听' : '等待麦克风'
    case 'thinking': return '面试官思考中'
    case 'speaking': return '面试官播报中'
    default: return '准备中'
  }
})

const dockHint = computed(() => {
  if (call.phase.value === 'finished') return '面试已结束'
  if (call.phase.value === 'evaluating') return '评估生成中，请勿关闭页面'
  if (closing.value) return '面试官正在收尾，稍候进入评估'
  if (call.phase.value === 'awaiting_finish') return '点击下方「生成面试评估」获取评分与逐题参考答法'
  if (call.phase.value === 'awaiting_next') return '可重试生成下一题，或改用文字/录音模式'
  if (call.muted.value) return '已静音，点击「取消静音」后继续语音作答'
  switch (call.uiPhase.value) {
    case 'listening':
      return `直接开口回答，停顿约 1.5 秒自动提交；单题最长 ${call.maxSeconds.value} 秒，也可点「说完了」`
    case 'thinking':
      return '回答已保存，正在准备下一题…'
    case 'speaking':
      return call.halfDuplex.value
        ? '播报中（开口不会打断，可点「打断播报」）'
        : '可随时开口打断，或点「打断播报」'
    default:
      return ''
  }
})

const onFlowScroll = () => {
  const el = flowRef.value
  if (!el) return
  stickToBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 90
}

const scrollToBottom = () => {
  nextTick(() => {
    const el = flowRef.value
    if (el && stickToBottom) el.scrollTop = el.scrollHeight
  })
}

watch(
  () => [messages.value.length, partialText.value, uiPhase.value, errorInfo.value?.code],
  () => scrollToBottom()
)

const submitText = () => {
  const value = textDraft.value.trim()
  if (!value) return
  if (call.phase.value === 'finished' || call.phase.value === 'evaluating') return
  const ok = call.sendText(value)
  if (ok) {
    textDraft.value = ''
    stickToBottom = true
  } else {
    ElMessage.warning('语音连接已断开，请稍候重试或改用文字/录音模式')
  }
}

const skipQuestion = async () => {
  if (!(call.phase.value === 'listening' || call.phase.value === 'speaking')) return
  try {
    await ElMessageBox.confirm(
      '标记本题不会后将进入下一题，评估时按未作答处理（这一项缺少回答依据，不计分）。确定跳过？',
      '标记不会',
      { type: 'warning', confirmButtonText: '确定跳过', cancelButtonText: '继续作答' }
    )
  } catch {
    return
  }
  call.sendSkip()
}

const finishNow = async () => {
  if (call.phase.value === 'evaluating' || call.phase.value === 'finished') return
  if (call.answered.value < 1) {
    ElMessage.warning('至少完成 1 题后才能生成评估')
    return
  }
  if (call.phase.value !== 'awaiting_finish') {
    try {
      await ElMessageBox.confirm(
        `当前已完成 ${call.answered.value}/${call.total.value} 题，结束后将按已作答内容生成评估，未作答/标记不会的题目按缺少回答依据处理。确定结束并评估？`,
        '结束并评估',
        { type: 'info', confirmButtonText: '结束并评估', cancelButtonText: '继续作答' }
      )
    } catch {
      return
    }
  }
  call.sendFinish()
}

const switchToClassic = async () => {
  if (call.phase.value !== 'finished' && call.phase.value !== 'evaluating') {
    try {
      await ElMessageBox.confirm(
        '切换后将使用文字/录音模式继续当前面试会话，已作答内容不受影响。确定切换？',
        '改用文字/录音',
        { type: 'info', confirmButtonText: '确定切换', cancelButtonText: '继续通话' }
      )
    } catch {
      return
    }
  }
  emit('switch-classic')
}

onMounted(() => {
  start()
})
</script>

<style scoped>
.call-room { display: flex; flex-direction: column; gap: 10px; }
.call-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.head-left { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; color: var(--warm-text); }
.head-right { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.status-dot { width: 8px; height: 8px; border-radius: 50%; background: #c0c4cc; flex-shrink: 0; }
.status-dot.online { background: #67c23a; }
.status-dot.connecting { background: #e6a23c; }
.status-dot.offline { background: #f56c6c; }
.job-name { font-weight: 600; }
.progress-text { font-size: 13px; color: var(--warm-text-muted); }
.timer { font-size: 13px; color: var(--warm-text-secondary); font-variant-numeric: tabular-nums; }
.call-alert :deep(.el-alert__content) { line-height: 1.7; }
.alert-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 4px; }

.call-flow {
  height: 440px;
  overflow-y: auto;
  padding: 6px 2px 10px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  border-top: 1px solid #eef0f2;
  border-bottom: 1px solid #eef0f2;
}
.flow-empty { color: var(--warm-text-muted); font-size: 13px; padding: 24px 0; text-align: center; }
.system-note { align-self: center; text-align: center; font-size: 12px; color: var(--warm-text-muted); padding: 0 12px; line-height: 1.6; }
.row { display: flex; gap: 8px; align-items: flex-start; }
.row.assistant { justify-content: flex-start; }
.row.user { justify-content: flex-end; }
.avatar {
  width: 28px; height: 28px; border-radius: 50%; flex-shrink: 0;
  display: flex; align-items: center; justify-content: center;
  font-size: 12px; color: #fff; background: #6b7c93;
}
.avatar.soft { background: #9aa8bb; }
.avatar.user-avatar { background: #4d7cfe; }
.bubble {
  max-width: 78%;
  background: #f5f7fa;
  border-radius: 10px;
  padding: 10px 12px;
  color: var(--warm-text);
  line-height: 1.75;
  font-size: 14px;
}
.bubble-meta { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 4px; }
.focus-text { font-size: 12px; color: var(--warm-text-muted); }
.bubble-reaction { color: var(--warm-text-secondary); margin-bottom: 4px; }
.bubble-text { white-space: pre-wrap; }
.user-bubble { background: #ecf3ff; }
.user-text { white-space: pre-wrap; }
.user-meta { display: flex; justify-content: flex-end; margin-top: 4px; min-height: 4px; }
.saved-text { font-size: 12px; color: var(--warm-text-muted); }
.partial .user-text { color: var(--warm-text-secondary); }
.listening-hint { color: var(--warm-text-muted); font-size: 13px; }
.thinking-bubble { display: flex; align-items: center; gap: 8px; color: var(--warm-text-secondary); font-size: 13px; }
.typing-dots { display: inline-flex; gap: 3px; }
.typing-dots i { width: 5px; height: 5px; border-radius: 50%; background: #9aa8bb; animation: dot-blink 1.2s infinite ease-in-out; }
.typing-dots i:nth-child(2) { animation-delay: 0.2s; }
.typing-dots i:nth-child(3) { animation-delay: 0.4s; }
@keyframes dot-blink { 0%, 80%, 100% { opacity: 0.25; } 40% { opacity: 1; } }
.feedback-bubble {
  max-width: 78%;
  background: #fbfcfe;
  border-left: 2px solid #dbe4f0;
  padding: 8px 12px;
  border-radius: 6px;
  font-size: 13px;
  color: var(--warm-text-secondary);
  line-height: 1.75;
}
.fb-title { font-size: 12px; color: var(--warm-text-muted); margin-bottom: 4px; }
.fb-comment { color: var(--warm-text); margin-bottom: 4px; }
.fb-line { display: flex; gap: 6px; align-items: baseline; }
.fb-tag { flex-shrink: 0; font-size: 12px; padding: 1px 6px; border-radius: 999px; background: #eef2f7; color: var(--warm-text-muted); }
.fb-tag.hit { background: #e9f4ec; color: #3f9d5c; }
.fb-tag.miss { background: #fdf3e6; color: #b7791f; }
.fb-tag.tip { background: #eef2ff; color: #4b5cc4; }
.finish-card {
  display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  padding: 12px 14px; background: #f7f8fa; border-radius: 10px;
}
.finish-text { font-size: 13.5px; color: var(--warm-text-secondary); }

.call-privacy { font-size: 12px; color: var(--warm-text-muted); margin: 0 0 8px; line-height: 1.6; }
.call-dock { display: flex; flex-direction: column; gap: 8px; }
.dock-status { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; min-height: 22px; }
.state-pill { font-size: 12px; padding: 2px 10px; border-radius: 999px; background: #eef2f7; color: var(--warm-text-secondary); }
.state-pill.listening { background: #e9f4ec; color: #3f9d5c; }
.state-pill.speaking { background: #eef2ff; color: #4b5cc4; }
.state-pill.thinking { background: #fdf3e6; color: #b7791f; }
.state-pill.muted { background: #f3f4f6; color: #667085; }
.level-meter { width: 84px; height: 4px; background: #eef0f2; border-radius: 999px; overflow: hidden; }
.level-meter span { display: block; height: 100%; background: #67c23a; transition: width 0.12s linear; }
.dock-hint { font-size: 12px; color: var(--warm-text-muted); line-height: 1.6; }
.silence-hint { font-size: 12px; color: #b7791f; line-height: 1.6; }
.dock-controls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.half-toggle { margin-left: 4px; }
.half-toggle :deep(.el-checkbox__label) { font-size: 12px; color: var(--warm-text-muted); }
.dock-input-toggle { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.dock-input { display: flex; align-items: flex-end; gap: 8px; }
.dock-input :deep(.el-textarea) { flex: 1; }
</style>
