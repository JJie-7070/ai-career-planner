<template>
  <div class="page-sheet">
    <el-card class="page-card interview-card" shadow="never">
      <template #header>
        <div class="card-head">
          <div class="head-left">
            <span class="card-title">模拟面试</span>
            <span class="header-note">
              {{ studentName ? `当前画像：${studentName} · ` : '' }}语音/文字作答 · 不保存音频
            </span>
          </div>
          <el-button v-if="step !== 'setup' && session" link type="primary" @click="backToSetup">
            返回面试准备
          </el-button>
        </div>
      </template>

      <div v-if="!studentId" class="empty-wrap">
        <el-empty description="请先选择或生成学生画像，再开始模拟面试">
          <el-button type="primary" @click="$router.push('/student')">去我的画像</el-button>
        </el-empty>
      </div>

      <!-- 准备区 -->
      <template v-else-if="step === 'setup'">
        <div class="setup-box">
          <el-form label-width="96px" class="setup-form">
            <el-form-item label="目标岗位">
              <el-select
                v-model="setup.jobCode"
                filterable
                remote
                clearable
                :remote-method="searchJobs"
                :loading="setup.jobSearching"
                placeholder="输入关键词搜索岗位"
                style="width: 100%; max-width: 520px"
              >
                <el-option
                  v-for="it in setup.jobOptions"
                  :key="it.job_code"
                  :value="it.job_code"
                  :label="`${it.职位名称}｜${it.公司全称 || ''}`"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="面试类型">
              <el-radio-group v-model="setup.mode">
                <el-radio-button value="technical">技术面</el-radio-button>
                <el-radio-button value="general">综合面</el-radio-button>
              </el-radio-group>
              <span class="inline-tip">
                {{ setup.mode === 'general' ? '偏综合与行为面，按真实经历追问' : '偏技术与项目，结合简历和岗位要求深挖' }}
              </span>
            </el-form-item>
            <el-form-item label="面试深度">
              <el-radio-group v-model="setup.difficulty">
                <el-radio-button value="basic">基础面</el-radio-button>
                <el-radio-button value="standard">标准面</el-radio-button>
                <el-radio-button value="deep">深挖面</el-radio-button>
              </el-radio-group>
              <span class="inline-tip">{{ difficultyHint }}</span>
            </el-form-item>
            <el-form-item label="面试方式">
              <el-radio-group v-model="setup.voiceMode">
                <el-radio-button value="call" :disabled="!realtimeCapabilities.available">实时语音通话</el-radio-button>
                <el-radio-button value="classic">文字/录音</el-radio-button>
              </el-radio-group>
              <span class="inline-tip">{{ voiceModeHint }}</span>
            </el-form-item>
            <el-form-item label="即时反馈">
              <el-checkbox v-model="setup.wantFeedback">每题提交后给出即时点评（会多一次 AI 生成）</el-checkbox>
            </el-form-item>
            <el-form-item>
              <el-button type="primary" :loading="setup.loading" :disabled="!setup.jobCode" @click="startInterview">
                开始模拟面试
              </el-button>
            </el-form-item>
          </el-form>
        </div>

        <h4 class="sec-title">历史面试</h4>
        <el-table v-if="history.length" :data="history" size="small" stripe>
          <el-table-column type="index" label="#" width="50" align="center" />
          <el-table-column label="目标岗位" min-width="190" show-overflow-tooltip>
            <template #default="{ row }">{{ row.职位名称 }}{{ row.公司全称 ? ' · ' + row.公司全称 : '' }}</template>
          </el-table-column>
          <el-table-column prop="mode_label" label="类型" width="72" align="center" />
          <el-table-column prop="difficulty_label" label="深度" width="72" align="center" />
          <el-table-column label="状态" width="90" align="center">
            <template #default="{ row }">
              <el-tag :type="row.status === 'finished' ? 'success' : 'warning'" size="small" effect="plain">
                {{ row.status === 'finished' ? '已完成' : '进行中' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="作答/题数" width="90" align="center">
            <template #default="{ row }">{{ row.answered }}/{{ row.turn_count }}</template>
          </el-table-column>
          <el-table-column label="评分" width="64" align="center">
            <template #default="{ row }">{{ row.overall_score ?? '-' }}</template>
          </el-table-column>
          <el-table-column label="开始时间" width="140" align="center">
            <template #default="{ row }">{{ (row.created_at || '').slice(0, 16) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="150" align="center">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="resumeSession(row.session_id)">
                {{ row.status === 'finished' ? '查看评估' : '继续面试' }}
              </el-button>
              <el-button link type="danger" size="small" @click="removeHistory(row)">
                {{ row.status === 'finished' ? '删除' : '放弃' }}
              </el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-empty v-else description="还没有面试记录，选择岗位开始第一次模拟面试" :image-size="48" />
      </template>

      <!-- 实时语音通话区 -->
      <template v-else-if="step === 'call' && session">
        <InterviewCallRoom
          :key="session.session_id"
          :session-id="session.session_id"
          :student-id="studentId"
          :want-feedback="setup.wantFeedback"
          :session="session"
          @finished="onCallFinished"
          @switch-classic="onSwitchClassic"
        />
      </template>

      <!-- 面试进行区 -->
      <template v-else-if="step === 'room' && session">
        <div class="room-head">
          <div class="room-title">
            <b>{{ session.职位名称 }}</b>
            <el-tag size="small" effect="plain">{{ session.mode_label }}</el-tag>
            <el-tag size="small" effect="plain">{{ session.difficulty_label }}</el-tag>
            <span class="room-progress">
              第 {{ Math.min(session.progress.answered + (session.current_question ? 1 : 0), session.max_questions) }}
              / {{ session.max_questions }} 题
            </span>
          </div>
          <div class="room-ops">
            <el-checkbox v-model="autoplay" size="small" :disabled="!tts.available.value">
              自动播放提问语音
            </el-checkbox>
            <el-button
              v-if="realtimeCapabilities.available"
              size="small"
              type="primary"
              plain
              :disabled="submitting || finishing || recording || transcribing"
              @click="switchToCall"
            >改用实时通话</el-button>
            <el-button
              size="small"
              type="primary"
              plain
              :loading="finishing"
              :disabled="session.progress.answered < 1 || submitting"
              @click="finishNow({ confirm: true })"
            >结束并评估</el-button>
          </div>
        </div>
        <el-progress
          class="room-bar"
          :percentage="Math.round((session.progress.answered / session.max_questions) * 100)"
          :stroke-width="8"
        />
        <div v-if="!tts.available.value" class="tts-hint">当前环境没有可用中文播报音色，可直接阅读题目文字。</div>
        <el-alert v-if="errorMsg" type="error" :title="errorMsg" :closable="false" class="room-error" />
        <div v-if="finishing" class="eval-stage">{{ evalStage }}</div>

        <!-- 上一题即时反馈 -->
        <div v-if="lastAnsweredTurn?.feedback" class="feedback-card">
          <div class="fb-head">
            <b>上一题反馈 · Q{{ lastAnsweredTurn.seq }}</b>
            <el-tag size="small" type="info" effect="plain">参考点评，不计入最终评分</el-tag>
          </div>
          <div class="fb-comment">{{ lastAnsweredTurn.feedback.comment }}</div>
          <div v-if="lastAnsweredTurn.feedback.hits?.length" class="fb-line">
            <span class="fb-tag hit">得分点</span>
            <span>{{ lastAnsweredTurn.feedback.hits.join('；') }}</span>
          </div>
          <div v-if="lastAnsweredTurn.feedback.missed?.length" class="fb-line">
            <span class="fb-tag miss">遗漏点</span>
            <span>{{ lastAnsweredTurn.feedback.missed.join('；') }}</span>
          </div>
          <div v-if="lastAnsweredTurn.feedback.tip" class="fb-line">
            <span class="fb-tag tip">下次这样答</span>
            <span>{{ lastAnsweredTurn.feedback.tip }}</span>
          </div>
        </div>

        <!-- 本场已回答回顾（作答时可回看） -->
        <el-collapse v-if="answeredTurns.length" class="answered-box">
          <el-collapse-item :title="`本场已回答（${answeredTurns.length} 题）`" name="answered">
            <div v-for="t in answeredTurns" :key="t.seq" class="answered-turn">
              <div class="at-q">
                <b>Q{{ t.seq }}</b>
                <el-tag v-if="t.skipped" size="small" type="warning" effect="plain" class="mini-tag">标记不会</el-tag>
                <el-tag v-if="t.is_followup" size="small" type="warning" effect="plain" class="mini-tag">追问</el-tag>
                {{ t.question }}
              </div>
              <div class="at-a">我的回答：{{ t.skipped ? '（标记不会，未作答）' : t.answer_text }}</div>
            </div>
          </el-collapse-item>
        </el-collapse>

        <template v-if="session.current_question">
          <div class="question-card">
            <div class="q-meta">
              <el-tag size="small" type="primary" effect="plain">
                Q{{ session.current_question.seq }} · {{ session.current_question.question_type || '面试题' }}
              </el-tag>
              <el-tag v-if="session.current_question.is_followup" size="small" type="warning" effect="plain">追问</el-tag>
              <el-tag v-if="session.current_question.focus" size="small" effect="plain" type="info">
                考察：{{ session.current_question.focus }}
              </el-tag>
              <el-button v-if="tts.available.value" size="small" plain @click="speakQuestion">播放提问</el-button>
              <el-button v-if="tts.speaking.value" size="small" link @click="tts.stop()">停止播报</el-button>
            </div>
            <div v-if="session.current_question.reaction" class="q-reaction">{{ session.current_question.reaction }}</div>
            <div class="q-text">{{ session.current_question.question }}</div>
          </div>

          <div class="answer-box">
            <div class="answer-label">
              <span>你的回答</span>
              <span class="voice-hint" v-if="!recorder.supported()">当前浏览器不支持录音，请直接输入文本</span>
            </div>
            <el-input
              v-model="answerDraft"
              type="textarea"
              :rows="7"
              :disabled="submitting"
              placeholder="点击下方「开始录音」用语音作答，或直接输入文字回答"
            />
            <div v-if="recording && liveSpeech.supported && liveSpeech.text.value" class="live-subtitle">
              实时字幕（参考）：{{ liveSpeech.text.value }}
            </div>
            <div class="voice-row">
              <template v-if="recording">
                <el-button type="danger" @click="stopRecording">
                  停止录音（{{ recordingSeconds }}/{{ MAX_RECORD_SECONDS }}s）
                </el-button>
                <span class="voice-tip">录音上限 {{ MAX_RECORD_SECONDS }} 秒，到时自动停止并转写；录音仅用于转写，不保存</span>
              </template>
              <template v-else-if="transcribing">
                <el-button type="primary" plain loading>正在转写…</el-button>
                <el-button plain @click="cancelTranscribe">取消转写</el-button>
              </template>
              <template v-else>
                <el-button
                  type="primary"
                  plain
                  :disabled="submitting || finishing || !recorder.supported()"
                  @click="startRecording"
                >开始录音</el-button>
                <el-button
                  v-if="pendingAudioBlob"
                  size="small"
                  link
                  type="primary"
                  :disabled="submitting"
                  @click="retryTranscribe"
                >重新转写</el-button>
              </template>
              <div class="voice-actions">
                <el-button
                  type="warning"
                  plain
                  :disabled="submitting || recording || transcribing || finishing"
                  @click="skipQuestion"
                >不会，跳过</el-button>
                <el-button
                  type="primary"
                  class="submit-btn"
                  :loading="submitting"
                  :disabled="!answerDraft.trim() || recording || transcribing || finishing"
                  @click="submitAnswer"
                >提交回答</el-button>
              </div>
            </div>
          </div>
        </template>
        <template v-else>
          <el-empty :description="session.progress.answered >= session.max_questions ? '本轮题目已全部作答，可以生成面试评估' : '等待生成下一题'">
            <el-button
              v-if="session.progress.answered >= session.max_questions"
              type="primary"
              :loading="finishing"
              @click="finishNow({ confirm: true })"
            >生成面试评估</el-button>
            <el-button v-else type="primary" plain :loading="submitting" @click="loadNextQuestion">
              生成下一题
            </el-button>
          </el-empty>
        </template>
      </template>

      <!-- 评估结果区（拆分为独立子组件） -->
      <InterviewResult
        v-else-if="step === 'result' && session?.evaluation"
        :session="session"
        :trend-rows="trendRows"
        :guidance-map="guidanceMap"
        :rubric-list="rubricList"
        :overall-rule="overallRule"
        :plan-loading="planLoading"
        :exporting="exporting"
        @add-plan="addToPlan"
        @export="downloadReport"
        @retry="startAnother"
        @go-plan="goPlan"
      />
    </el-card>

    <el-dialog v-model="planChoiceVisible" title="加入成长计划" width="480px">
      <div v-if="planChoiceTarget" class="plan-choice">
        <p>当前岗位已有一份当前成长计划：<b>{{ planChoiceTarget.title }}</b></p>
        <p>本场面试薄弱技能：{{ planChoiceWeakText }}</p>
        <p class="plan-choice-hint">
          「追加到当前计划」只新增面试薄弱项任务，保留现有进度；「重新生成整份计划」会把当前计划转为旧计划。
        </p>
      </div>
      <template #footer>
        <el-button @click="planChoiceVisible = false">取消</el-button>
        <el-button :loading="planLoading" @click="regenerateFromChoice">重新生成整份计划</el-button>
        <el-button type="primary" :loading="planLoading" @click="appendFromChoice">追加到当前计划</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  appendInterviewTasks,
  createInterviewSession,
  createPlan as createPlanApi,
  deleteInterviewSession,
  finishInterview,
  getInterviewRealtimeCapabilities,
  getInterviewSession,
  getPortrait,
  getStudent,
  downloadInterviewExport,
  listInterviewSessions,
  listPlans,
  listPortraits,
  nextInterviewQuestion,
  submitInterviewAnswer,
  transcribeInterviewAudio,
} from '../api'
import InterviewCallRoom from '../components/InterviewCallRoom.vue'
import InterviewResult from '../components/interview/InterviewResult.vue'
import { buildTrendRows } from '../components/interview/interviewFormat'
import { currentStudentId, setCurrentStudent } from '../composables/useStudent'
import { useLiveSpeech, useTts, useWavRecorder } from '../composables/useSpeech'
import { composeSpokenQuestion } from '../composables/realtimeSpeech'

const MAX_QUESTIONS = 6
const MAX_RECORD_SECONDS = 60

const DIFFICULTY_HINTS = {
  basic: '基础面：核心概念与常规实现',
  standard: '标准面：基础与项目各半',
  deep: '深挖面：原理、性能与故障排查',
}

const route = useRoute()
const router = useRouter()
const studentId = currentStudentId

const step = ref('setup')
const session = ref(null)
const history = ref([])
const studentName = ref('')
const answerDraft = ref('')
const answerDuration = ref(0)
const recording = ref(false)
const recordingSeconds = ref(0)
const transcribing = ref(false)
const submitting = ref(false)
const finishing = ref(false)
const exporting = ref(false)
const planLoading = ref(false)
const planChoiceVisible = ref(false)
const planChoiceTarget = ref(null)
const planChoiceWeakText = ref('')
const autoplay = ref(false)
const errorMsg = ref('')
const evalStage = ref('')
const pendingAudioBlob = ref(null)
const transcribeFailed = ref(false)
let transcribeController = null

const answeredTurns = computed(() =>
  (session.value?.turns || []).filter((t) => (t.answer_text || '').trim())
)
const lastAnsweredTurn = computed(() => {
  const list = answeredTurns.value
  return list.length ? list[list.length - 1] : null
})
const guidanceMap = computed(() => {
  const map = {}
  for (const g of session.value?.evaluation?.question_guidance || []) {
    map[g.seq] = g
  }
  return map
})
const rubricList = computed(
  () => session.value?.evaluation?.rubric || session.value?.rubric || []
)
const overallRule = computed(
  () => session.value?.evaluation?.overall_rule || session.value?.overall_rule || ''
)
const trendRows = computed(() => buildTrendRows(history.value, session.value))

const recorder = useWavRecorder()
const tts = useTts()
const liveSpeech = useLiveSpeech()

const setup = reactive({
  jobCode: '',
  jobOptions: [],
  jobSearching: false,
  mode: 'technical',
  difficulty: 'standard',
  wantFeedback: true,
  voiceMode: 'call',
  loading: false,
})

const realtimeCapabilities = ref({ available: false, asr: false, tts: false })
const difficultyHint = computed(() => DIFFICULTY_HINTS[setup.difficulty] || '')
const voiceModeHint = computed(() => {
  if (!realtimeCapabilities.value.available) return '实时语音暂不可用，当前用文字/录音作答'
  if (setup.voiceMode === 'classic') return '分步录音转写，或直接输入文字'
  return realtimeCapabilities.value.tts
    ? '连续语音对话，可随时打断'
    : '通话式连续对话：语音作答 + 浏览器播报题目'
})

const loadRealtimeCapabilities = async () => {
  try {
    const caps = await getInterviewRealtimeCapabilities()
    realtimeCapabilities.value = caps || { available: false }
  } catch {
    realtimeCapabilities.value = { available: false, asr: false, tts: false }
  }
  if (!realtimeCapabilities.value.available) setup.voiceMode = 'classic'
}

let recTimer = null

const searchJobs = async (query) => {
  setup.jobSearching = true
  try {
    const data = await listPortraits({ keyword: query || '', page_size: 20 })
    const seen = new Set()
    setup.jobOptions = (data.items || []).filter((it) => {
      const key = `${it.职位名称 || ''}|${it.公司全称 || ''}`
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
  } finally {
    setup.jobSearching = false
  }
}

const loadHistory = async () => {
  if (!studentId.value) return
  try {
    const data = await listInterviewSessions(studentId.value)
    history.value = data.items || []
  } catch {
    history.value = []
  }
}

const loadStudentName = async () => {
  if (!studentId.value) {
    studentName.value = ''
    return
  }
  try {
    const data = await getStudent(studentId.value)
    studentName.value = data.profile?.姓名 || `学生 ${studentId.value}`
  } catch {
    studentName.value = ''
  }
}

const syncSessionQuery = (sid) => {
  const query = { ...route.query, session_id: sid }
  router.replace({ path: '/interview', query })
}

const resetTranscribeState = () => {
  try { transcribeController?.abort() } catch { /* ignore */ }
  transcribeController = null
  transcribing.value = false
  pendingAudioBlob.value = null
  transcribeFailed.value = false
}

const useCallMode = () => setup.voiceMode === 'call' && !!realtimeCapabilities.value.available

const applySession = (data, { speak = false } = {}) => {
  session.value = data
  answerDraft.value = ''
  answerDuration.value = 0
  errorMsg.value = ''
  resetTranscribeState()
  if (data.status === 'finished' && data.evaluation) {
    step.value = 'result'
  } else if (useCallMode()) {
    step.value = 'call'
  } else {
    step.value = 'room'
    if (speak && autoplay.value && tts.available.value) speakQuestion()
  }
  syncSessionQuery(data.session_id)
}

const onCallFinished = async (payload) => {
  if (!payload) return
  session.value = payload
  errorMsg.value = ''
  step.value = 'result'
  await loadHistory()
}

const onSwitchClassic = async () => {
  if (!session.value) return
  tts.stop()
  liveSpeech.stop()
  clearRecTimer()
  recorder.cancel()
  recording.value = false
  resetTranscribeState()
  try {
    const data = await getInterviewSession(session.value.session_id, studentId.value)
    setup.voiceMode = 'classic'
    session.value = data
    if (data.status === 'finished' && data.evaluation) {
      step.value = 'result'
    } else {
      step.value = 'room'
    }
    syncSessionQuery(data.session_id)
  } catch (err) {
    errorMsg.value = err?.response?.data?.detail || '加载当前面试失败，请稍后重试'
  }
}

const switchToCall = () => {
  if (!session.value || !realtimeCapabilities.value.available) return
  tts.stop()
  liveSpeech.stop()
  clearRecTimer()
  recorder.cancel()
  recording.value = false
  resetTranscribeState()
  setup.voiceMode = 'call'
  step.value = 'call'
}

const resumeSession = async (sid) => {
  try {
    const data = await getInterviewSession(sid, studentId.value)
    if (data.status === 'in_progress') {
      if (data.voice_engine === 'classic') {
        setup.voiceMode = 'classic'
      } else if (data.voice_engine === 'cascaded' && realtimeCapabilities.value.available) {
        setup.voiceMode = 'call'
      }
    }
    applySession(data, { speak: true })
  } catch (err) {
    errorMsg.value = err?.response?.data?.detail || '加载面试会话失败，请重试'
  }
}

const startInterview = async () => {
  if (!setup.jobCode) return
  setup.loading = true
  errorMsg.value = ''
  try {
    const data = await createInterviewSession({
      student_id: studentId.value,
      job_code: setup.jobCode,
      report_id: Number(route.query.report_id) || undefined,
      mode: setup.mode,
      difficulty: setup.difficulty,
    })
    applySession(data, { speak: true })
    await loadHistory()
  } catch (err) {
    errorMsg.value = err?.response?.data?.detail || '创建面试会话失败，请重试'
  } finally {
    setup.loading = false
  }
}

const speakQuestion = () => {
  const q = session.value?.current_question
  if (!q?.question) return
  if (!tts.available.value) {
    ElMessage.info('当前环境没有可用中文播报音色，请直接阅读题目文字')
    return
  }
  tts.speak(composeSpokenQuestion(q.reaction, q.question))
}

const clearRecTimer = () => {
  if (recTimer) {
    clearInterval(recTimer)
    recTimer = null
  }
}

const startRecording = async () => {
  if (recording.value || transcribing.value) return
  errorMsg.value = ''
  tts.stop()
  try {
    await recorder.start()
    recording.value = true
    recordingSeconds.value = 0
    liveSpeech.clear()
    liveSpeech.start()
    clearRecTimer()
    recTimer = setInterval(() => {
      recordingSeconds.value += 1
      if (recordingSeconds.value >= MAX_RECORD_SECONDS) {
        clearRecTimer()
        ElMessage.info(`已达到 ${MAX_RECORD_SECONDS} 秒上限，自动停止录音并转写`)
        stopRecording()
      }
    }, 1000)
  } catch (err) {
    recording.value = false
    ElMessage.warning(err?.message || '无法开始录音，请检查麦克风权限或改用文本输入')
  }
}

const transcribeBlob = async (blob) => {
  if (!blob || !session.value) return
  transcribing.value = true
  transcribeFailed.value = false
  errorMsg.value = ''
  const ctrl = new AbortController()
  transcribeController = ctrl
  try {
    const form = new FormData()
    form.append('file', blob, 'answer.wav')
    const { text } = await transcribeInterviewAudio(session.value.session_id, studentId.value, form, {
      signal: ctrl.signal,
    })
    if (text) {
      const prefix = answerDraft.value.trim()
      answerDraft.value = prefix ? `${prefix} ${text}` : text
      pendingAudioBlob.value = null
      liveSpeech.clear()
      ElMessage.success('语音已转写为文本，请检查修改后提交')
    }
  } catch (err) {
    if (err?.code === 'ERR_CANCELED' || err?.name === 'CanceledError') {
      ElMessage.info('已取消转写，可点击「重新转写」或直接输入文本')
    } else {
      transcribeFailed.value = true
      ElMessage.warning(err?.response?.data?.detail || '语音识别失败，可点击「重新转写」或直接输入文本')
    }
  } finally {
    if (transcribeController === ctrl) transcribeController = null
    transcribing.value = false
  }
}

const stopRecording = async () => {
  if (!recording.value) return
  recording.value = false
  clearRecTimer()
  liveSpeech.stop()
  let result = null
  try {
    result = await recorder.stop()
  } catch (err) {
    ElMessage.warning(err?.message || '录音失败，请重试或改用文本输入')
    return
  }
  if (!result?.blob || !session.value) return
  answerDuration.value = result.durationS
  pendingAudioBlob.value = result.blob
  await transcribeBlob(result.blob)
}

const cancelTranscribe = () => {
  try { transcribeController?.abort() } catch { /* ignore */ }
}

const retryTranscribe = async () => {
  if (!pendingAudioBlob.value || transcribing.value) return
  await transcribeBlob(pendingAudioBlob.value)
}

const resetAnswerState = () => {
  answerDraft.value = ''
  answerDuration.value = 0
  resetTranscribeState()
  liveSpeech.clear()
}

const finishNow = async ({ confirm = true } = {}) => {
  if (!session.value || finishing.value) return
  if (confirm) {
    const answered = session.value.progress?.answered || 0
    const total = session.value.max_questions || MAX_QUESTIONS
    try {
      await ElMessageBox.confirm(
        `当前已完成 ${answered}/${total} 题，结束后将按已作答内容生成评估，未作答/标记不会的题目按缺少回答依据处理。确定结束并评估？`,
        '结束并评估',
        { type: 'info', confirmButtonText: '结束并评估', cancelButtonText: '继续作答' }
      )
    } catch {
      return
    }
  }
  finishing.value = true
  evalStage.value = '正在生成面试评估、评分依据与逐题参考答法，请稍候…'
  errorMsg.value = ''
  tts.stop()
  try {
    const data = await finishInterview(session.value.session_id, studentId.value)
    session.value = data
    step.value = 'result'
    await loadHistory()
  } catch (err) {
    errorMsg.value = err?.response?.data?.detail || '评估生成失败，请稍后重试'
  } finally {
    finishing.value = false
    evalStage.value = ''
  }
}

const applyAnswerResponse = async (res) => {
  session.value = res.session
  resetAnswerState()
  if (res.warning) errorMsg.value = res.warning
  if (res.finished) {
    await finishNow({ confirm: false })
    return
  }
  if (autoplay.value && res.next_question) speakQuestion()
}

const submitAnswer = async () => {
  const text = answerDraft.value.trim()
  if (!text || !session.value || submitting.value) return
  submitting.value = true
  errorMsg.value = ''
  tts.stop()
  try {
    const res = await submitInterviewAnswer(session.value.session_id, studentId.value, {
      answer_text: text,
      duration_s: answerDuration.value || 0,
      want_feedback: !!setup.wantFeedback,
      question_seq: session.value.current_question?.seq,
    })
    submitting.value = false
    await applyAnswerResponse(res)
  } catch (err) {
    errorMsg.value = err?.response?.data?.detail || '提交回答失败，请重试'
  } finally {
    submitting.value = false
  }
}

const skipQuestion = async () => {
  if (!session.value || submitting.value) return
  try {
    await ElMessageBox.confirm(
      '标记本题不会后将进入下一题，评估时按未作答处理（这一项缺少回答依据，不计分）。确定跳过？',
      '标记不会',
      { type: 'warning', confirmButtonText: '确定跳过', cancelButtonText: '继续作答' }
    )
  } catch {
    return
  }
  submitting.value = true
  errorMsg.value = ''
  tts.stop()
  try {
    const res = await submitInterviewAnswer(session.value.session_id, studentId.value, {
      answer_text: '',
      duration_s: 0,
      skipped: true,
      want_feedback: true,
      question_seq: session.value.current_question?.seq,
    })
    submitting.value = false
    await applyAnswerResponse(res)
  } catch (err) {
    errorMsg.value = err?.response?.data?.detail || '跳过失败，请重试'
  } finally {
    submitting.value = false
  }
}

const loadNextQuestion = async () => {
  if (!session.value) return
  submitting.value = true
  errorMsg.value = ''
  try {
    const data = await nextInterviewQuestion(session.value.session_id, studentId.value)
    session.value = data
    if (autoplay.value && data.current_question) speakQuestion()
  } catch (err) {
    errorMsg.value = err?.response?.data?.detail || '生成下一题失败，请重试'
  } finally {
    submitting.value = false
  }
}

const downloadReport = async () => {
  if (!session.value) return
  exporting.value = true
  try {
    const blob = await downloadInterviewExport(session.value.session_id, studentId.value)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `模拟面试报告_${session.value.职位名称 || session.value.session_id}.docx`
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('已导出面试报告')
  } catch (err) {
    ElMessage.error(err?.message || '导出失败，请稍后重试')
  } finally {
    exporting.value = false
  }
}

const _activePlanForCurrentJob = async () => {
  try {
    const data = await listPlans(studentId.value)
    return (data.items || []).find(
      (p) => p.status === 'active' && String(p.job_code || '') === String(session.value?.job_code || '')
    ) || null
  } catch {
    return null
  }
}

const _finishPlanAction = (planId, message) => {
  ElMessage.success(message)
  planChoiceVisible.value = false
  router.push({
    path: '/plan',
    query: {
      student_id: studentId.value,
      ...(session.value?.job_code ? { job_code: session.value.job_code } : {}),
      ...(planId ? { plan_id: planId } : {}),
      ...(session.value?.session_id ? { interview_session_id: session.value.session_id } : {}),
    },
  })
}

const _regeneratePlan = async (askReplace = true) => {
  if (!session.value) return
  const weak = (session.value.evaluation || {}).weak_skills || []
  if (askReplace) {
    try {
      await ElMessageBox.confirm(
        '继续生成会把当前岗位的现有计划转为旧计划（只读，可查看），是否继续？',
        '替换当前计划',
        { type: 'warning', confirmButtonText: '继续生成', cancelButtonText: '取消' }
      )
    } catch {
      return
    }
  }
  planLoading.value = true
  try {
    const created = await createPlanApi({
      student_id: studentId.value,
      job_code: session.value.job_code,
      weekly_hours: 10,
      interview_session_id: session.value.session_id,
    })
    _finishPlanAction(
      created?.id,
      weak.length ? `已生成成长计划并纳入本次薄弱技能：${weak.join('、')}` : '成长计划已生成'
    )
  } catch {
    /* 错误提示由请求拦截器统一弹出 */
  } finally {
    planLoading.value = false
  }
}

const appendFromChoice = async () => {
  const plan = planChoiceTarget.value
  if (!plan || !session.value || planLoading.value) return
  planLoading.value = true
  try {
    const res = await appendInterviewTasks(plan.id, {
      interview_session_id: session.value.session_id,
    })
    const added = res.added_skills || []
    const skipped = res.skipped_skills || []
    let msg = added.length ? `已追加面试任务：${added.join('、')}` : '本次薄弱技能已全部在计划中'
    if (skipped.length) msg += `；已跳过：${skipped.join('、')}`
    _finishPlanAction(res.plan?.id || plan.id, msg)
  } catch {
    /* 错误提示由请求拦截器统一弹出 */
  } finally {
    planLoading.value = false
  }
}

const regenerateFromChoice = async () => {
  if (planLoading.value) return
  await _regeneratePlan(true)
}

const addToPlan = async () => {
  if (!session.value) return
  const ev = session.value.evaluation || {}
  const weak = ev.weak_skills || []
  if (!weak.length) {
    ElMessage.warning('本次面试未识别到标准薄弱技能，暂无可加入计划的薄弱项')
    return
  }
  const activePlan = await _activePlanForCurrentJob()
  if (activePlan) {
    planChoiceTarget.value = activePlan
    planChoiceWeakText.value = weak.join('、')
    planChoiceVisible.value = true
    return
  }
  try {
    await ElMessageBox.confirm(
      `将把本次薄弱技能带入学习计划：${weak.join('、')}\n` +
        '计划会综合你的报告行动计划与本次面试薄弱技能生成，每周可投入按默认 10 小时（生成后可在成长计划页调整）。确定生成？',
      '加入成长计划',
      { type: 'info', confirmButtonText: '确认生成', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  await _regeneratePlan(false)
}

const goPlan = () => {
  router.push({
    path: '/plan',
    query: {
      student_id: studentId.value,
      ...(session.value?.job_code ? { job_code: session.value.job_code } : {}),
      ...(session.value?.session_id ? { interview_session_id: session.value.session_id } : {}),
    },
  })
}

const backToSetup = () => {
  tts.stop()
  liveSpeech.stop()
  clearRecTimer()
  recorder.cancel()
  recording.value = false
  resetTranscribeState()
  step.value = 'setup'
  session.value = null
  errorMsg.value = ''
  evalStage.value = ''
  const query = { ...route.query }
  delete query.session_id
  router.replace({ path: '/interview', query })
  loadHistory()
}

const startAnother = () => {
  setup.jobCode = session.value?.job_code || setup.jobCode
  setup.mode = session.value?.mode || setup.mode
  setup.difficulty = session.value?.difficulty || setup.difficulty
  backToSetup()
}

const removeHistory = async (row) => {
  const isFinished = row.status === 'finished'
  try {
    await ElMessageBox.confirm(
      isFinished
        ? `确定删除「${row.职位名称}」的这次面试记录吗？删除后评估与问答将无法恢复。`
        : `确定放弃「${row.职位名称}」这次进行中的面试吗？已作答内容将被删除。`,
      isFinished ? '删除面试记录' : '放弃进行中面试',
      { type: 'warning', confirmButtonText: isFinished ? '删除' : '放弃', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  try {
    await deleteInterviewSession(row.session_id, studentId.value)
    ElMessage.success(isFinished ? '面试记录已删除' : '已放弃进行中的面试')
    if (session.value?.session_id === row.session_id) {
      backToSetup()
    } else {
      await loadHistory()
    }
  } catch {
    /* 拦截器已提示 */
  }
}

const inProgressRoom = () =>
  (step.value === 'room' || step.value === 'call') && session.value?.status === 'in_progress'

onBeforeRouteLeave(async () => {
  if (inProgressRoom()) {
    try {
      await ElMessageBox.confirm(
        '面试尚未结束，离开后可在历史面试中点击「继续面试」恢复。确定离开？',
        '离开模拟面试',
        { type: 'info', confirmButtonText: '确定离开', cancelButtonText: '留在本页' }
      )
      return true
    } catch {
      return false
    }
  }
  return true
})

const onBeforeUnload = (e) => {
  if (inProgressRoom()) {
    e.preventDefault()
    e.returnValue = ''
  }
}

watch(currentStudentId, async (id) => {
  if (!id) {
    studentName.value = ''
    history.value = []
    return
  }
  // 切换学生后回到准备区，避免把上一场面试继续展示给新学生
  if (step.value !== 'setup') backToSetup()
  await loadStudentName()
  await loadHistory()
})

onMounted(async () => {
  window.addEventListener('beforeunload', onBeforeUnload)
  if (route.query.student_id) setCurrentStudent(Number(route.query.student_id))
  if (!studentId.value) return
  await loadStudentName()
  await loadRealtimeCapabilities()
  await searchJobs('')
  const qJob = route.query.job_code
  if (qJob) {
    const code = String(qJob)
    try {
      const d = await getPortrait(code)
      if (!setup.jobOptions.some((it) => it.job_code === code)) {
        setup.jobOptions = [
          { job_code: code, 职位名称: d.职位名称, 公司全称: d.公司全称 },
          ...setup.jobOptions,
        ]
      }
    } catch { /* 岗位无画像仍允许继续 */ }
    setup.jobCode = code
  }
  await loadHistory()
  const qSession = Number(route.query.session_id || 0)
  if (qSession) {
    await resumeSession(qSession)
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', onBeforeUnload)
  tts.dispose()
  liveSpeech.stop()
  clearRecTimer()
  recorder.cancel()
  try { transcribeController?.abort() } catch { /* ignore */ }
  transcribeController = null
})
</script>

<style scoped>
.card-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.head-left { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; }
.card-title { font-weight: 600; }
.header-note { font-size: 14px; color: var(--warm-text-muted); }
.empty-wrap { padding: 16px 0; }
.setup-box { background: #f7f8fa; border-radius: 10px; padding: 14px; margin-bottom: 8px; }
.setup-form :deep(.el-form-item) { margin-bottom: 12px; }
.setup-note { font-size: 14px; color: var(--warm-text-secondary); line-height: 1.6; }
.setup-tip { margin-left: 12px; font-size: 13px; color: var(--warm-text-muted); }
.inline-tip { margin-left: 10px; font-size: 13px; color: var(--warm-text-muted); }
.sec-title { margin: 14px 0 8px; color: var(--warm-text); font-weight: 600; }
.room-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.room-title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; color: var(--warm-text); }
.room-progress { font-size: 14px; color: var(--warm-text-muted); }
.room-ops { display: flex; align-items: center; gap: 10px; }
.room-bar { margin: 8px 0 12px; }
.room-error { margin-bottom: 10px; }
.tts-hint { font-size: 13px; color: var(--warm-text-muted); margin-bottom: 8px; }
.eval-stage { font-size: 14px; color: var(--warm-text-secondary); margin-bottom: 10px; }
.feedback-card {
  border: 1px solid #e8eef5;
  border-radius: 10px;
  padding: 12px 14px;
  margin-bottom: 12px;
  background: #f8fbff;
}
.fb-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; color: var(--warm-text); }
.fb-comment { font-size: 13.5px; color: var(--warm-text); line-height: 1.8; margin-bottom: 6px; }
.fb-line { font-size: 14px; color: var(--warm-text-secondary); line-height: 1.8; display: flex; gap: 8px; align-items: baseline; }
.fb-tag { flex-shrink: 0; font-size: 13px; padding: 1px 6px; border-radius: 999px; background: #eef2f7; color: var(--warm-text-muted); }
.fb-tag.hit { background: #e9f4ec; color: #3f9d5c; }
.fb-tag.miss { background: #fdf3e6; color: #b7791f; }
.fb-tag.tip { background: #eef2ff; color: #4b5cc4; }
.question-card {
  border: 1px solid var(--glass-border, #e5e7eb);
  border-radius: 10px;
  padding: 14px 16px;
  margin-bottom: 14px;
  background: #fff;
}
.q-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.q-reaction { margin-bottom: 6px; font-size: 15px; line-height: 1.8; color: var(--warm-text-secondary); }
.q-text { font-size: 16px; line-height: 1.8; color: var(--warm-text); font-weight: 500; }
.answered-box { margin-bottom: 12px; }
.answered-turn { padding: 6px 0; border-bottom: 1px dashed #eef0f2; }
.answered-turn:last-child { border-bottom: none; }
.mini-tag { margin: 0 4px; }
.at-q { color: var(--warm-text); line-height: 1.7; }
.at-a { margin-top: 4px; color: var(--warm-text-secondary); font-size: 14px; line-height: 1.7; white-space: pre-wrap; }
.answer-box { margin-bottom: 8px; }
.answer-label { display: flex; justify-content: space-between; align-items: center; font-size: 14px; color: var(--warm-text-secondary); margin-bottom: 6px; }
.voice-hint { font-size: 13px; color: #b7791f; }
.live-subtitle { font-size: 14px; color: var(--warm-text-muted); margin-top: 6px; line-height: 1.7; }
.voice-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-top: 10px; }
.voice-tip { font-size: 13px; color: var(--warm-text-muted); }
.voice-actions { margin-left: auto; display: flex; align-items: center; gap: 8px; }
.submit-btn { margin-left: 0; }
.eval-head { display: flex; gap: 18px; align-items: center; padding: 12px; background: #f7f8fa; border-radius: 10px; margin-bottom: 10px; }
.eval-score { text-align: center; padding: 0 12px; }
.eval-num { font-size: 40px; font-weight: 700; color: var(--warm-text); line-height: 1.1; }
.eval-unit { font-size: 13px; color: var(--warm-text-muted); }
.eval-meta { flex: 1; min-width: 0; }
.eval-job { font-weight: 600; color: var(--warm-text); margin-bottom: 4px; }
.eval-summary { font-size: 14px; color: var(--warm-text-secondary); line-height: 1.8; margin-bottom: 8px; white-space: pre-wrap; }
.eval-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.plan-hint { font-size: 13px; color: var(--warm-text-muted); line-height: 1.7; margin-top: 6px; }
.plan-choice p { margin: 0 0 8px; font-size: 14px; line-height: 1.7; color: var(--warm-text); }
.plan-choice-hint { color: var(--warm-text-muted); font-size: 13px; }
.eval-warning { margin-bottom: 8px; }
.dim-card { border: 1px solid var(--glass-border, #e5e7eb); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; }
.dim-head { display: flex; align-items: center; gap: 10px; }
.dim-name { width: 84px; font-size: 14px; color: var(--warm-text); font-weight: 500; flex-shrink: 0; }
.dim-bar { flex: 1; }
.dim-score { width: 46px; text-align: right; font-weight: 600; font-size: 14px; }
.dim-comment { font-size: 14px; color: var(--warm-text-secondary); line-height: 1.7; margin-top: 6px; }
.dim-evidence { display: flex; align-items: baseline; gap: 8px; margin-top: 6px; font-size: 14px; color: var(--warm-text-muted); }
.quote-text { color: var(--warm-text-secondary); }
.dim-evidence.missing .quote-text { color: #c2554f; }
.rubric-box { background: #f7f8fa; border-radius: 8px; padding: 10px 12px; font-size: 14px; color: var(--warm-text-secondary); line-height: 1.8; }
.rubric-rule { color: var(--warm-text); margin-bottom: 4px; }
.rubric-row { display: flex; gap: 8px; }
.rubric-name { width: 84px; flex-shrink: 0; color: var(--warm-text); }
.rubric-desc { flex: 1; min-width: 0; }
.eval-grid { margin-top: 4px; }
.plain-list { margin: 0; padding-left: 18px; color: var(--warm-text-secondary); font-size: 14px; line-height: 1.9; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.delta { margin-left: 4px; font-size: 13px; }
.delta.up { color: #3f9d5c; }
.delta.down { color: #c2554f; }
.dim-chip { display: inline-block; margin-right: 8px; font-size: 13px; color: var(--warm-text-secondary); white-space: nowrap; }
.review-head { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.review-focus, .review-duration { font-size: 13px; color: var(--warm-text-muted); }
.review-q { font-weight: 500; color: var(--warm-text); margin-bottom: 6px; line-height: 1.7; }
.review-a { font-size: 14px; color: var(--warm-text-secondary); line-height: 1.8; white-space: pre-wrap; }
.review-label { color: var(--warm-text-muted); }
.voice-metrics { font-size: 13px; color: var(--warm-text-muted); margin-top: 6px; }
.review-block { margin-top: 10px; padding: 8px 10px; background: #f8f9fb; border-radius: 8px; font-size: 14px; color: var(--warm-text-secondary); line-height: 1.8; }
.review-block.guidance { background: #f7faf8; }
.rb-title { font-weight: 600; color: var(--warm-text); margin-bottom: 4px; }
.rb-text.pre { white-space: pre-wrap; }
.rb-line { color: var(--warm-text-secondary); }
.rb-source { font-size: 13px; color: var(--warm-text-muted); margin-top: 4px; }
.rb-note { font-size: 13px; color: var(--warm-text-muted); margin-top: 4px; }
</style>
