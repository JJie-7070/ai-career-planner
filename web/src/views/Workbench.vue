<template>
  <div class="wb">
    <!-- 对话 header：会话标题（可重命名） + 学生速览抽屉开关 -->
    <header class="wb-head">
      <div class="wb-head-side wb-head-left">
        <template v-if="students.length > 1">
          <el-select
            v-model="studentId"
            class="student-pick"
            filterable
            placeholder="切换画像"
            :loading="loading"
            @change="loadStudent"
          >
            <el-option
              v-for="s in students"
              :key="s.student_id"
              :value="s.student_id"
              :label="profileLabel(s)"
            />
          </el-select>
        </template>
      </div>
      <div class="wb-session">
        <template v-if="!editingTitle">
          <span class="wb-session-title" :title="activeSessionTitle || '新对话'">
            {{ activeSessionTitle || '新对话' }}
          </span>
          <el-button
            v-if="activeSessionId"
            class="wb-title-edit"
            link
            size="small"
            title="重命名对话"
            aria-label="重命名对话"
            @click="startTitleEdit"
          >
            <el-icon><Edit /></el-icon>
          </el-button>
        </template>
        <div v-else class="wb-title-form">
          <el-input
            ref="titleInputRef"
            v-model="titleDraft"
            class="wb-title-input"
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
      <div class="wb-head-side wb-head-right">
        <el-button size="small" plain class="wb-handle" @click="panelOpen = !panelOpen">
          {{ panelOpen ? '收起速览 »' : '« 学生速览' }}
        </el-button>
      </div>
    </header>

    <!-- 对话主体（贴边占满：loadStudent 置空 student 不得卸载 AgentPanel，以 studentId 为挂载条件） -->
    <div ref="bodyEl" class="wb-body">
      <div class="wb-chat">
        <div v-if="!booted" class="wb-boot">
          <el-skeleton :rows="4" animated />
        </div>
        <AgentPanel
          v-else
          :student-id="studentId"
          hide-header
          @refresh="loadStudent"
          @pick-job="goMatchJob"
          @student-bound="onStudentBound"
        />
      </div>

      <!-- 速览面板：拉出后与对话分栏共享空间，分隔条可拖拽调宽 -->
      <template v-if="panelOpen">
        <div
          class="wb-divider"
          role="separator"
          aria-orientation="vertical"
          title="拖拽调整宽度"
          @mousedown.prevent="startResize"
        ></div>
        <aside class="wb-panel" :style="{ width: panelWidth + 'px' }">
          <div class="panel-head">学生速览</div>
          <div class="panel-scroll">
          <div class="drawer-inner" v-if="student">
        <!-- 行动轨（数据驱动，跨标签一致；抽屉内纵排） -->
        <div class="drawer-section-title">六步行动轨</div>
        <div class="rail">
          <div
            v-for="(step, i) in rail"
            :key="step.key"
            class="rail-step"
            :class="{ done: step.done, current: currentStep === i }"
          >
            <div class="rail-dot">{{ step.done ? '✓' : i + 1 }}</div>
            <div class="rail-body">
              <div class="rail-name">{{ step.name }}</div>
              <div class="rail-desc">{{ step.desc }}</div>
              <el-button link type="primary" size="small" @click="$router.push(step.go)">
                {{ step.done ? '查看' : '去' + step.action }}
              </el-button>
            </div>
          </div>
        </div>

        <!-- 速览四卡 -->
        <div class="drawer-section-title">最近匹配</div>
        <div v-for="h in recentMatches" :key="h.id" class="row-item" @click="goMatchJob(h)">
          <span class="row-main">{{ h.职位名称 || h.job_name || '目标岗位' }}</span>
          <span class="row-score">{{ h.total }}</span>
          <el-tag :type="levelTag(h.grade)" size="small">{{ h.grade }}</el-tag>
          <span class="row-time">{{ (h.created_at || '').slice(0, 16) }}</span>
        </div>
        <el-empty v-if="!matchHistory.length" description="还没有匹配记录：选一个目标岗位发起匹配" :image-size="48" />

        <div class="drawer-section-title">生涯报告与求职准备</div>
        <template v-if="latestReport">
          <div class="row-item" @click="$router.push('/reports')">
            <span class="row-main">{{ latestReport.职位名称 || latestReport.job_name || latestReport.job_code }}{{ latestReport.公司全称 ? ' · ' + latestReport.公司全称 : '' }}</span>
            <el-tag :type="latestReport.complete ? 'success' : 'warning'" size="small">
              {{ latestReport.complete ? '报告完整' : '有缺失' }}
            </el-tag>
            <span class="row-time">{{ (latestReport.created_at || '').slice(0, 16) }}</span>
          </div>
          <div class="sub-note">
            <el-button link type="primary" size="small" @click="$router.push('/prep')">
              去求职准备
            </el-button>
          </div>
        </template>
        <el-empty v-else description="还没有生涯报告：完成人岗匹配后即可生成" :image-size="48" />

        <div class="drawer-section-title">方向推荐指数</div>
        <template v-if="directionScores.length">
          <div v-for="d in directionScores" :key="d.job_code" class="dir-row" @click="goMatchJob(d)">
            <span class="dir-name">{{ d.name }}</span>
            <el-progress class="dir-bar" :percentage="Math.round(d.score)" :stroke-width="10" :color="progressColorFn" :show-text="false" />
            <span class="dir-score">{{ d.score }}</span>
          </div>
        </template>
        <el-empty
          v-else
          :description="matrixReady ? '暂无方向推荐：去探方向更新方向推荐' : '方向推荐尚未计算：去探方向生成'"
          :image-size="48"
        >
          <el-button type="primary" plain size="small" @click="$router.push('/explore')">去探方向</el-button>
        </el-empty>

        <div class="drawer-section-title">成长计划</div>
        <div class="header-note">评估周期 2 周｜指标：方向匹配分 · 技能命中数 · 画像完整度</div>
        <template v-if="plans.length">
          <div v-for="p in plans.slice(0, 2)" :key="p.id" class="row-item plan-item">
            <span class="row-main">
              {{ formatPlanTitle(p.title) }}
              <el-tag v-if="p.待同步技能 > 0" size="small" type="warning" effect="plain">
                {{ p.待同步技能 }} 项技能待记入画像
              </el-tag>
            </span>
            <el-progress
              class="plan-bar"
              :percentage="p.进度.总数 ? Math.round((p.进度.完成 / p.进度.总数) * 100) : 0"
              :stroke-width="8"
              :color="progressColorFn"
            />
            <span class="plan-text">{{ p.进度.完成 }}/{{ p.进度.总数 }}</span>
          </div>
        </template>
        <el-empty v-else description="还没有成长计划：完成报告或匹配后即可生成" :image-size="48" />
        <el-button class="drawer-foot-link" link type="primary" @click="$router.push('/plan')">去成长计划</el-button>
      </div>
      <el-empty v-else description="生成画像后查看速览" />
          </div>
        </aside>
      </template>
    </div>
  </div>
</template>

<script setup>
// 学生工作台（第二批改造）：对话贴边占满内容区，行动轨 + 四卡收进右侧速览面板。
// 面板与对话分栏共享空间，分隔条可拖拽调宽（宽度记忆到 localStorage）。
// 行动轨完成态由数据库事实驱动（跨标签一致），flow 仅补充"进行中岗位"副标题。
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  agentRenameSession,
  getMatrix,
  getResumeDocuments,
  getStudent,
  listInterviewSessions,
  listPlans,
  listReports,
  listStudents,
  getMatchHistory,
} from '../api'
import AgentPanel from '../components/agent/AgentPanel.vue'
import { flow, setFlow } from '../composables/useFlow'
import { currentStudentId, setCurrentStudent } from '../composables/useStudent'
import { setGuideSuppressed } from '../composables/useGuideAssistant'
import {
  activeSessionId,
  activeSessionTitle,
  touchSessions,
} from '../composables/useAgentSession'

const router = useRouter()
const loading = ref(true)
const booted = ref(false)
const panelOpen = ref(false)
const PANEL_WIDTH_KEY = 'wb_panel_width'
const panelWidth = ref(Number(localStorage.getItem(PANEL_WIDTH_KEY)) || 440)
const bodyEl = ref(null)

// 分隔条拖拽：宽度 = body 右缘到鼠标的距离
const startResize = (downEvt) => {
  downEvt.preventDefault()
  const onMove = (ev) => {
    const rect = bodyEl.value?.getBoundingClientRect()
    if (!rect) return
    const w = rect.right - ev.clientX
    const maxW = Math.max(340, rect.width - 380) // 给对话至少留 380px
    panelWidth.value = Math.round(Math.min(760, Math.max(320, Math.min(maxW, w))))
  }
  const onUp = () => {
    document.body.style.cursor = ''
    document.body.style.userSelect = ''
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
    localStorage.setItem(PANEL_WIDTH_KEY, String(panelWidth.value))
  }
  document.body.style.cursor = 'col-resize'
  document.body.style.userSelect = 'none'
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}
const students = ref([])
const studentId = ref(null)
const student = ref(null)
const matchHistory = ref([])
const reports = ref([])
const plans = ref([])
const matrix = ref(null)
const prepDone = ref(false)
const editingTitle = ref(false)
const titleDraft = ref('')
const titleSaving = ref(false)
const titleInputRef = ref(null)

const startTitleEdit = async () => {
  if (!activeSessionId.value) return
  titleDraft.value = activeSessionTitle.value || ''
  editingTitle.value = true
  await nextTick()
  titleInputRef.value?.focus?.()
}
const cancelTitleEdit = () => {
  editingTitle.value = false
  titleDraft.value = ''
}
const saveTitle = async () => {
  if (!activeSessionId.value || titleSaving.value) return
  titleSaving.value = true
  try {
    const res = await agentRenameSession(activeSessionId.value, {
      student_id: studentId.value,
      title: titleDraft.value,
    })
    activeSessionTitle.value = res.title || '新对话'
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

const profileLabel = (s) =>
  `${s.name || '学生 ' + s.student_id}（${s.remark || s.专业 || '专业未填'}）`
const progressColorFn = (v) => (v >= 80 ? '#67c23a' : v >= 60 ? '#e6a23c' : '#f56c6c')
const levelTag = (lv) =>
  (/较高|优秀|A/.test(lv || '') ? 'success' : /中等|良好|B/.test(lv || '') ? 'warning' : 'info')

const latestReport = computed(() => reports.value[0] || null)
// 同一岗位同一分数只保留最新一条，避免速览里出现多条无差别重复记录
const recentMatches = computed(() => {
  const seen = new Set()
  const out = []
  for (const h of matchHistory.value) {
    const key = `${h.job_code || h.job_name || h.职位名称 || ''}|${h.total}`
    if (seen.has(key)) continue
    seen.add(key)
    out.push(h)
    if (out.length >= 3) break
  }
  return out
})
const formatPlanTitle = (title) =>
  String(title || '')
    .replace(/（每周约[^）]*小时）/g, '')
    .replace(/（来自[^）]*）/g, '')
    .trim()

const rail = computed(() => [
  {
    key: 'profile', name: '我的画像', done: true, action: '管理画像',
    desc: student.value ? `完整度 ${Math.round(student.value.completeness || 0)}%` : '', go: '/student',
  },
  {
    key: 'explore', name: '探方向', done: directionScores.value.length > 0, action: '看方向',
    desc: directionScores.value.length ? `推荐 ${directionScores.value.length} 个方向` : '方向推荐与市场需求',
    go: '/explore',
  },
  {
    key: 'match', name: '人岗匹配', done: matchHistory.value.length > 0, action: '发起匹配',
    desc: matchHistory.value.length
      ? (recentMatches.value[0]?.职位名称 ? `当前目标：${recentMatches.value[0].职位名称}` : `已匹配 ${matchHistory.value.length} 次`)
      : '选目标岗位看差距',
    go: '/match',
  },
  {
    key: 'report', name: '生涯报告', done: reports.value.length > 0, action: '生成报告',
    desc: reports.value.length ? `共 ${reports.value.length} 份报告` : '查看或生成报告',
    go: '/reports',
  },
  {
    key: 'prep', name: '求职准备', done: prepDone.value, action: '准备',
    desc: prepDone.value ? '已完成简历优化或模拟面试' : '简历优化与模拟面试',
    go: '/prep',
  },
  {
    key: 'plan', name: '成长计划', done: plans.value.length > 0, action: '生成计划',
    desc: plans.value.length ? `共 ${plans.value.length} 份成长计划` : '补齐短板并复测',
    go: '/plan',
  },
])
const currentStep = computed(() => {
  const idx = rail.value.findIndex((s) => !s.done)
  return idx === -1 ? rail.value.length : idx
})

const directionScores = computed(() => {
  const m = matrix.value
  if (!m?.batch_id || !studentId.value) return []
  const idx = m.学生.findIndex((s) => Number(s.student_id) === Number(studentId.value))
  if (idx === -1) return []
  return m.岗位
    .map((j, k) => ({ job_code: j.job_code, name: j.职位名称, score: m.matrix[idx]?.[k] }))
    .filter((c) => c.score != null)
    .sort((a, b) => b.score - a.score)
    .slice(0, 4)
})
const matrixReady = computed(() => !!matrix.value?.batch_id)

const goMatchJob = (item) => {
  router.push({ path: '/match', query: { student_id: studentId.value, job_code: item.job_code } })
}

const onStudentBound = async (id) => {
  if (!id) return
  setCurrentStudent(id)
  studentId.value = id
  await loadStudent()
}

// 学生切换同步全局状态（侧边栏历史区读取）
watch(studentId, (v) => setCurrentStudent(v))
watch(activeSessionId, () => cancelTitleEdit())
// 速览面板展开时隐藏全局引导浮球，避免压住面板内容
watch(panelOpen, (open) => setGuideSuppressed(open))
onBeforeUnmount(() => setGuideSuppressed(false))

const loadStudent = async () => {
  student.value = null
  matchHistory.value = []
  reports.value = []
  plans.value = []
  prepDone.value = false
  if (!studentId.value) return
  loading.value = true
  try {
    const [studentList, detail, history, reportData, planData, interviewData, resumeDocs] = await Promise.all([
      listStudents().catch(() => ({ items: students.value })),
      getStudent(studentId.value),
      getMatchHistory(studentId.value),
      listReports(studentId.value),
      listPlans(studentId.value),
      listInterviewSessions(studentId.value).catch(() => ({ items: [] })),
      getResumeDocuments(studentId.value).catch(() => ({ items: [] })),
    ])
    students.value = studentList.items || []
    const s = students.value.find((x) => Number(x.student_id) === Number(studentId.value))
    if (s && Number(flow.student_id) !== Number(studentId.value)) {
      // 切换学生（或首次对齐）：重置下游岗位/完成态，避免上一位学生的预填残留
      setFlow({
        student_id: studentId.value,
        student_name: s.name,
        job_code: '',
        job_name: '',
        match_done: false,
        report_done: false,
      })
    }
    student.value = detail
    matchHistory.value = history.items || []
    reports.value = (reportData.items || []).filter((r) => r.student_id === Number(studentId.value))
    plans.value = planData.items || []
    prepDone.value =
      (interviewData.items || []).some((s) => s.status === 'finished') ||
      (resumeDocs.items || []).length > 0
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  loading.value = true
  try {
    const [data, m] = await Promise.all([listStudents(), getMatrix(50).catch(() => null)])
    students.value = data.items
    matrix.value = m
    // 优先恢复全局当前学生（localStorage），其次流程状态，最后首个学生
    const preferred =
      students.value.find((x) => Number(x.student_id) === Number(currentStudentId.value)) ||
      students.value.find((x) => Number(x.student_id) === Number(flow.student_id)) ||
      students.value[0]
    if (preferred) {
      setCurrentStudent(preferred.student_id)
      studentId.value = preferred.student_id
    }
    await loadStudent()
  } finally {
    booted.value = true
    loading.value = false
  }
})
</script>

<style scoped>
/* 工作台贴边布局：对话成为页面主体（D2 单容器的唯一例外，产品形态优先） */
.wb { height: 100%; display: flex; flex-direction: column; min-height: 0; }
.wb-head {
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: center;
  gap: 12px;
  padding: 10px 16px;
  border-bottom: 1px solid #e5e7eb;
  background: #fff;
  flex-shrink: 0;
}
.wb-head-side { display: flex; align-items: center; min-width: 0; }
.wb-head-left { justify-content: flex-start; gap: 10px; }
.wb-head-right { justify-content: flex-end; }
.student-pick { width: 240px; flex-shrink: 0; }
.wb-session {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 0;
  max-width: min(60vw, 560px);
}
.wb-session-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--warm-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 1.6;
}
.wb-title-edit { color: var(--warm-text-muted); opacity: 0.55; padding: 2px; }
.wb-title-edit:hover { opacity: 1; color: var(--warm-text); }
.wb-title-form { display: flex; align-items: center; gap: 6px; min-width: 0; }
.wb-title-input { width: 280px; }

.wb-body { flex: 1; min-height: 0; display: flex; padding: 0 0 12px 16px; }
.wb-chat { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.wb-chat > * { flex: 1; min-width: 0; }
.wb-boot { padding: 24px 32px; }
.wb-empty { display: flex; align-items: center; justify-content: center; }

/* 速览面板：与对话分栏，分隔条可拖拽（可见握把提示可拖） */
.wb-divider {
  position: relative;
  width: 6px;
  margin: 0 2px;
  border-radius: 999px;
  cursor: col-resize;
  flex-shrink: 0;
  transition: background 0.12s ease;
}
.wb-divider::after {
  content: '';
  position: absolute;
  left: 50%;
  top: 50%;
  width: 2px;
  height: 40px;
  transform: translate(-50%, -50%);
  border-radius: 999px;
  background: #d8dce2;
  transition: background 0.12s ease;
}
.wb-divider:hover { background: #f0f1f3; }
.wb-divider:hover::after { background: #aeb4bd; }
.wb-panel {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  background: #fff;
  border-left: 1px solid #e5e7eb;
  min-width: 0;
}
.panel-head {
  flex-shrink: 0;
  padding: 10px 16px;
  font-weight: 600;
  color: var(--warm-text);
  border-bottom: 1px solid #f0f1f3;
}
.panel-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 0 16px; }

/* 抽屉内：行动轨纵排 + 四卡堆叠 */
.drawer-inner { padding-bottom: 24px; }
.drawer-section-title {
  font-weight: 600;
  color: var(--warm-text);
  margin: 16px 0 6px;
  padding-top: 10px;
  border-top: 1px solid #f0f1f3;
}
.drawer-section-title:first-of-type { border-top: none; margin-top: 0; padding-top: 0; }
.header-note { font-size: 13px; color: var(--warm-text-muted); line-height: 1.7; }
.drawer-foot-link { margin-top: 12px; }

.rail { display: flex; flex-direction: column; gap: 8px; }
.rail-step {
  display: flex;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f7f8fa;
  min-width: 0;
}
.rail-step.current { background: #eef1f4; }
.rail-dot {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: #c9cdd4;
  color: #fff;
  font-size: 14px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.rail-step.done .rail-dot { background: #67c23a; }
.rail-step.current .rail-dot { background: var(--warm-accent, #1f2329); }
.rail-body { min-width: 0; }
.rail-name { font-weight: 600; color: var(--warm-text); font-size: 15px; }
.rail-desc {
  font-size: 13px;
  color: var(--warm-text-muted);
  margin: 2px 0 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 列表行 */
.row-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 0;
  border-bottom: 1px dashed #e5e7eb;
  cursor: pointer;
}
.row-item:last-of-type { border-bottom: none; }
.row-main { flex: 1; color: var(--warm-text); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-score { font-weight: 700; color: var(--warm-text); }
.row-time { font-size: 13px; color: var(--warm-text-muted); }
.sub-note { font-size: 13px; color: var(--warm-text-muted); margin-top: 6px; line-height: 1.7; }
.metric-label { font-size: 14px; color: var(--warm-text-muted); margin-right: 6px; }

/* 方向分布 */
.dir-row { display: flex; align-items: center; gap: 10px; padding: 6px 0; cursor: pointer; }
.dir-name { width: 140px; flex-shrink: 0; color: var(--warm-text); font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dir-bar { flex: 1; }
.dir-score { width: 40px; text-align: right; font-weight: 700; color: var(--warm-text); }

.plan-item { cursor: default; }
.plan-bar { flex: 1; max-width: 130px; }
.plan-text { font-size: 13px; color: var(--warm-text-muted); flex-shrink: 0; }
.tip { margin-top: 10px; font-size: 14px; color: var(--warm-text-muted); }

/* 窄屏：面板默认宽度由拖拽记忆控制 */
@media (max-width: 992px) {
  .wb-head-left { gap: 6px; }
  .student-pick { width: 180px; }
  .wb-session { max-width: 52vw; }
}
</style>
