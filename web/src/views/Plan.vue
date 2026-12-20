<template>
  <div class="page-sheet">
    <el-card class="page-card" shadow="never">
      <template #header>
        <div class="card-head">
          <span class="card-title">成长计划</span>
          <div class="head-right">
            <span class="header-note">补齐短板 → 同步画像 → 复测成长</span>
            <el-select
              v-model="studentId"
              filterable
              placeholder="选择学生"
              size="small"
              class="student-pick"
              @change="onStudentChange"
            >
              <el-option
                v-for="s in students"
                :key="s.student_id"
                :value="s.student_id"
                :label="`${s.name || '学生 ' + s.student_id}（${s.专业 || '专业未填'}）`"
              />
            </el-select>
          </div>
        </div>
      </template>

      <div v-if="!studentId" class="empty-wrap">
        <el-empty description="请先选择或生成学生画像">
          <el-button type="primary" @click="$router.push('/student')">去我的画像</el-button>
        </el-empty>
      </div>

      <div v-else v-loading="loading">
        <!-- 评估周期与指标（D6，对标命题「评估周期与指标用于动态调整」） -->
        <div class="metrics-line">
          评估周期 2 周 ｜ 指标：方向匹配分 · 技能命中数 · 画像完整度
          <template v-if="staleDays">｜ 距上次画像更新 {{ staleDays }} 天</template>
        </div>

        <!-- 被动评估提醒（不做监督打卡：人来了才看到） -->
        <el-alert v-if="staleReminder" type="warning" :closable="false" class="reminder">
          <template #title>
            距上次画像更新 {{ staleDays }} 天，建议更新简历重新匹配，查看能力变化
          </template>
          <div class="reminder-actions">
            <el-button size="small" type="primary" plain @click="triggerReupload">更新简历画像</el-button>
            <input ref="fileInput" type="file" accept=".docx,.pdf" style="display: none" @change="onReuploadFile" />
          </div>
        </el-alert>

        <!-- 生成计划：无计划时直接展示；已有计划时折叠为「新建计划」 -->
        <div class="plan-create">
          <div class="create-head">
            <el-button
              v-if="plans.length"
              link
              type="primary"
              size="small"
              @click="createFormOpen = !createFormOpen"
            >
              {{ createFormOpen ? '收起新建计划' : '＋ 新建计划' }}
            </el-button>
            <span v-if="!plans.length || createFormOpen" class="plan-create-label">
              {{ plans.length ? '新建学习计划' : '生成新的学习计划' }}
            </span>
          </div>
          <template v-if="!plans.length || createFormOpen">
            <el-form inline size="small" class="create-form">
              <el-form-item label="每周可投入">
                <el-input-number v-model="weeklyHours" :min="1" :max="40" style="width: 110px" />
                <span class="unit">小时</span>
              </el-form-item>
              <el-form-item>
                <el-button type="primary" :loading="creating" @click="createPlan">生成计划</el-button>
              </el-form-item>
            </el-form>
            <div class="plan-create-tip">
              按里程碑组织，综合报告行动计划、匹配短板与面试薄弱技能生成；生成后可随时调整。
            </div>
            <el-alert
              v-if="fromInterview"
              type="info"
              :closable="false"
              class="from-interview-tip"
              title="已带入最近一次模拟面试的薄弱技能，点击「生成计划」即可纳入任务。"
            />
          </template>
        </div>

        <!-- 计划列表 -->
        <div v-if="plans.length" class="plans-wrap">
          <section v-for="plan in plans" :key="plan.id" class="plan-block">
            <div class="plan-head">
              <div class="plan-title">{{ formatPlanTitle(plan.title) }}</div>
              <span class="plan-meta">{{ plan.weekly_hours }}h/周</span>
              <el-button size="small" type="primary" plain @click="retestPlan(plan)">去复测</el-button>
              <el-dropdown trigger="click" @command="(cmd) => onPlanCommand(cmd, plan)">
                <el-button link size="small" class="more-btn">更多 ▾</el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="ics">导出 .ics</el-dropdown-item>
                    <el-dropdown-item command="delete" divided>删除计划</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>

            <div class="plan-progress">
              <el-progress
                :percentage="plan.进度.总数 ? Math.round((plan.进度.完成 / plan.进度.总数) * 100) : 0"
                :stroke-width="8"
                :color="progressColorFn"
              />
              <span class="plan-progress-text">完成 {{ plan.进度.完成 }}/{{ plan.进度.总数 }}</span>
            </div>

            <div v-if="pendingSyncCount(plan)" class="sync-hint-row">
              <span>有 {{ pendingSyncCount(plan) }} 项已完成任务的技能尚未同步到画像</span>
              <el-button link type="primary" size="small" @click="focusPendingSync(plan)">去同步</el-button>
            </div>

            <!-- 非当前计划：单行摘要入口 -->
            <div v-if="expandedPlan !== plan.id" class="plan-collapsed-row">
              <span v-if="plan.进度.总数 > plan.进度.完成" class="plan-next-hint">
                还有 {{ plan.进度.总数 - plan.进度.完成 }} 项待完成
              </span>
              <span v-else class="plan-next-hint done">全部完成，可去复测查看成长</span>
              <el-button link type="primary" size="small" @click="expandPlan(plan)">查看任务清单</el-button>
            </div>

            <div v-else class="plan-body">
              <!-- 阶段切换 -->
              <div v-if="stageTabs.length" class="stage-tabs">
                <button
                  v-for="tab in stageTabs"
                  :key="tab.key"
                  type="button"
                  class="stage-tab"
                  :class="{ active: activeStage === tab.key }"
                  @click="selectStage(tab.key)"
                >
                  {{ tab.label }}
                  <span class="tab-count">{{ tab.count }}</span>
                </button>
                <el-button link size="small" class="collapse-plan-btn" @click="collapsePlan">收起</el-button>
              </div>

              <div v-if="!activeTasks.length" class="stage-empty">
                {{ activeStage === DONE_TAB ? '还没有已完成任务' : '该阶段暂无待完成任务' }}
              </div>

              <div
                v-for="task in activeTasks"
                :id="`plan-task-${task.id}`"
                :key="task.id"
                class="task-row"
                :class="{ done: task.status === 'done' }"
              >
                <el-checkbox :model-value="task.status === 'done'" @change="(v) => toggleTask(task, v)" />
                <div class="task-main">
                  <div class="task-line" @click="toggleTaskDetail(task)">
                    <span v-if="isNextTask(task)" class="next-badge">下一步</span>
                    <span class="task-title">{{ taskTitle(task) }}</span>
                    <span v-if="taskCost(task)" class="cost-chip">{{ taskCost(task) }}</span>
                    <span
                      v-for="s in task.skill_tags || []"
                      :key="s"
                      class="skill-chip"
                      :class="{ lit: task.status === 'done' }"
                    >{{ task.status === 'done' ? '已点亮' : '点亮' }}：{{ s }}</span>
                    <span
                      v-if="!(task.skill_tags || []).length && task.技能同步提示"
                      class="mastered-flag"
                    >{{ task.技能同步提示 }}</span>
                    <span v-if="task.synced_at" class="sync-flag">已同步</span>
                    <span
                      v-else-if="task.status === 'done' && (task.skill_tags || []).length"
                      class="pending-sync-flag"
                    >待同步</span>
                  </div>

                  <div v-if="expandedTaskId === task.id" class="task-detail">
                    <p v-if="taskDetailText(task)" class="task-desc">{{ taskDetailText(task) }}</p>
                    <template v-if="acceptanceList(task).length">
                      <div class="detail-label">完成标准</div>
                      <ul class="accept-list">
                        <li v-for="(item, idx) in acceptanceList(task)" :key="idx">{{ item }}</li>
                      </ul>
                    </template>
                    <div v-if="task.资源起点" class="task-res">
                      <span class="detail-label">资源</span>{{ task.资源起点 }}
                    </div>
                    <div v-if="(task.已掌握技能 || []).length" class="task-mastered">
                      <span class="detail-label">已掌握</span>{{ task.已掌握技能.join('、') }}（已在画像中，无需重复点亮或同步）
                    </div>
                    <div v-if="taskDetailText(task)" class="task-foot-note">
                      预计投入：{{ task.预计投入 || taskCost(task) }}
                    </div>
                    <div class="task-detail-actions">
                      <el-button
                        v-if="task.status === 'done' && (task.skill_tags || []).length && !task.synced_at"
                        type="warning"
                        size="small"
                        plain
                        @click="syncProfile(task)"
                      >同步到画像</el-button>
                      <el-tag v-else-if="task.synced_at" size="small" type="success" effect="plain">画像已同步</el-tag>
                      <el-button link type="danger" size="small" @click="removeTask(task)">删除任务</el-button>
                    </div>
                  </div>
                </div>
                <button type="button" class="task-toggle" @click="toggleTaskDetail(task)">
                  {{ expandedTaskId === task.id ? '收起' : '详情 ›' }}
                </button>
              </div>

              <!-- 添加任务折叠 -->
              <div class="task-add-wrap">
                <el-button v-if="!addingTask" link type="primary" size="small" @click="addingTask = true">
                  ＋ 添加任务
                </el-button>
                <div v-else class="task-add">
                  <el-input
                    v-model="newTaskText"
                    size="small"
                    placeholder="手动添加任务事项"
                    @keyup.enter="addTask(plan)"
                  />
                  <el-button size="small" plain type="primary" @click="addTask(plan)">添加</el-button>
                  <el-button size="small" link @click="cancelAddTask">取消</el-button>
                </div>
              </div>
            </div>
          </section>
        </div>
        <el-empty
          v-else-if="!loading"
          description="还没有成长计划：完成一次匹配并生成报告，或从探方向缺失技能加入计划"
          :image-size="60"
        />

        <!-- 复测入口 -->
        <div class="retest-block">
          <div class="block-title">复测与成长对比</div>
          <div class="retest-desc">完成任务并同步画像后，重新做一次人岗匹配，即可看到同岗位分数变化。</div>
          <div class="retest-actions">
            <el-button type="primary" plain @click="goRetest()">去人岗匹配复测</el-button>
            <el-button plain @click="$router.push('/explore')">查看方向推荐</el-button>
          </div>
          <template v-if="growth.items.length">
            <div class="growth-block">
              <div class="sub-title">与上次匹配对比（同一岗位）</div>
              <div v-for="item in growthRows" :key="item.id" class="growth-row">
                <span class="growth-job">{{ item.职位名称 }}{{ item.公司全称 ? ' · ' + item.公司全称 : '' }}</span>
                <span class="growth-total" :style="{ color: progressColorFn(item.total) }">{{ item.total }}</span>
                <span class="growth-grade">{{ item.grade }}</span>
                <span class="growth-date">{{ (item.created_at || '').slice(0, 16) }}</span>
                <el-tag v-if="isAfterEvent(item)" size="small" type="warning" effect="plain">新画像后</el-tag>
              </div>
            </div>
          </template>
        </div>
      </div>
    </el-card>
  </div>
</template>

<script setup>
// 成长计划：聚焦「下一步任务 + 分阶段折叠清单」，详情展开后再呈现验收项与资源；
// 任务完成 → 确认式同步画像（D5）→ 复测入口与成长对比。
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  addPlanTask,
  createPlan as createPlanApi,
  deletePlan,
  deletePlanTask,
  getGrowth,
  getPlan,
  getStudent,
  listPlans,
  listReports,
  listStudents,
  patchPlanTask,
  pollTask,
  reuploadResume,
  syncTaskProfile,
} from '../api'
import { currentStudentId, setCurrentStudent } from '../composables/useStudent'

const route = useRoute()
const router = useRouter()
const DONE_TAB = '__done__'
const STAGE_ORDER = ['短期', '中期', '长期']

const students = ref([])
const studentId = ref(null)
const studentDetail = ref(null)
const plans = ref([])
const expandedPlan = ref(null)
const planDetail = ref(null)
const activeStage = ref('短期')
const expandedTaskId = ref(null)
const addingTask = ref(false)
const createFormOpen = ref(false)
const weeklyHours = ref(10)
const creating = ref(false)
const loading = ref(false)
const growth = reactive({ items: [], profile_events: [] })
const growthJobCode = ref('')
const newTaskText = ref('')
const fileInput = ref(null)
const profileUpdated = ref('')
const latestReportRef = ref(null)
const fromInterview = computed(() => route.query.from_interview === '1')

const progressColorFn = (v) => (v >= 80 ? '#67c23a' : v >= 60 ? '#e6a23c' : '#f56c6c')
const formatPlanTitle = (title) =>
  String(title || '')
    .replace(/（每周约[^）]*小时）/g, '')
    .replace(/（来自[^）]*）/g, '')
    .trim()
const fmtNum = (v) => (Number.isInteger(Number(v)) ? String(Number(v)) : Number(v).toFixed(1))

const taskTitle = (task) => (task.标题 || '').trim() || '未命名任务'

const taskCost = (task) => {
  const hours = Number(task.预计小时 || 0)
  const weeks = Number(task.预计周数 || 0)
  if (hours > 0) {
    return `约 ${fmtNum(hours)}h` + (weeks > 0 ? ` · ${fmtNum(weeks)} 周` : '')
  }
  const raw = String(task.预计投入 || '').trim()
  const parts = []
  const hoursMatch = raw.match(/(\d+(?:\.\d+)?)\s*(?:小时|h)/i)
  const weeksMatch = raw.match(/(\d+(?:\.\d+)?)\s*周/)
  if (hoursMatch) parts.push(`约 ${hoursMatch[1]}h`)
  if (weeksMatch) parts.push(`${weeksMatch[1]} 周`)
  return parts.join(' · ') || raw
}

const taskDetailText = (task) => {
  const raw = String(task.事项 || '').trim()
  const title = taskTitle(task)
  if (!raw || raw === title) return ''
  const bareTitle = title.replace(/…$/, '')
  if (raw.startsWith(bareTitle)) {
    return raw.slice(bareTitle.length).replace(/^[：:，,；;。\s]+/, '').trim()
  }
  return raw
}

const acceptanceList = (task) => {
  if (Array.isArray(task.验收项) && task.验收项.length) {
    return task.验收项.map((x) => String(x || '').trim()).filter(Boolean)
  }
  const raw = String(task.验收标准 || '').trim()
  if (!raw) return []
  const parts = raw.includes('□')
    ? raw.split('□')
    : raw.includes('\n')
      ? raw.split(/\n+/)
      : raw.includes('；')
        ? raw.split('；')
        : raw.split(';')
  return parts.map((p) => p.replace(/^[\s□■•·\-*]+/, '').trim().replace(/[；;。]+$/, '').trim()).filter(Boolean)
}

const stageTabs = computed(() => {
  const tasks = planDetail.value?.任务 || []
  const order = [...STAGE_ORDER]
  for (const task of tasks) {
    const stage = task.阶段 || '短期'
    if (!order.includes(stage)) order.push(stage)
  }
  const tabs = []
  for (const stage of order) {
    const list = tasks.filter((t) => (t.阶段 || '短期') === stage)
    if (!list.length) continue
    const pending = list.filter((t) => t.status !== 'done').length
    if (pending > 0) tabs.push({ key: stage, label: stage, count: pending })
  }
  const doneCount = tasks.filter((t) => t.status === 'done').length
  if (doneCount) tabs.push({ key: DONE_TAB, label: '已完成', count: doneCount })
  return tabs
})

const activeTasks = computed(() => {
  const tasks = planDetail.value?.任务 || []
  if (activeStage.value === DONE_TAB) return tasks.filter((t) => t.status === 'done')
  return tasks.filter(
    (t) => (t.阶段 || '短期') === activeStage.value && t.status !== 'done'
  )
})

const nextTaskId = computed(() => {
  const tasks = planDetail.value?.任务 || []
  return (tasks.find((t) => t.status !== 'done') || {}).id || null
})
const isNextTask = (task) => task.status !== 'done' && task.id === nextTaskId.value

const defaultStage = (tasks) => {
  const next = tasks.find((t) => t.status !== 'done')
  if (next) return next.阶段 || '短期'
  if (tasks.some((t) => t.status === 'done')) return DONE_TAB
  return '短期'
}

const syncStageAndExpansion = (preferredTask = null) => {
  const tasks = planDetail.value?.任务 || []
  const tabs = stageTabs.value
  if (!tabs.some((tab) => tab.key === activeStage.value)) {
    activeStage.value = defaultStage(tasks)
  }
  if (preferredTask && preferredTask.status !== 'done') {
    activeStage.value = preferredTask.阶段 || '短期'
    expandedTaskId.value = preferredTask.id
    return
  }
  if (!activeTasks.value.some((t) => t.id === expandedTaskId.value)) {
    const next = tasks.find((t) => t.status !== 'done')
    expandedTaskId.value = next ? next.id : null
  }
}

const growthRows = computed(() => {
  const seen = new Set()
  return [...growth.items]
    .reverse()
    .filter((item) => {
      const key = `${item.job_code}|${item.total}`
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
    .slice(0, 3)
})

const staleDays = computed(() => {
  if (!profileUpdated.value) return 0
  const diff = Date.now() - new Date(profileUpdated.value.replace(' ', 'T')).getTime()
  return Math.max(0, Math.floor(diff / 86400000))
})
const staleReminder = computed(() => staleDays.value >= 14)

const jobCode = computed(() => {
  const latestReport = latestReportRef.value
  return latestReport?.job_code || plans.value?.[0]?.job_code || ''
})

const loadGrowth = async (code) => {
  if (!studentId.value) return
  growthJobCode.value = code || ''
  const growthData = await getGrowth(studentId.value, code || undefined)
  growth.items = growthData.items || []
  growth.profile_events = growthData.profile_events || []
  profileUpdated.value = growthData.profile_updated_at || ''
}

const pendingSyncCount = (plan) => {
  if (expandedPlan.value === plan.id && planDetail.value && planDetail.value.id === plan.id) {
    return (planDetail.value.任务 || []).filter(
      (t) => t.status === 'done' && (t.skill_tags || []).length && !t.synced_at
    ).length
  }
  return Number(plan.待同步技能 || 0)
}

const openPlan = async (plan, { keepGrowth = false } = {}) => {
  expandedPlan.value = plan.id
  planDetail.value = await getPlan(plan.id)
  const tasks = planDetail.value?.任务 || []
  const nextPending = tasks.find((t) => t.status !== 'done')
  const nextPendingSync = tasks.find(
    (t) => t.status === 'done' && (t.skill_tags || []).length && !t.synced_at
  )
  expandedTaskId.value = nextPending ? nextPending.id : (nextPendingSync ? nextPendingSync.id : null)
  activeStage.value = defaultStage(tasks)
  addingTask.value = false
  newTaskText.value = ''
  if (!keepGrowth && (plan.job_code || '') !== growthJobCode.value) {
    await loadGrowth(plan.job_code || '')
  }
}

const focusPendingSync = async (plan) => {
  if (expandedPlan.value !== plan.id || !planDetail.value || planDetail.value.id !== plan.id) {
    await openPlan(plan)
  }
  const tasks = planDetail.value?.任务 || []
  const target = tasks.find(
    (t) => t.status === 'done' && (t.skill_tags || []).length && !t.synced_at
  )
  if (!target) return
  activeStage.value = DONE_TAB
  expandedTaskId.value = target.id
  await nextTick()
  document.getElementById(`plan-task-${target.id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

const collapsePlan = () => {
  expandedPlan.value = null
  planDetail.value = null
  expandedTaskId.value = null
  addingTask.value = false
}

const load = async () => {
  if (!studentId.value) return
  loading.value = true
  try {
    const sid = studentId.value
    const [data, reportData, detail] = await Promise.all([
      listPlans(sid),
      listReports(sid),
      getStudent(sid).catch(() => null),
    ])
    plans.value = data.items || []
    latestReportRef.value = (reportData.items || [])[0] || null
    studentDetail.value = detail
    if (fromInterview.value) createFormOpen.value = true
    await loadGrowth(plans.value[0]?.job_code || jobCode.value)
    if (plans.value.length) {
      await openPlan(plans.value[0], { keepGrowth: true })
    } else {
      collapsePlan()
    }
  } finally {
    loading.value = false
  }
}

const expandPlan = async (plan) => {
  if (expandedPlan.value === plan.id) return
  await openPlan(plan)
}

const selectStage = (key) => {
  activeStage.value = key
  const first = activeTasks.value[0]
  expandedTaskId.value = first ? first.id : null
}

const toggleTaskDetail = (task) => {
  expandedTaskId.value = expandedTaskId.value === task.id ? null : task.id
}

const parseHours = (text) => {
  const m = String(text || '').match(/[\d.]+/)
  return m ? parseFloat(m[0]) : 0
}

const exportIcs = async (plan) => {
  const detail = expandedPlan.value === plan.id && planDetail.value ? planDetail.value : await getPlan(plan.id)
  const tasks = detail.任务 || []
  if (!tasks.length) {
    ElMessage.warning('该计划暂无任务，无可导出内容')
    return
  }
  const weekly = Math.max(1, plan.weekly_hours || 10)
  const fmtDate = (d) => d.toISOString().slice(0, 10).replace(/-/g, '')
  const start = new Date()
  const lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//CareerAgent//GrowthPlan//CN']
  let cursorWeek = 1
  for (const stage of ['短期', '中期', '长期']) {
    const list = tasks.filter((t) => (t.阶段 || '短期') === stage)
    if (!list.length) continue
    const hours = list.reduce((s, t) => s + (Number(t.预计小时) || parseHours(t.预计投入)), 0)
    const span = Math.max(1, Math.ceil(hours / weekly))
    const dtStart = new Date(start.getTime() + (cursorWeek - 1) * 7 * 86400000)
    const dtEnd = new Date(start.getTime() + cursorWeek * 7 * 86400000)
    const done = list.filter((t) => t.status === 'done').length
    lines.push(
      'BEGIN:VEVENT',
      `UID:plan-${plan.id}-${stage}@career-agent`,
      `DTSTART;VALUE=DATE:${fmtDate(dtStart)}`,
      `DTEND;VALUE=DATE:${fmtDate(dtEnd)}`,
      `SUMMARY:${formatPlanTitle(plan.title)} · ${stage}（第${cursorWeek}-${cursorWeek + span - 1}周，约${Math.round(hours)}h）`,
      `DESCRIPTION:${list.length} 项任务，已完成 ${done}。预计节奏，非承诺排课。`,
      'END:VEVENT',
    )
    cursorWeek += span
  }
  lines.push('END:VCALENDAR')
  const blob = new Blob([lines.join('\r\n')], { type: 'text/calendar;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `成长计划-${formatPlanTitle(plan.title) || plan.id}.ics`
  a.click()
  URL.revokeObjectURL(url)
  ElMessage.success('已导出 .ics（阶段预计节奏）')
}

const onPlanCommand = (command, plan) => {
  if (command === 'ics') exportIcs(plan)
  else if (command === 'delete') removePlan(plan)
}

const createPlan = async () => {
  creating.value = true
  try {
    await createPlanApi({
      student_id: studentId.value,
      job_code: jobCode.value || null,
      weekly_hours: weeklyHours.value,
    })
    ElMessage.success('学习计划已生成')
    createFormOpen.value = false
    await load()
  } finally {
    creating.value = false
  }
}

const updatePlanProgress = (detail) => {
  const idx = plans.value.findIndex((p) => p.id === detail.id)
  if (idx >= 0) plans.value[idx] = { ...plans.value[idx], 进度: detail.进度 }
}

const toggleTask = async (task, checked) => {
  planDetail.value = await patchPlanTask(planDetail.value.id, task.id, checked ? 'done' : 'pending')
  updatePlanProgress(planDetail.value)
  const updated = (planDetail.value.任务 || []).find((t) => t.id === task.id)
  syncStageAndExpansion(updated)
}

// 任务完成 → 画像同步（D5）：确认式确定性增量更新（无 LLM），旧画像存档、id 不变
const syncProfile = async (task) => {
  const tags = (task.skill_tags || []).join('、')
  ElMessageBox.confirm(
    `将把技能「${tags}」写入你的画像（记录：任务《${taskTitle(task)}》验收完成）。`,
    '同步到画像',
    { type: 'warning', confirmButtonText: '确认同步', cancelButtonText: '取消' }
  ).then(async () => {
    const res = await syncTaskProfile(planDetail.value.id, task.id)
    const lit = (res.synced_skills || []).join('、')
    ElMessage.success(lit ? `画像已更新：${lit}` : '画像中已包含该技能')
    await load()
  }).catch(() => {})
}

const addTask = async (plan) => {
  const text = newTaskText.value.trim()
  if (!text) return
  planDetail.value = await addPlanTask(plan.id, { 事项: text })
  updatePlanProgress(planDetail.value)
  newTaskText.value = ''
  addingTask.value = false
  activeStage.value = '短期'
  const added = [...(planDetail.value.任务 || [])].reverse().find((t) => t.事项 === text)
  expandedTaskId.value = added ? added.id : null
}

const cancelAddTask = () => {
  addingTask.value = false
  newTaskText.value = ''
}

const removeTask = async (task) => {
  planDetail.value = await deletePlanTask(planDetail.value.id, task.id)
  updatePlanProgress(planDetail.value)
  if (expandedTaskId.value === task.id) expandedTaskId.value = null
  syncStageAndExpansion()
}

const removePlan = (plan) => {
  ElMessageBox.confirm(`删除计划「${formatPlanTitle(plan.title)}」及其任务清单？`, '删除确认', { type: 'warning' })
    .then(async () => {
      await deletePlan(plan.id)
      ElMessage.success('已删除')
      await load()
    })
    .catch(() => {})
}

const triggerReupload = () => fileInput.value?.click()
const onReuploadFile = async (event) => {
  const file = event.target.files?.[0]
  if (!file || !studentId.value) return
  loading.value = true
  try {
    const { task_id } = await reuploadResume(studentId.value, file)
    await pollTask(task_id, () => {})
    ElMessage.success('画像已更新')
    await load()
  } finally {
    loading.value = false
    event.target.value = ''
  }
}

const isAfterEvent = (item) => {
  // profile_events 记录的是画像更新时间：只有晚于最近一次画像更新的匹配才是「新画像后」
  const latestEvent = growth.profile_events.reduce(
    (latest, e) => (e.archived_at && e.archived_at > latest ? e.archived_at : latest),
    ''
  )
  return Boolean(latestEvent && item.created_at && String(item.created_at) > String(latestEvent))
}

const retestPlan = (plan) => {
  router.push({
    path: '/match',
    query: { student_id: studentId.value, ...(plan.job_code ? { job_code: plan.job_code } : {}) },
  })
}
const goRetest = () => {
  router.push({
    path: '/match',
    query: { student_id: studentId.value, ...(jobCode.value ? { job_code: jobCode.value } : {}) },
  })
}

const onStudentChange = () => {
  setCurrentStudent(studentId.value)
  load()
}

onMounted(async () => {
  try {
    const data = await listStudents()
    students.value = data.items || []
  } catch {
    students.value = []
  }
  const qSid = Number(route.query.student_id || 0)
  if (qSid) setCurrentStudent(qSid)
  studentId.value = qSid || Number(currentStudentId.value) || students.value[0]?.student_id || null
  if (studentId.value) {
    setCurrentStudent(studentId.value)
    await load()
  }
})

watch(() => route.query.student_id, (v) => {
  const sid = Number(v || 0)
  if (sid && sid !== Number(studentId.value)) {
    studentId.value = sid
    setCurrentStudent(sid)
    load()
  }
})
</script>

<style scoped>
.card-head { display: flex; align-items: center; justify-content: space-between; }
.card-title { font-weight: 600; }
.head-right { display: flex; align-items: center; gap: 10px; }
.header-note { font-size: 13px; color: var(--warm-text-muted); }
.student-pick { width: 220px; }
.empty-wrap { padding: 16px 0; }
.metrics-line {
  font-size: 12.5px;
  color: var(--warm-text-secondary);
  padding: 2px 0 10px;
  border-bottom: 1px solid var(--glass-border);
  margin-bottom: 12px;
}
.reminder { margin-bottom: 12px; }
.reminder-actions { margin-top: 8px; }
.from-interview-tip { margin-top: 8px; }
.plan-create { padding: 0 0 12px; border-bottom: 1px solid var(--glass-border); margin-bottom: 4px; }
.create-head { display: flex; align-items: center; gap: 10px; }
.plan-create-label { color: var(--warm-text); font-weight: 600; font-size: 14px; }
.create-form { margin-top: 8px; }
.plan-create-tip { color: var(--warm-text-muted); font-size: 12px; line-height: 1.7; }
.plans-wrap { display: flex; flex-direction: column; }
.plan-block { padding: 14px 0 12px; border-bottom: 1px solid var(--glass-border); }
.plan-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.plan-title { flex: 1; color: var(--warm-text); font-weight: 600; font-size: 15px; min-width: 200px; }
.plan-meta { color: var(--warm-text-muted); font-size: 12px; }
.more-btn { color: var(--warm-text-muted); }
.plan-progress { display: flex; align-items: center; gap: 10px; margin: 8px 0 6px; }
.plan-progress-text { color: var(--warm-text-muted); font-size: 12px; flex-shrink: 0; }
.sync-hint-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 2px 0 6px;
  font-size: 12.5px;
  color: #b88230;
}
.plan-collapsed-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.plan-next-hint { color: var(--warm-text-muted); font-size: 12.5px; }
.plan-next-hint.done { color: #3f9d5c; }
.stage-tabs { display: flex; align-items: center; gap: 14px; border-bottom: 1px solid var(--glass-border); margin-top: 4px; }
.stage-tab {
  border: none;
  background: transparent;
  padding: 8px 0 7px;
  color: var(--warm-text-secondary);
  font-size: 13px;
  cursor: pointer;
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
}
.stage-tab.active { color: var(--warm-text); font-weight: 600; border-bottom-color: var(--warm-accent, #1f2329); }
.tab-count { color: var(--warm-text-muted); font-size: 12px; margin-left: 2px; }
.collapse-plan-btn { margin-left: auto; color: var(--warm-text-muted); }
.stage-empty { color: var(--warm-text-muted); font-size: 12.5px; padding: 14px 0; }
.task-row { display: flex; align-items: flex-start; gap: 8px; padding: 9px 0; border-bottom: 1px dashed #eef0f3; }
.task-row:last-of-type { border-bottom: none; }
.task-row.done .task-title { color: var(--warm-text-muted); text-decoration: line-through; }
.task-main { flex: 1; min-width: 0; }
.task-line { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; line-height: 1.6; cursor: pointer; }
.task-title { color: var(--warm-text); font-size: 14px; font-weight: 500; }
.next-badge {
  font-size: 11px;
  color: var(--warm-accent, #1f2329);
  border: 1px solid var(--glass-border, #e5e7eb);
  padding: 0 5px;
  line-height: 1.6;
  flex-shrink: 0;
}
.cost-chip { font-size: 11.5px; color: var(--warm-text-muted); }
.skill-chip {
  font-size: 11px;
  border-radius: 999px;
  padding: 1px 8px;
  background: #f2f3f5;
  color: var(--warm-text-muted);
}
.skill-chip.lit { background: #e9f4ec; color: #3f9d5c; }
.sync-flag { font-size: 11px; color: #3f9d5c; }
.pending-sync-flag { font-size: 11px; color: #b88230; }
.mastered-flag { font-size: 11px; color: var(--warm-text-muted); }
.task-toggle {
  border: none;
  background: transparent;
  color: var(--warm-text-muted);
  font-size: 12px;
  cursor: pointer;
  padding: 2px 0 2px 6px;
  flex-shrink: 0;
}
.task-detail { padding: 6px 0 2px 24px; }
.task-desc { margin: 0 0 6px; color: var(--warm-text-secondary); font-size: 12.5px; line-height: 1.75; }
.detail-label { display: inline-block; color: var(--warm-text-muted); font-size: 12px; font-weight: 600; margin-right: 6px; }
.accept-list { margin: 4px 0 6px 0; padding-left: 18px; }
.accept-list li { color: var(--warm-text-secondary); font-size: 12.5px; line-height: 1.75; margin-bottom: 2px; }
.task-res { color: var(--warm-text-secondary); font-size: 12.5px; line-height: 1.7; margin-bottom: 4px; }
.task-mastered { color: var(--warm-text-muted); font-size: 12px; line-height: 1.7; margin-bottom: 4px; }
.task-foot-note { color: var(--warm-text-muted); font-size: 12px; margin-top: 2px; }
.task-detail-actions { display: flex; align-items: center; gap: 8px; margin-top: 4px; }
.task-add-wrap { margin-top: 8px; }
.task-add { display: flex; align-items: center; gap: 8px; max-width: 420px; }
.retest-block { margin-top: 16px; border-top: 1px solid var(--glass-border); padding-top: 14px; }
.block-title { color: var(--warm-text); font-weight: 600; font-size: 14px; margin-bottom: 4px; }
.retest-desc { font-size: 12.5px; color: var(--warm-text-muted); line-height: 1.7; margin-bottom: 8px; }
.retest-actions { display: flex; gap: 8px; margin-bottom: 12px; }
.sub-title { font-size: 13px; font-weight: 600; color: var(--warm-text); margin-bottom: 6px; }
.growth-row { display: flex; align-items: center; gap: 10px; padding: 4px 0; }
.growth-job { flex: 1; color: var(--warm-text); font-size: 13px; }
.growth-total { font-weight: 700; }
.growth-grade { color: var(--warm-text-muted); font-size: 12px; }
.growth-date { color: var(--warm-text-muted); font-size: 12px; }
.unit { margin-left: 6px; color: var(--warm-text-muted); }
</style>
