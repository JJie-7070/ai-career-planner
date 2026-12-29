<template>
  <div class="page-sheet">
    <el-card class="page-card" shadow="never">
      <template #header>
        <div class="card-head">
          <span class="card-title">成长计划</span>
          <div class="head-right">
            <el-select
              v-if="students.length > 1"
              v-model="studentId"
              filterable
              placeholder="切换画像"
              size="small"
              class="student-pick"
              @change="onStudentChange"
            >
              <el-option
                v-for="s in students"
                :key="s.student_id"
                :value="s.student_id"
                :label="profileLabel(s)"
              />
            </el-select>
            <span v-else class="profile-static">{{ profileLabel(students[0]) }}</span>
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

        <!-- 画像更新后提示：不自动生成新计划，由用户决定保留或重新生成 -->
        <el-alert v-if="stalePlan" type="warning" :closable="false" class="reminder">
          <template #title>
            画像已更新，当前计划是基于旧画像生成的。你可以保留当前计划，或基于新画像重新生成。
          </template>
          <div class="reminder-actions">
            <el-button size="small" type="primary" plain @click="regenerateFromStale">基于新画像重新生成</el-button>
          </div>
        </el-alert>

        <el-alert
          v-if="interviewSessionId"
          type="info"
          :closable="false"
          class="reminder interview-banner"
        >
          <template #title>
            本场面试薄弱技能：{{ interviewContext?.weak_skills?.length ? interviewContext.weak_skills.join('、') : '未识别到标准薄弱技能' }}
          </template>
          <div v-if="interviewContext?.weak_skills_unmapped?.length" class="banner-sub">
            待归类建议：{{ interviewContext.weak_skills_unmapped.join('、') }}
          </div>
          <div class="banner-sub">
            {{ interviewBannerText }}
          </div>
          <div v-if="planDetail && planDetail.status !== 'archived' && !interviewJobMismatch" class="reminder-actions">
            <el-button
              v-if="!interviewIncluded && (interviewContext?.weak_skills || []).length"
              size="small"
              type="primary"
              plain
              :loading="updatingPlan"
              @click="appendInterviewFromPlan"
            >追加到当前计划</el-button>
            <el-button
              v-if="!interviewIncluded"
              size="small"
              plain
              :loading="updatingPlan"
              @click="regenerateCurrentPlan"
            >重新生成计划</el-button>
          </div>
        </el-alert>

        <el-alert
          v-if="sourceUpdates.newer_report || sourceUpdates.newer_interview"
          type="warning"
          :closable="false"
          class="reminder"
        >
          <template #title>有新评估，建议更新当前计划</template>
          <div class="banner-sub">
            <span v-if="sourceUpdates.newer_report">
              有新报告：{{ sourceUpdates.newer_report.title || '生涯报告' }}（{{ (sourceUpdates.newer_report.time || '').slice(0, 16) }}）
            </span>
            <span v-if="sourceUpdates.newer_interview">
              有新面试评估：{{ (sourceUpdates.newer_interview.time || '').slice(0, 16) }}，薄弱技能 {{ (sourceUpdates.newer_interview.weak_skills || []).join('、') || '未识别' }}
            </span>
          </div>
          <div v-if="planDetail && planDetail.status !== 'archived'" class="reminder-actions">
            <el-button
              v-if="sourceUpdates.newer_interview && sourceUpdates.newer_interview.id"
              size="small"
              type="primary"
              plain
              :loading="updatingPlan"
              @click="appendNewerInterview"
            >追加新面试薄弱项</el-button>
            <el-button size="small" plain :loading="updatingPlan" @click="regenerateCurrentPlan">重新生成计划</el-button>
          </div>
        </el-alert>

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
            <span v-if="showCreateForm" class="plan-create-label">
              {{ plans.length ? '新建学习计划' : '生成新的学习计划' }}
            </span>
          </div>
          <template v-if="showCreateForm">
            <el-form inline size="small" class="create-form">
              <el-form-item label="每周可投入">
                <el-input-number v-model="weeklyHours" :min="1" :max="40" style="width: 110px" />
                <span class="unit">小时</span>
              </el-form-item>
              <el-form-item>
                <el-button type="primary" :loading="creating" @click="createPlan">生成计划</el-button>
              </el-form-item>
            </el-form>
            <el-alert
              v-if="interviewSessionId && !hasTargetPlan"
              type="info"
              :closable="false"
              class="from-interview-tip"
              title="将带入本场面试薄弱技能生成该岗位计划，点击「生成计划」即可纳入任务。"
            />
          </template>
        </div>

        <!-- 计划列表 -->
        <div v-if="plans.length" class="plans-wrap">
          <section v-for="plan in plans" :key="plan.id" class="plan-block">
            <div class="plan-head">
              <div class="plan-title">
                {{ formatPlanTitle(plan.title) }}
                <el-tag v-if="plan.status === 'archived'" size="small" type="info" effect="plain">旧计划</el-tag>
                <el-tag v-else-if="plan.stale" size="small" type="warning" effect="plain">基于旧画像</el-tag>
              </div>
              <span class="plan-meta">{{ plan.weekly_hours }}h/周</span>
              <el-tag
                v-if="plan.job_code && queryJobCode"
                size="small"
                effect="plain"
                type="info"
              >{{ plan.job_code === queryJobCode ? '当前岗位' : plan.job_code }}</el-tag>
              <el-button
                v-if="plan.status === 'archived'"
                size="small"
                type="primary"
                plain
                @click="reactivateOldPlan(plan)"
              >设为当前计划</el-button>
              <el-button
                v-if="plan.status !== 'archived'"
                size="small"
                type="primary"
                plain
                @click="retestPlan(plan)"
              >去复测</el-button>
              <el-dropdown trigger="click" @command="(cmd) => onPlanCommand(cmd, plan)">
                <el-button link size="small" class="more-btn">更多 ▾</el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item v-if="plan.status !== 'archived'" command="editPlan">编辑计划</el-dropdown-item>
                    <el-dropdown-item v-if="plan.status !== 'archived'" command="regenerate">重新生成计划</el-dropdown-item>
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
            <div
              v-if="expandedPlan === plan.id && planDetail?.seed_sources?.length"
              class="plan-sources"
            >
              <span class="detail-label">生成依据</span>
              <el-tag
                v-for="src in planDetail.seed_sources"
                :key="src.type + '-' + src.id"
                size="small"
                effect="plain"
              >{{ src.label || sourceLabel(src.type) }}{{ src.time ? ' · ' + src.time.slice(0, 10) : '' }}</el-tag>
            </div>

            <div v-if="pendingSyncCount(plan)" class="sync-hint-row">
              <span>有 {{ pendingSyncCount(plan) }} 项已完成任务的技能还没记入画像</span>
              <el-button link type="primary" size="small" @click="focusPendingSync(plan)">去记入</el-button>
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
              <div v-if="planDetail?.status === 'archived'" class="archived-note">
                这是旧计划，只能查看，不能修改或再记入画像。
              </div>

              <div
                v-for="task in activeTasks"
                :id="`plan-task-${task.id}`"
                :key="task.id"
                class="task-row"
                :class="{ done: task.status === 'done' }"
              >
                <el-checkbox
                  :model-value="task.status === 'done'"
                  :disabled="planDetail?.status === 'archived'"
                  @change="(v) => toggleTask(task, v)"
                />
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
                    >{{ task.status === 'done' ? '已掌握' : '将掌握' }}：{{ s }}</span>
                    <span
                      v-if="!(task.skill_tags || []).length && task.技能同步提示"
                      class="mastered-flag"
                    >{{ plainSyncHint(task.技能同步提示) }}</span>
                    <span
                      v-if="task.source_type"
                      class="source-chip"
                    >{{ sourceLabel(task.source_type) }}</span>
                    <span v-if="task.synced_at" class="sync-flag">已记入</span>
                    <span
                      v-else-if="task.status === 'done' && (task.skill_tags || []).length"
                      class="pending-sync-flag"
                    >待记入</span>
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
                      <span class="detail-label">起点</span>{{ task.资源起点 }}
                    </div>
                    <div v-if="(task.学习资源 || []).length" class="task-resources">
                      <div class="detail-label">学习资源</div>
                      <div v-for="res in task.学习资源" :key="res.链接" class="resource-row">
                        <el-tag size="small" effect="plain">{{ res.类型 }}</el-tag>
                        <a :href="res.链接" target="_blank" rel="noopener" class="resource-link">{{ res.名称 }}</a>
                        <span class="resource-note">{{ res.说明 }}</span>
                      </div>
                    </div>
                    <div v-else class="task-res">
                      <span class="detail-label">学习资源</span>暂无匹配渠道
                    </div>
                    <div v-if="(task.已掌握技能 || []).length" class="task-mastered">
                      <span class="detail-label">已掌握</span>{{ task.已掌握技能.join('、') }}
                    </div>
                    <div v-if="taskDetailText(task)" class="task-foot-note">
                      预计投入：{{ task.预计投入 || taskCost(task) }}
                    </div>
                    <div class="task-detail-actions">
                      <template v-if="planDetail?.status !== 'archived'">
                        <el-button
                          v-if="task.status === 'done' && (task.skill_tags || []).length && !task.synced_at && !allTagsMastered(task)"
                          type="warning"
                          size="small"
                          plain
                          @click="syncProfile(task)"
                        >记入画像</el-button>
                        <el-tag v-else-if="task.synced_at" size="small" type="success" effect="plain">已记入画像</el-tag>
                        <span v-else-if="task.status === 'done' && allTagsMastered(task)" class="mastered-flag">
                          已掌握，画像已有
                        </span>
                        <el-button size="small" plain @click="openEditTask(task)">编辑任务</el-button>
                        <el-button link type="danger" size="small" @click="removeTask(task)">删除任务</el-button>
                      </template>
                      <el-tag v-else-if="task.synced_at" size="small" type="success" effect="plain">已记入画像</el-tag>
                    </div>
                  </div>
                </div>
                <button type="button" class="task-toggle" @click="toggleTaskDetail(task)">
                  {{ expandedTaskId === task.id ? '收起详情' : '查看详情' }}
                </button>
              </div>

              <!-- 添加任务折叠 -->
              <div v-if="planDetail?.status !== 'archived'" class="task-add-wrap">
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

    <el-dialog v-model="editPlanVisible" title="编辑计划" width="420px">
      <el-form label-width="100px">
        <el-form-item label="计划名称">
          <el-input v-model="planEdit.title" maxlength="60" />
        </el-form-item>
        <el-form-item label="每周可投入">
          <el-input-number v-model="planEdit.weekly_hours" :min="1" :max="40" />
          <span class="unit">小时</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editPlanVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingPlan" @click="saveEditPlan">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="editTaskVisible" title="编辑任务" width="620px">
      <el-form label-width="90px">
        <el-form-item label="标题">
          <el-input v-model="taskEdit.title" maxlength="40" />
        </el-form-item>
        <el-form-item label="阶段">
          <el-select v-model="taskEdit.阶段" style="width: 160px">
            <el-option v-for="s in STAGE_ORDER" :key="s" :label="s" :value="s" />
          </el-select>
        </el-form-item>
        <el-form-item label="事项">
          <el-input v-model="taskEdit.事项" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="预计小时">
          <el-input-number v-model="taskEdit.estimated_hours" :min="0" :precision="1" />
        </el-form-item>
        <el-form-item label="预计周数">
          <el-input-number v-model="taskEdit.estimated_weeks" :min="0" :precision="1" />
        </el-form-item>
        <el-form-item label="验收项">
          <el-input
            v-model="taskEdit.acceptance_text"
            type="textarea"
            :rows="4"
            placeholder="每行一条可勾选的验收标准"
          />
        </el-form-item>
        <el-form-item label="资源起点">
          <el-input v-model="taskEdit.资源起点" placeholder="一句话练习起点或参考路径" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editTaskVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingTask" @click="saveEditTask">保存</el-button>
      </template>
    </el-dialog>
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
  appendInterviewTasks,
  createPlan as createPlanApi,
  deletePlan,
  deletePlanTask,
  getGrowth,
  getInterviewSession,
  getPlan,
  getStudent,
  listPlans,
  listReports,
  listStudents,
  patchPlanTask,
  pollTask,
  reactivatePlan,
  regeneratePlan as regeneratePlanApi,
  reuploadResume,
  syncTaskProfile,
  updatePlan,
  updatePlanTask,
} from '../api'
import { currentStudentId, setCurrentStudent } from '../composables/useStudent'
import { profileLabel } from '../utils/profileLabel'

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
const editPlanVisible = ref(false)
const savingPlan = ref(false)
const planEdit = reactive({ id: null, title: '', weekly_hours: 10, sourceTag: '' })
const editTaskVisible = ref(false)
const savingTask = ref(false)
const taskEdit = reactive({
  id: null, title: '', 事项: '', 阶段: '短期',
  estimated_hours: 0, estimated_weeks: 0, acceptance_text: '', 资源起点: '',
})
const profileUpdated = ref('')
const latestReportRef = ref(null)
const updatingPlan = ref(false)
const interviewContext = ref(null)
const fromInterview = computed(() => route.query.from_interview === '1')

const SOURCE_LABELS = {
  report: '报告',
  match: '匹配',
  interview: '面试',
  explore: '探方向',
  manual: '手动',
  weak: '面试',
}
const sourceLabel = (type) => SOURCE_LABELS[type] || type || '其他'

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
const stalePlan = computed(() => plans.value.find((p) => p.status !== 'archived' && p.stale) || null)

const jobCode = computed(() => {
  const latestReport = latestReportRef.value
  return latestReport?.job_code || plans.value?.[0]?.job_code || ''
})

const queryJobCode = computed(() => String(route.query.job_code || '').trim())
const targetJobCode = computed(() => queryJobCode.value || jobCode.value || '')
const targetPlans = computed(() =>
  plans.value.filter((p) => String(p.job_code || '') === String(targetJobCode.value || ''))
)
const hasTargetPlan = computed(() => targetPlans.value.length > 0)
const showCreateForm = computed(() => !hasTargetPlan.value || createFormOpen.value)
const interviewSessionId = computed(() => Number(route.query.interview_session_id || 0))
const sourceUpdates = computed(() => planDetail.value?.source_updates || {})
// 横幅以当前展开的计划为基准判断岗位，避免与“新建计划默认岗位”混用
const bannerJobCode = computed(() =>
  String(planDetail.value?.job_code || queryJobCode.value || jobCode.value || '')
)
const bannerHasPlan = computed(() =>
  plans.value.some((p) => String(p.job_code || '') === bannerJobCode.value)
)
const interviewJobMismatch = computed(() => {
  const sessionJob = String(interviewContext.value?.job_code || '')
  const planJob = String(planDetail.value?.job_code || '')
  return Boolean(sessionJob && planJob && sessionJob !== planJob)
})
const _textHitsSkill = (text, skill) => {
  const raw = String(skill || '').trim().toLowerCase()
  if (!raw) return false
  const content = String(text || '').toLowerCase()
  if (/^[a-z0-9]+$/.test(raw)) {
    const escaped = raw.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    return new RegExp(`(?<![a-z0-9])${escaped}(?![a-z0-9])`).test(content)
  }
  return content.includes(raw)
}
const _taskCoversInterviewSkill = (task, skill) => {
  const text = `${task.标题 || task.title || ''} ${task.事项 || ''}`
  return Boolean(text.includes('面试') && _textHitsSkill(text, skill))
}
const interviewIncluded = computed(() => {
  const weak = interviewContext.value?.weak_skills || []
  if (!interviewSessionId.value || !planDetail.value || !weak.length) return false
  const tasks = planDetail.value.任务 || []
  return weak.every((skill) => tasks.some((t) => (
    (t.source_type === 'interview'
      && Number(t.source_ref_id || 0) === interviewSessionId.value
      && String(t.source_skill || '').toLowerCase() === String(skill || '').toLowerCase())
    || _taskCoversInterviewSkill(t, skill)
  )))
})
const interviewBannerText = computed(() => {
  if (!interviewSessionId.value) return ''
  if (interviewJobMismatch.value) return '本场面试岗位与当前计划岗位不一致，不能加入该计划。'
  if (!bannerHasPlan.value) return '当前岗位还没有成长计划，生成时会纳入本场面试薄弱技能。'
  if (interviewIncluded.value) return '当前计划已包含本场面试薄弱任务。'
  if (planDetail.value?.status === 'archived') return '当前计划为旧计划，请先设为当前计划后再追加。'
  return '当前计划尚未包含本场面试薄弱项，可追加到当前计划（保留进度）或重新生成。'
})

const loadInterviewContext = async () => {
  const sid = interviewSessionId.value
  if (!sid || !studentId.value) {
    interviewContext.value = null
    return
  }
  try {
    const data = await getInterviewSession(sid, studentId.value)
    const ev = data?.evaluation || {}
    interviewContext.value = {
      session_id: sid,
      job_code: data?.job_code || '',
      weak_skills: ev.weak_skills || [],
      weak_skills_unmapped: ev.weak_skills_unmapped || [],
    }
  } catch {
    interviewContext.value = null
  }
}

const loadGrowth = async (code) => {
  if (!studentId.value) return
  growthJobCode.value = code || ''
  const growthData = await getGrowth(studentId.value, code || undefined)
  growth.items = growthData.items || []
  growth.profile_events = growthData.profile_events || []
  profileUpdated.value = growthData.profile_updated_at || ''
}

const allTagsMastered = (task) => {
  const tags = task.skill_tags || []
  if (!tags.length) return false
  const mastered = new Set(task.已掌握技能 || [])
  return tags.every((t) => mastered.has(t))
}

const pendingSyncCount = (plan) => {
  if (plan.status === 'archived') return 0
  if (expandedPlan.value === plan.id && planDetail.value && planDetail.value.id === plan.id) {
    return (planDetail.value.任务 || []).filter(
      (t) => t.status === 'done' && (t.skill_tags || []).length && !t.synced_at && !allTagsMastered(t)
    ).length
  }
  return Number(plan.待同步技能 || 0)
}

const plainSyncHint = (text) =>
  String(text || '')
    .replace('已掌握，无需同步', '已掌握，画像已有')
    .replace('已掌握，无需重复记入', '已掌握，画像已有')
    .replace('不涉及技能点亮', '不涉及技能掌握')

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
    if (fromInterview.value && !hasTargetPlan.value) createFormOpen.value = true
    await loadGrowth(queryJobCode.value || plans.value[0]?.job_code || jobCode.value)
    const wanted = Number(route.query.plan_id || 0)
    let target = wanted && plans.value.find((p) => Number(p.id) === wanted)
    if (!target && queryJobCode.value) {
      target = plans.value.find(
        (p) => p.status === 'active' && String(p.job_code || '') === queryJobCode.value
      ) || plans.value.find((p) => String(p.job_code || '') === queryJobCode.value)
    }
    if (!target && !queryJobCode.value) target = plans.value[0]
    if (target) {
      await openPlan(target, { keepGrowth: true })
    } else {
      collapsePlan()
    }
    await loadInterviewContext()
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

const onPlanCommand = (command, plan) => {
  if (command === 'delete') removePlan(plan)
  else if (command === 'editPlan') openEditPlan(plan)
  else if (command === 'regenerate') regeneratePlan(plan)
}

// 生成时附加的来源后缀（"（来自匹配短板）"）属审计留痕：编辑时只展示净化标题，保存时原样回拼
const extractPlanSourceTag = (title) => {
  const m = String(title || '').match(/（来自[^）]*）\s*$/)
  return m ? m[0] : ''
}

const openEditPlan = (plan) => {
  planEdit.id = plan.id
  planEdit.sourceTag = extractPlanSourceTag(plan.title)
  planEdit.title = formatPlanTitle(plan.title)
  planEdit.weekly_hours = Number(plan.weekly_hours) || 10
  editPlanVisible.value = true
}

const saveEditPlan = async () => {
  if (!planEdit.id || savingPlan.value) return
  savingPlan.value = true
  try {
    const suffix = planEdit.sourceTag || ''
    const base = String(planEdit.title || '').trim().slice(0, Math.max(1, 60 - suffix.length))
    await updatePlan(planEdit.id, {
      title: base + suffix,
      weekly_hours: planEdit.weekly_hours,
    })
    editPlanVisible.value = false
    ElMessage.success('计划已更新')
    await load()
  } finally {
    savingPlan.value = false
  }
}

const openEditTask = (task) => {
  taskEdit.id = task.id
  taskEdit.title = taskTitle(task)
  taskEdit.事项 = task.事项 || ''
  taskEdit.阶段 = task.阶段 || '短期'
  taskEdit.estimated_hours = Number(task.预计小时 || 0)
  taskEdit.estimated_weeks = Number(task.预计周数 || 0)
  taskEdit.acceptance_text = acceptanceList(task).join('\n')
  taskEdit.资源起点 = task.资源起点 || ''
  editTaskVisible.value = true
}

const saveEditTask = async () => {
  if (!taskEdit.id || savingTask.value || !planDetail.value) return
  savingTask.value = true
  try {
    const items = taskEdit.acceptance_text.split('\n').map((s) => s.trim()).filter(Boolean)
    const res = await updatePlanTask(planDetail.value.id, taskEdit.id, {
      title: taskEdit.title,
      事项: taskEdit.事项,
      阶段: taskEdit.阶段,
      estimated_hours: taskEdit.estimated_hours,
      estimated_weeks: taskEdit.estimated_weeks,
      验收项: items,
      资源起点: taskEdit.资源起点,
    })
    planDetail.value = res
    updatePlanProgress(res)
    editTaskVisible.value = false
    ElMessage.success('任务已更新')
  } finally {
    savingTask.value = false
  }
}

const doCreatePlan = async (hours, targetCode = '', sessionId = 0) => {
  creating.value = true
  try {
    const created = await createPlanApi({
      student_id: studentId.value,
      job_code: targetCode || targetJobCode.value || null,
      weekly_hours: Number(hours) || weeklyHours.value,
      ...(sessionId ? { interview_session_id: Number(sessionId) } : {}),
    })
    ElMessage.success('学习计划已生成')
    createFormOpen.value = false
    await load()
    return created
  } finally {
    creating.value = false
  }
}

const createPlan = async () => {
  const targetCode = targetJobCode.value || ''
  const active = plans.value.find(
    (p) => p.status !== 'archived' && String(p.job_code || '') === String(targetCode)
  )
  if (active) {
    try {
      await ElMessageBox.confirm(
        '同一岗位只保留一份当前计划。继续生成会把现有计划转为旧计划（只读，可查看），是否继续？',
        '替换当前计划',
        { type: 'warning', confirmButtonText: '继续生成', cancelButtonText: '取消' }
      )
    } catch {
      return
    }
  }
  // 仅当新建岗位与本场面试岗位一致时才携带面试场次，避免后端岗位校验失败
  const sessionId = interviewSessionId.value
    && interviewContext.value?.job_code
    && String(interviewContext.value.job_code) === String(targetCode)
    ? interviewSessionId.value
    : 0
  await doCreatePlan(weeklyHours.value, targetCode, sessionId)
}

const appendInterviewById = async (sessionId) => {
  if (!planDetail.value || !sessionId || updatingPlan.value) return
  updatingPlan.value = true
  try {
    const res = await appendInterviewTasks(planDetail.value.id, {
      interview_session_id: Number(sessionId),
    })
    const added = res.added_skills || []
    const skipped = res.skipped_skills || []
    let msg = added.length ? `已追加面试任务：${added.join('、')}` : '本次薄弱技能已全部在计划中'
    if (skipped.length) msg += `；已跳过：${skipped.join('、')}`
    ElMessage.success(msg)
    await load()
  } catch {
    /* 错误提示由请求拦截器统一弹出 */
  } finally {
    updatingPlan.value = false
  }
}

const appendInterviewFromPlan = async () => {
  await appendInterviewById(interviewSessionId.value)
}

const appendNewerInterview = async () => {
  await appendInterviewById(sourceUpdates.value?.newer_interview?.id)
}

const doRegenerate = async (planId, hours, sessionId = 0) => {
  updatingPlan.value = true
  try {
    await regeneratePlanApi(planId, {
      weekly_hours: Number(hours) || weeklyHours.value,
      ...(sessionId ? { interview_session_id: Number(sessionId) } : {}),
    })
    ElMessage.success('成长计划已重新生成')
    await load()
  } catch {
    /* 错误提示由请求拦截器统一弹出 */
  } finally {
    updatingPlan.value = false
  }
}

const regenerateCurrentPlan = async () => {
  if (!planDetail.value || updatingPlan.value) return
  try {
    await ElMessageBox.confirm(
      '将按当前每周可投入小时数重新生成同岗位计划，现有计划会转为旧计划。是否继续？',
      '重新生成计划',
      { type: 'warning', confirmButtonText: '重新生成', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  // 只有面试场次岗位与当前计划岗位一致（或使用该计划岗位的最新面试）才携带场次
  const planJob = String(planDetail.value.job_code || '')
  let sessionId = 0
  if (
    interviewSessionId.value
    && interviewContext.value?.job_code
    && String(interviewContext.value.job_code) === planJob
  ) {
    sessionId = interviewSessionId.value
  } else if (sourceUpdates.value?.newer_interview?.id) {
    sessionId = Number(sourceUpdates.value.newer_interview.id)
  }
  await doRegenerate(
    planDetail.value.id,
    Number(planDetail.value.weekly_hours) || weeklyHours.value,
    sessionId
  )
}

const regeneratePlan = async (plan) => {
  try {
    await ElMessageBox.confirm(
      `将按每周约 ${plan.weekly_hours} 小时重新生成同岗位计划，现有计划会转为旧计划。是否继续？`,
      '重新生成计划',
      { type: 'warning', confirmButtonText: '重新生成', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  weeklyHours.value = Number(plan.weekly_hours) || weeklyHours.value
  // 卡片菜单按计划自身岗位重生成，不携带页面 URL 中的面试场次
  await doRegenerate(plan.id, plan.weekly_hours, 0)
}

const regenerateFromStale = async () => {
  if (!stalePlan.value) return
  await regeneratePlan(stalePlan.value)
}

const reactivateOldPlan = (plan) => {
  ElMessageBox.confirm(
    '将把这份旧计划设为当前计划：现在的当前计划会转为旧计划；画像不会回滚，已记入的技能继续保留；旧计划基于旧画像，部分任务可能已无需再做。',
    '设为当前计划',
    { type: 'warning', confirmButtonText: '设为当前计划', cancelButtonText: '取消' }
  ).then(async () => {
    await reactivatePlan(plan.id)
    ElMessage.success('已设为当前计划')
    await load()
  }).catch(() => {})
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
    `将把技能「${tags}」写入你的画像（记录：任务《${taskTitle(task)}》验收完成），并自动更新当前岗位匹配结果。`,
    '记入画像',
    { type: 'warning', confirmButtonText: '确认记入', cancelButtonText: '取消' }
  ).then(async () => {
    const res = await syncTaskProfile(planDetail.value.id, task.id)
    const lit = (res.synced_skills || []).join('、')
    if (res.match_updated && res.match) {
      const prev = res.match.previous_total
      const score = prev != null ? `${prev} → ${res.match['总分']}` : `${res.match['总分']}`
      ElMessage.success(`画像已更新：${lit}；当前岗位匹配已更新：${score}（${res.match['匹配等级']}）`)
    } else if (res.match_error) {
      ElMessage.warning(`画像已更新：${lit}，但当前岗位匹配更新失败，可稍后重新匹配`)
    } else {
      ElMessage.success(lit ? `画像已更新：${lit}` : (res.提示 || '画像中已包含该技能'))
    }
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

watch(() => route.query.plan_id, async (v) => {
  const pid = Number(v || 0)
  if (!pid) return
  const target = plans.value.find((p) => Number(p.id) === pid)
  if (target && expandedPlan.value !== target.id) await openPlan(target)
})

watch(() => route.query.interview_session_id, () => {
  loadInterviewContext()
})

watch(() => route.query.job_code, (v, old) => {
  if (String(v || '') !== String(old || '')) load()
})
</script>

<style scoped>
.card-head { display: flex; align-items: center; justify-content: space-between; }
.card-title { font-weight: 600; }
.head-right { display: flex; align-items: center; gap: 10px; }
.header-note { font-size: 14px; color: var(--warm-text-muted); }
.student-pick { width: 220px; }
.profile-static { color: var(--warm-text-secondary); font-size: 14px; }
.empty-wrap { padding: 16px 0; }
.metrics-line {
  font-size: 14px;
  color: var(--warm-text-secondary);
  padding: 2px 0 10px;
  border-bottom: 1px solid var(--glass-border);
  margin-bottom: 12px;
}
.reminder { margin-bottom: 12px; }
.reminder-actions { margin-top: 8px; }
.from-interview-tip { margin-top: 8px; }
.banner-sub { font-size: 13px; color: var(--warm-text-secondary); line-height: 1.7; margin-top: 2px; }
.plan-sources { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin: 4px 0 6px; }
.plan-create { padding: 0 0 10px; border-bottom: 1px solid var(--glass-border); margin-bottom: 4px; }
.create-head { display: flex; align-items: center; gap: 10px; }
.plan-create-label { color: var(--warm-text); font-weight: 600; font-size: 15px; }
.create-form { margin-top: 8px; }

.plans-wrap { display: flex; flex-direction: column; }
.plan-block { padding: 14px 0 12px; border-bottom: 1px solid var(--glass-border); }
.plan-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.plan-title { flex: 1; color: var(--warm-text); font-weight: 600; font-size: 15px; min-width: 200px; }
.plan-meta { color: var(--warm-text-muted); font-size: 13px; }
.more-btn { color: var(--warm-text-muted); }
.plan-progress { display: flex; align-items: center; gap: 10px; margin: 8px 0 6px; }
.plan-progress-text { color: var(--warm-text-muted); font-size: 13px; flex-shrink: 0; }
.sync-hint-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 2px 0 6px;
  font-size: 14px;
  color: #b88230;
}
.plan-collapsed-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.plan-next-hint { color: var(--warm-text-muted); font-size: 14px; }
.plan-next-hint.done { color: #3f9d5c; }
.stage-tabs { display: flex; align-items: center; gap: 14px; border-bottom: 1px solid var(--glass-border); margin-top: 4px; }
.stage-tab {
  border: none;
  background: transparent;
  padding: 8px 0 7px;
  color: var(--warm-text-secondary);
  font-size: 14px;
  cursor: pointer;
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
}
.stage-tab.active { color: var(--warm-text); font-weight: 600; border-bottom-color: var(--warm-accent, #1f2329); }
.tab-count { color: var(--warm-text-muted); font-size: 13px; margin-left: 2px; }
.collapse-plan-btn { margin-left: auto; color: var(--warm-text-muted); }
.stage-empty { color: var(--warm-text-muted); font-size: 14px; padding: 14px 0; }
.task-row { display: flex; align-items: flex-start; gap: 8px; padding: 9px 0; border-bottom: 1px dashed #eef0f3; }
.task-row:last-of-type { border-bottom: none; }
.task-row.done .task-title { color: var(--warm-text-muted); text-decoration: line-through; }
.task-main { flex: 1; min-width: 0; }
.task-line { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; line-height: 1.6; cursor: pointer; }
.task-title { color: var(--warm-text); font-size: 15px; font-weight: 600; }
.next-badge {
  font-size: 13px;
  color: var(--warm-accent, #1f2329);
  border: 1px solid var(--glass-border, #e5e7eb);
  padding: 0 5px;
  line-height: 1.6;
  flex-shrink: 0;
}
.cost-chip { font-size: 13px; color: var(--warm-text-muted); }
.skill-chip {
  font-size: 13px;
  border-radius: 999px;
  padding: 1px 8px;
  background: #f2f3f5;
  color: var(--warm-text-muted);
}
.skill-chip.lit { background: #e9f4ec; color: #3f9d5c; }
.sync-flag { font-size: 13px; color: #3f9d5c; }
.pending-sync-flag { font-size: 13px; color: #b88230; }
.mastered-flag { font-size: 13px; color: var(--warm-text-muted); }
.source-chip {
  font-size: 12px;
  color: #2f6fed;
  border: 1px solid #c9dcff;
  border-radius: 999px;
  padding: 0 6px;
  line-height: 1.6;
  background: #f4f8ff;
}
.task-toggle {
  border: 1px solid var(--glass-border, #e5e7eb);
  background: #fff;
  color: var(--warm-text-secondary);
  font-size: 14px;
  cursor: pointer;
  padding: 3px 8px;
  border-radius: 6px;
  flex-shrink: 0;
  white-space: nowrap;
}
.task-toggle:hover { background: #f5f6f8; color: var(--warm-text); }
.task-detail { padding: 6px 0 2px 24px; }
.task-desc { margin: 0 0 6px; color: var(--warm-text-secondary); font-size: 13.5px; line-height: 1.75; }
.detail-label { display: inline-block; color: var(--warm-text-muted); font-size: 13px; font-weight: 600; margin-right: 6px; }
.accept-list { margin: 4px 0 6px 0; padding-left: 18px; }
.accept-list li { color: var(--warm-text-secondary); font-size: 13.5px; line-height: 1.75; margin-bottom: 2px; }
.task-res { color: var(--warm-text-secondary); font-size: 13.5px; line-height: 1.7; margin-bottom: 4px; }
.task-resources { margin-bottom: 6px; }
.resource-row { display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; font-size: 14px; line-height: 1.8; margin-top: 3px; }
.resource-link { color: #2f6fed; text-decoration: none; }
.resource-link:hover { text-decoration: underline; }
.resource-note { color: var(--warm-text-muted); font-size: 13px; }
.archived-note { font-size: 14px; color: var(--warm-text-muted); padding: 6px 0 8px; }
.task-mastered { color: var(--warm-text-muted); font-size: 13px; line-height: 1.7; margin-bottom: 4px; }
.task-foot-note { color: var(--warm-text-muted); font-size: 13px; margin-top: 2px; }
.task-detail-actions { display: flex; align-items: center; gap: 8px; margin-top: 4px; }
.task-add-wrap { margin-top: 8px; }
.task-add { display: flex; align-items: center; gap: 8px; max-width: 420px; }
.retest-block { margin-top: 16px; border-top: 1px solid var(--glass-border); padding-top: 14px; }
.block-title { color: var(--warm-text); font-weight: 600; font-size: 15px; margin-bottom: 4px; }
.retest-actions { display: flex; gap: 8px; margin-bottom: 12px; }
.sub-title { font-size: 15px; font-weight: 600; color: var(--warm-text); margin-bottom: 6px; }
.growth-row { display: flex; align-items: center; gap: 10px; padding: 4px 0; }
.growth-job { flex: 1; color: var(--warm-text); font-size: 15px; }
.growth-total { font-weight: 700; }
.growth-grade { color: var(--warm-text-muted); font-size: 13px; }
.growth-date { color: var(--warm-text-muted); font-size: 13px; }
.unit { margin-left: 6px; color: var(--warm-text-muted); }
</style>
