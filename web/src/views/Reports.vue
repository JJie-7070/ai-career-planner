<template>
  <div class="page-sheet">
    <!-- ======== 列表模式 ======== -->
    <template v-if="mode === 'list'">
      <el-card class="page-card" shadow="never">
        <template #header>
          <div class="card-head">
            <span class="card-title">生成生涯报告</span>
          </div>
        </template>
        <!-- 前置提醒：非阻塞内联提示（原先为模态弹窗，会遮挡报告列表/详情操作） -->
        <el-alert
          v-if="prereqHint"
          type="warning"
          :title="prereqHint.message"
          :closable="true"
          class="prereq-hint"
        >
          <el-button size="small" plain type="primary" @click="router.push(prereqHint.path)">
            {{ prereqHint.label }}
          </el-button>
        </el-alert>
        <el-form inline>
          <el-form-item label="画像">
            <el-select
              v-if="students.length > 1"
              v-model="studentId"
              filterable
              placeholder="切换画像"
              style="width: 220px"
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
          </el-form-item>
          <el-form-item label="目标岗位">
            <el-select
              v-model="jobCode"
              filterable
              remote
              clearable
              :remote-method="searchJobs"
              :loading="jobSearching"
              placeholder="输入关键词搜索岗位"
              style="width: 300px; min-width: 220px; max-width: 100%"
            >
              <el-option
                v-for="it in jobOptions"
                :key="it.job_code"
                :value="it.job_code"
                :label="`${it.职位名称}｜${it.公司全称 || ''}`"
              />
            </el-select>
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="generating" @click="generate">
              生成报告
            </el-button>
          </el-form-item>
        </el-form>
        <ProgressSteps
          v-if="generating"
          :steps="genSteps"
          :active="genActive"
          :elapsed="genElapsed"
          :tip="genTip"
        />
      </el-card>

      <el-card class="page-card" shadow="never">
        <template #header>
          <div class="card-head">
            <span class="card-title">报告列表</span>
          </div>
        </template>
        <el-table v-loading="loadingList" :data="items" stripe>
          <el-table-column type="index" label="#" width="55" align="center" />
          <el-table-column prop="student_name" label="学生" width="100" />
          <el-table-column label="目标岗位" min-width="220" show-overflow-tooltip>
            <template #default="{ row }">
              {{ row.职位名称 }}{{ row.公司全称 ? ' · ' + row.公司全称 : '' }}
            </template>
          </el-table-column>
          <el-table-column label="完整性" width="110" align="center">
            <template #default="{ row }">
              <!-- 列表接口返回扁平 complete 布尔字段（区别于详情接口的 completeness 对象） -->
              <el-tag :type="row.complete ? 'success' : 'warning'" size="small">
                {{ row.complete ? '完整' : '有缺失' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="生成时间" width="150" align="center">
            <template #default="{ row }">{{ (row.created_at || '').slice(0, 16) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="190" align="center">
            <template #default="{ row }">
              <el-button link type="primary" @click="openDetail(row.id)">查看</el-button>
              <el-button link type="primary" @click="exportReport(row.id)">导出 Word</el-button>
              <el-button link type="danger" @click="removeReport(row.id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-card>
    </template>

    <!-- ======== 详情模式 ======== -->
    <template v-else>
      <div class="report-layout">
      <div class="report-main">
      <el-card class="page-card" shadow="never" v-loading="loadingDetail">
        <template #header>
          <div class="card-head">
            <div>
              <el-button :icon="'ArrowLeft'" link @click="backToList">返回列表</el-button>
              <el-button type="primary" plain :icon="'Download'" @click="exportReport(detail.id)">
                导出 Word
              </el-button>
              <el-button plain :icon="'Document'" @click="openVersions">历史版本</el-button>
              <el-button :icon="'Edit'" plain @click="goResumeOptimize">简历优化</el-button>
              <el-button :icon="'ChatDotRound'" @click="goInterview">开始模拟面试</el-button>
              <el-button type="danger" plain :icon="'Delete'" @click="removeReport(detail.id)">删除</el-button>
            </div>
            <div>
              <el-tag :type="detail?.completeness?.complete ? 'success' : 'warning'">
                {{ detail?.completeness?.complete ? '报告完整' : '报告有缺失' }}
              </el-tag>
            </div>
          </div>
        </template>

        <el-alert
          v-if="detail && !detail.completeness?.complete"
          type="warning"
          :closable="false"
          class="missing-alert"
        >
          <template #title>
            缺失章节：
            <el-tag v-for="m in detail?.completeness?.缺失项 || []" :key="m" size="small" class="missing-tag">
              {{ m }}
            </el-tag>
          </template>
        </el-alert>

        <h2 class="report-title">{{ report.标题 }}</h2>
        <div class="report-meta">
          目标岗位：{{ detail?.职位名称 || '—' }} ｜ 公司：{{ detail?.公司全称 || '—' }} ｜ 生成于 {{ (detail?.created_at || '—').slice(0, 16) }}
        </div>

        <!-- 学生概况 -->
        <el-card id="sec-学生概况" shadow="never" class="section-card">
          <template #header>
            <div class="sec-head">
              <span class="section-title">学生概况</span>
              <span class="sec-actions">
                <el-button size="small" :icon="'Edit'" plain @click="openEditOverview">编辑</el-button>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="polishing === '学生概况'"
                  @click="polish('学生概况')"
                >润色</el-button>
              </span>
            </div>
          </template>
          <div class="prose">{{ report.学生概况 }}</div>
        </el-card>

        <!-- 匹配分析 -->
        <el-card id="sec-匹配分析" shadow="never" class="section-card">
          <template #header>
            <div class="sec-head">
              <span class="section-title">匹配分析</span>
              <span class="sec-actions">
                <el-button size="small" :icon="'Edit'" plain @click="openEditNotes">编辑维度解读</el-button>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="polishing === '维度解读'"
                  @click="polish('维度解读')"
                >润色</el-button>
              </span>
            </div>
          </template>

          <div class="match-top">
            <div class="match-score">
              <span class="score-num">{{ matchAnalysis.总分 }}</span>
              <span class="score-unit">分</span>
            </div>
            <el-tag :type="levelTag(matchAnalysis.匹配等级)" size="large">{{ matchAnalysis.匹配等级 }}</el-tag>
            <el-tag :type="matchAnalysis.岗位画像已校准 ? 'success' : 'info'">
              {{ matchAnalysis.岗位画像已校准 ? '岗位画像已人工核对' : '岗位画像为系统生成' }}
            </el-tag>
            <span class="weight-line">
              各方面占比：
              <el-tag v-for="(w, k) in matchAnalysis.权重" :key="k" size="small" effect="plain" class="w-tag">
                {{ k }} {{ (w * 100).toFixed(0) }}%
              </el-tag>
            </span>
          </div>

          <el-row :gutter="20">
            <el-col :xs="24" :md="9">
              <RadarChart :indicators="radarIndicators" :series="radarSeries" :height="240" radius="58%" />
            </el-col>
            <el-col :xs="24" :md="15">
              <div class="dims-grid">
                <div v-for="(score, dim) in matchAnalysis.维度得分" :key="dim" class="dim-cell">
                  <div class="dim-head"><span>{{ dim }}</span><span class="dim-score">{{ score }} 分</span></div>
                  <el-progress :percentage="Math.round(score)" :color="progressColor(score)" :stroke-width="12" :show-text="false" />
                </div>
              </div>
            </el-col>
          </el-row>

          <el-row :gutter="16" class="adv-row">
            <el-col :xs="24" :md="12">
              <h4 class="sub-title">优势</h4>
              <div v-for="(a, i) in matchAnalysis.优势" :key="i" class="evidence-line">✓ {{ a }}</div>
            </el-col>
            <el-col :xs="24" :md="12">
              <h4 class="sub-title">短板</h4>
              <div v-for="(s, i) in matchAnalysis.短板" :key="i" class="evidence-line">△ {{ s }}</div>
            </el-col>
          </el-row>

          <h4 class="sub-title">维度解读</h4>
          <div v-for="note in matchAnalysis.维度解读" :key="note.维度" class="note-row">
            <el-tag type="primary" effect="dark" size="small">{{ note.维度 }}</el-tag>
            <span class="note-text">{{ note.解读 }}</span>
          </div>

          <h4 class="sub-title">技能匹配</h4>
          <div class="skill-group">
            <span class="skill-label">命中技能</span>
            <div class="tags">
              <el-tag v-for="s in matchAnalysis.技能匹配?.命中技能" :key="s" type="success" size="small">{{ s }}</el-tag>
            </div>
          </div>
          <div class="skill-group">
            <span class="skill-label">缺失技能</span>
            <div class="tags">
              <el-tag v-for="s in matchAnalysis.技能匹配?.缺失技能" :key="s" type="danger" size="small" effect="light">{{ s }}</el-tag>
            </div>
          </div>
          <div class="skill-group">
            <span class="skill-label">技能名称识别</span>
            <div class="notes">
              <div v-for="(s, i) in matchAnalysis.技能匹配?.长尾归一" :key="i" class="evidence-line">· {{ s }}</div>
            </div>
          </div>
        </el-card>

        <!-- 职业目标与路径 -->
        <el-card id="sec-职业目标与路径" shadow="never" class="section-card">
          <template #header><span class="section-title">职业目标与路径</span></template>
          <div class="goal-line">
            目标岗位：<b>{{ careerGoal.目标岗位 }}</b>
          </div>
          <el-timeline v-if="careerGoal.发展路径?.length" class="path-timeline">
            <el-timeline-item
              v-for="(step, i) in careerGoal.发展路径.filter((s) => s.边类型 === '晋升')"
              :key="'p' + i"
              type="success"
              :hollow="false"
            >
              <b>{{ step.边类型 }} → {{ step.目标岗位 }}</b>
              <div class="note-text">{{ step.说明 }}</div>
            </el-timeline-item>
            <el-timeline-item
              v-for="(step, i) in careerGoal.发展路径.filter((s) => s.边类型 !== '晋升')"
              :key="'l' + i"
              type="info"
              :hollow="true"
            >
              <b>{{ step.边类型 }} → {{ step.目标岗位 }}</b>
              <el-tag size="small" effect="plain" class="path-alt">备选方向</el-tag>
              <div class="note-text">{{ step.说明 }}</div>
            </el-timeline-item>
          </el-timeline>
          <el-empty v-else description="图谱中暂无该岗位的发展路径" :image-size="48" />
          <div class="prose">{{ careerGoal.路径说明 }}</div>
        </el-card>

        <!-- 行动计划 -->
        <el-card id="sec-行动计划" shadow="never" class="section-card">
          <template #header>
            <div class="sec-head">
              <span class="section-title">行动计划</span>
              <span class="sec-actions">
                <el-button size="small" type="primary" plain @click="goPlan">生成成长计划</el-button>
                <el-button size="small" :icon="'Edit'" plain @click="openEditPlan">编辑</el-button>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="polishing === '行动计划'"
                  @click="polish('行动计划')"
                >润色</el-button>
              </span>
            </div>
          </template>
          <div v-for="(stage, si) in plan" :key="si" class="plan-stage">
            <div class="stage-head">
              <el-tag type="warning" size="large">{{ stage.阶段 }}</el-tag>
              <span class="stage-cycle">{{ stage.周期 }}</span>
            </div>
            <div v-for="(act, i) in stage.行动项" :key="i" class="plan-item">
              <div class="plan-item-head" :class="{ open: isPlanBasisOpen(si, i) }">
                <span class="plan-action">{{ i + 1 }}. {{ act.事项 }}</span>
                <button
                  v-if="act.依据"
                  type="button"
                  class="plan-basis-toggle"
                  title="查看依据"
                  aria-label="查看依据"
                  :aria-expanded="isPlanBasisOpen(si, i)"
                  @click="togglePlanBasis(si, i)"
                >
                  <span class="basis-arrow">▾</span>
                </button>
              </div>
              <div v-if="act.依据" v-show="isPlanBasisOpen(si, i)" class="plan-basis-panel">
                依据：{{ act.依据 }}
              </div>
            </div>
          </div>
        </el-card>

        <!-- 评估与调整 -->
        <el-card id="sec-评估与调整" shadow="never" class="section-card">
          <template #header><span class="section-title">评估与调整</span></template>
          <div class="goal-line">评估周期：<b>{{ evaluation.评估周期 || '-' }}</b></div>
          <div class="tags">
            <el-tag v-for="(m, i) in evaluation.指标" :key="i" effect="plain">{{ m }}</el-tag>
          </div>
        </el-card>

      </el-card>

      <!-- 学生概况编辑 -->
      <el-dialog v-model="editOverviewVisible" title="编辑学生概况" width="640px">
        <el-input v-model="overviewDraft" type="textarea" :rows="6" />
        <template #footer>
          <el-button @click="editOverviewVisible = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="saveOverview">保存</el-button>
        </template>
      </el-dialog>

      <!-- 维度解读编辑 -->
      <el-dialog v-model="editNotesVisible" title="编辑维度解读" width="720px">
        <div v-for="(row, i) in notesDraft" :key="i" class="note-edit-row">
          <el-tag type="primary" effect="dark" size="small" class="note-dim">{{ row.维度 }}</el-tag>
          <el-input v-model="notesDraft[i].解读" type="textarea" :rows="3" />
        </div>
        <template #footer>
          <el-button @click="editNotesVisible = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="saveNotes">保存</el-button>
        </template>
      </el-dialog>

      <!-- 行动计划编辑 -->
      <el-dialog v-model="editPlanVisible" title="编辑行动计划" width="760px">        <div v-for="(stage, si) in planDraft" :key="si" class="stage-edit">
          <div class="stage-edit-head">
            <el-input v-model="stage.阶段" placeholder="阶段名" style="width: 180px" />
            <el-input v-model="stage.周期" placeholder="周期，如：1-3 个月" style="width: 220px" />
            <el-button type="danger" plain circle icon="Delete" @click="planDraft.splice(si, 1)" />
          </div>
          <div v-for="(act, ai) in stage.行动项" :key="ai" class="act-edit-row">
            <el-input v-model="act.事项" placeholder="行动事项" style="flex: 1" />
            <el-input v-model="act.依据" placeholder="依据" style="width: 220px" />
            <el-button type="danger" plain circle icon="Delete" @click="stage.行动项.splice(ai, 1)" />
          </div>
          <el-button size="small" plain type="primary" @click="stage.行动项.push({ 事项: '', 依据: '' })">
            添加行动项
          </el-button>
        </div>
        <el-button plain @click="planDraft.push({ 阶段: '', 周期: '', 行动项: [{ 事项: '', 依据: '' }] })">
          添加阶段
        </el-button>
        <template #footer>
          <el-button @click="editPlanVisible = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="savePlan">保存</el-button>
        </template>
      </el-dialog>

      <!-- 历史版本与对比（P2-3） -->
      <el-dialog v-model="versionsVisible" title="历史版本" width="760px">
        <el-empty v-if="!versions.length" description="暂无历史版本（编辑或润色后自动生成）" :image-size="48" />
        <div v-for="v in versions" :key="v.id" class="ver-row">
          <div class="ver-main">
            <div class="ver-title">{{ v.source_label }} · {{ (v.created_at || '').slice(0, 16) }}</div>
            <div class="ver-sub">标题：{{ v.title || '（无标题）' }}</div>
          </div>
          <el-button
            size="small"
            plain
            type="primary"
            :loading="comparingVersion === v.id"
            @click="compareVersion(v.id)"
          >对比当前</el-button>
        </div>
        <div v-if="versionCompare" class="ver-compare">
          <div class="ver-compare-title">
            该版本（{{ (versionCompare.base_created_at || '').slice(0, 16) }}）→ 当前：变化 {{ versionCompare.changed_count }} 个章节
          </div>
          <div v-if="!versionCompare.changed_count" class="ver-sub">章节内容一致</div>
          <div v-for="c in versionCompare.changed_sections" :key="c.section" class="ver-change">
            <b>{{ c.section }}</b>：{{ c.left_chars }} 字 → {{ c.right_chars }} 字
            （{{ c.char_delta >= 0 ? '+' : '' }}{{ c.char_delta }}）
          </div>
          <div v-if="versionCompare.unchanged_sections?.length" class="ver-sub">
            未变化：{{ versionCompare.unchanged_sections.join('、') }}
          </div>
        </div>
      </el-dialog>
      </div>

      <!-- 章节锚点导航（M5）：独立侧栏，可收起，不遮挡正文与操作按钮 -->
      <aside class="report-toc" :class="{ collapsed: tocCollapsed }">
        <div class="toc-head">
          <span v-if="!tocCollapsed" class="toc-title">章节导航</span>
          <button
            type="button"
            class="toc-toggle"
            :title="tocCollapsed ? '展开章节导航' : '收起章节导航'"
            @click="tocCollapsed = !tocCollapsed"
          >{{ tocCollapsed ? '章节' : '收起' }}</button>
        </div>
        <template v-if="!tocCollapsed">
          <div
            v-for="s in tocSections"
            :key="s"
            class="toc-item"
            :class="{ active: activeSection === s }"
            @click="scrollToSection(s)"
          >
            {{ s }}
          </div>
        </template>
      </aside>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  compareReportVersion,
  createReport,
  deleteReport,
  getPortrait,
  getReport,
  getStudent,
  listPortraits,
  listReports,
  listStudents,
  listReportVersions,
  patchReport,
  polishReport,
  pollTask,
  downloadReportExport,
} from '../api'
import RadarChart from '../components/RadarChart.vue'
import ProgressSteps from '../components/ProgressSteps.vue'
import { flow, setFlow, clearFlow } from '../composables/useFlow'
import { currentStudentId, setCurrentStudent } from '../composables/useStudent'
import { profileLabel } from '../utils/profileLabel'

const route = useRoute()
const router = useRouter()
const mode = ref('list')
const students = ref([])
const studentId = ref(Number(currentStudentId.value) || null)
const jobCode = ref('')
const jobOptions = ref([])
const jobSearching = ref(false)
const generating = ref(false)
const items = ref([])
const loadingList = ref(false)
// 前置提醒（非阻塞）：无画像 / 未匹配 / 画像失效时在生成面板内联提示，不遮挡列表与详情
const prereqHint = ref(null)

// 生成阶段进度：任务真实阶段驱动（M2），elapsed 仅计时展示
const genSteps = ['分析画像与岗位差距', '整理参考依据', '生成报告内容', '检查完整性并保存']
const genActive = ref(0)
const genTip = ref('任务已提交，等待执行')
const genElapsed = ref(0)
let genTimer = null
const startGenProgress = () => {
  genActive.value = 0
  genElapsed.value = 0
  genTip.value = '任务已提交，等待执行'
  genTimer = setInterval(() => {
    genElapsed.value += 1
  }, 1000)
}
const stopGenProgress = () => {
  clearInterval(genTimer)
  genTimer = null
}
// 后端真实阶段（5 匹配/25 引用/40 生成/90 组装/95 入库）映射到前端步骤条
const onReportTaskUpdate = (task) => {
  const p = task.progress || 0
  genActive.value = p >= 90 ? 3 : p >= 40 ? 2 : p >= 25 ? 1 : 0
  if (task.stage) genTip.value = task.stage
}
onBeforeUnmount(stopGenProgress)

const detail = ref(null)
const loadingDetail = ref(false)
const polishing = ref('')
const saving = ref(false)

// 历史版本与对比（P2-3）
const versionsVisible = ref(false)
const versions = ref([])
const comparingVersion = ref(null)
const versionCompare = ref(null)

const openVersions = async () => {
  if (!detail.value?.id) return
  versionCompare.value = null
  versionsVisible.value = true
  try {
    const res = await listReportVersions(detail.value.id)
    versions.value = res.items || []
  } catch {
    versions.value = []
  }
}

const compareVersion = async (versionId) => {
  if (!detail.value?.id || comparingVersion.value) return
  comparingVersion.value = versionId
  try {
    versionCompare.value = await compareReportVersion(detail.value.id, versionId)
  } catch {
    versionCompare.value = null
  } finally {
    comparingVersion.value = null
  }
}

const editOverviewVisible = ref(false)
const overviewDraft = ref('')
const editNotesVisible = ref(false)
const notesDraft = ref([])
const editPlanVisible = ref(false)
const planDraft = ref([])

const report = computed(() => detail.value?.report || {})
const matchAnalysis = computed(() => report.value.匹配分析 || {})
const careerGoal = computed(() => report.value.职业目标与路径 || {})
const plan = computed(() => report.value.行动计划 || [])
const evaluation = computed(() => report.value.评估与调整 || {})

// ---- 章节锚点导航（M5） ----
const tocSections = computed(() => ['学生概况', '匹配分析', '职业目标与路径', '行动计划', '评估与调整'])
const activeSection = ref('')
const tocCollapsed = ref(false)
const openPlanBasis = ref({})
const planBasisKey = (si, i) => `${si}-${i}`
const isPlanBasisOpen = (si, i) => !!openPlanBasis.value[planBasisKey(si, i)]
const togglePlanBasis = (si, i) => {
  const key = planBasisKey(si, i)
  openPlanBasis.value = { ...openPlanBasis.value, [key]: !openPlanBasis.value[key] }
}
const scrollToSection = (name) => {
  activeSection.value = name
  document.getElementById(`sec-${name}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

const levelTag = (lv) =>
  (/优秀|高|A/.test(lv) ? 'success' : /良好|中|B/.test(lv) ? 'warning' : 'info')
const progressColor = (v) =>
  v >= 80 ? '#67c23a' : v >= 60 ? '#e6a23c' : '#f56c6c'
const progressColorFn = (v) =>
  v >= 80 ? '#67c23a' : v >= 60 ? '#e6a23c' : '#f56c6c'

// ---- 下一步动作（阶段 A/C/D）：报告 = 目标岗位上下文 ----
// 旧「面试准备包 + 逐题演练」已由 /interview 语音模拟面试替代；旧简历建议已升级为简历优化 Skill。
const goResumeOptimize = () => {
  if (!detail.value) return
  router.push({
    path: '/prep',
    query: { tab: 'resume', student_id: detail.value.student_id, job_code: detail.value.job_code },
  })
}
const goInterview = () => {
  if (!detail.value) return
  router.push({
    path: '/interview',
    query: { student_id: detail.value.student_id, job_code: detail.value.job_code, report_id: detail.value.id },
  })
}
const goPlan = () => {
  if (!detail.value) return
  router.push({ path: '/plan', query: { student_id: detail.value.student_id } })
}

// 匹配分析雷达（维度得分）
const dimOrder = ['基础要求', '职业技能', '职业素养', '发展潜力']
const radarIndicators = computed(() =>
  Object.keys(matchAnalysis.value.维度得分 || {}).map((name) => ({ name, max: 100 }))
)
const radarSeries = computed(() => [
  {
    name: '维度得分',
    value: dimOrder
      .filter((d) => matchAnalysis.value.维度得分?.[d] != null)
      .map((d) => matchAnalysis.value.维度得分[d]),
  },
])

const searchJobs = async (query) => {
  jobSearching.value = true
  try {
    const data = await listPortraits({ keyword: query || '', page_size: 20 })
    jobOptions.value = data.items
  } finally {
    jobSearching.value = false
  }
}

const displayStudentId = computed(
  () => Number(currentStudentId.value || flow.student_id || 0)
)
const fetchList = async () => {
  loadingList.value = true
  try {
    const sid = displayStudentId.value
    if (!sid) {
      items.value = []
      return
    }
    const data = await listReports(sid)
    items.value = data.items || []
    // 已有报告说明前置匹配与报告均已完成，回填流程状态，避免步骤条误显示“请先完成前置项”
    if (data.items.some((r) => Number(r.student_id) === sid)) {
      const latest = data.items.find((r) => Number(r.student_id) === sid)
      setFlow({
        student_id: sid,
        match_done: true,
        report_done: true,
        ...(flow.job_code ? {} : { job_code: latest.job_code, job_name: latest.职位名称 || '' }),
      })
    } else if (Number(flow.student_id) === Number(sid)) {
      setFlow({ report_done: false })
    }
  } finally {
    loadingList.value = false
  }
}

const onStudentChange = () => {
  if (!studentId.value) return
  setCurrentStudent(studentId.value)
  setFlow({
    student_id: studentId.value,
    student_name: students.value.find((s) => Number(s.student_id) === Number(studentId.value))?.name || '',
    job_code: '',
    job_name: '',
    match_done: false,
    report_done: false,
  })
  mode.value = 'list'
  detail.value = null
  fetchList()
}

const removeReport = async (id) => {
  try {
    await ElMessageBox.confirm(
      '删除后该报告及其历史版本不可恢复，确定删除？',
      '删除报告',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  try {
    await deleteReport(id)
    ElMessage.success('报告已删除')
    if (mode.value === 'detail' && detail.value?.id === id) {
      mode.value = 'list'
      detail.value = null
    }
    await fetchList()
  } catch (err) {
    ElMessage.error(err?.message || '删除失败，请稍后重试')
  }
}

const generate = async () => {
  if (!studentId.value || !jobCode.value) {
    ElMessage.warning('请先生成画像并选择目标岗位')
    return
  }
  try {
    const existingList = await listReports(studentId.value)
    const existing = (existingList.items || []).find((r) => r.job_code === jobCode.value)
    if (existing) {
      await ElMessageBox.confirm(
        `该学生已有一份「${existing.职位名称 || jobCode.value}」报告（${(existing.created_at || '').slice(0, 16)}），仍要生成新报告吗？`,
        '已有同岗位报告',
        { type: 'info', confirmButtonText: '仍要生成', cancelButtonText: '取消' }
      )
    }
  } catch {
    return
  }
  generating.value = true
  startGenProgress()
  try {
    const { task_id } = await createReport({
      student_id: studentId.value,
      job_code: jobCode.value,
    })
    const data = await pollTask(task_id, onReportTaskUpdate)
    ElMessage.success('报告已生成')
    setFlow({
      student_id: studentId.value,
      job_code: jobCode.value,
      report_done: true,
    })
    setCurrentStudent(studentId.value)
    await fetchList()
    await openDetail(data.id)
  } catch (err) {
    ElMessage.error(err?.message || '报告生成失败')
  } finally {
    stopGenProgress()
    generating.value = false
  }
}

const openDetail = async (id) => {
  mode.value = 'detail'
  loadingDetail.value = true
  openPlanBasis.value = {}
  try {
    detail.value = await getReport(id)
  } finally {
    loadingDetail.value = false
  }
}

const backToList = () => {
  mode.value = 'list'
  detail.value = null
  fetchList()
}

const applyReport = (data) => {
  detail.value = { ...detail.value, report: data.report, completeness: data.completeness }
}

const exportReport = async (id) => {
  // 页面内 blob 下载：避免 window.open 新标签页触发下载后残留空白 tab
  try {
    const blob = await downloadReportExport(id)
    const filename = `career_report_${id}.docx`
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('报告已导出')
  } catch (err) {
    ElMessage.error(err?.message || '导出失败，请稍后重试')
  }
}

// ---- 编辑：学生概况 ----
const openEditOverview = () => {
  overviewDraft.value = report.value.学生概况 || ''
  editOverviewVisible.value = true
}
const saveOverview = async () => {
  saving.value = true
  try {
    applyReport(await patchReport(detail.value.id, { 学生概况: overviewDraft.value }))
    editOverviewVisible.value = false
    ElMessage.success('已保存')
  } finally {
    saving.value = false
  }
}

// ---- 编辑：维度解读 ----
const openEditNotes = () => {
  notesDraft.value = JSON.parse(JSON.stringify(matchAnalysis.value.维度解读 || []))
  editNotesVisible.value = true
}
const saveNotes = async () => {
  saving.value = true
  try {
    const updated = { ...matchAnalysis.value, 维度解读: notesDraft.value }
    applyReport(await patchReport(detail.value.id, { 匹配分析: updated }))
    editNotesVisible.value = false
    ElMessage.success('已保存')
  } finally {
    saving.value = false
  }
}

// ---- 编辑：行动计划 ----
const openEditPlan = () => {
  planDraft.value = JSON.parse(JSON.stringify(plan.value))
  editPlanVisible.value = true
}
const savePlan = async () => {
  saving.value = true
  try {
    applyReport(await patchReport(detail.value.id, { 行动计划: planDraft.value }))
    editPlanVisible.value = false
    ElMessage.success('已保存')
  } finally {
    saving.value = false
  }
}

// ---- 润色 ----
const polish = async (section) => {
  await ElMessageBox.confirm(
    `将润色「${section}」章节并覆盖当前内容，确定继续？`,
    '润色确认',
    { type: 'warning' }
  )
  polishing.value = section
  try {
    applyReport(await polishReport(detail.value.id, section))
    ElMessage.success('润色完成')
  } finally {
    polishing.value = ''
  }
}

onMounted(async () => {
  try {
    const data = await listStudents()
    students.value = data.items || []
  } catch {
    students.value = []
  }
  // 前置提醒（非阻塞）：优先路由 query → 流程状态 → 全局当前学生 → 仅有一份画像时兜底
  const onlyStudentId = students.value.length === 1 ? students.value[0]?.student_id : 0
  const savedSid = Number(
    route.query.student_id || flow.student_id || currentStudentId.value || onlyStudentId || 0
  )
  if (!savedSid) {
    prereqHint.value = { message: '生成生涯报告需要先完成学生画像，请上传简历或填写信息', path: '/student', label: '前往学生画像' }
  } else {
    try {
      await getStudent(savedSid)
      if (!flow.student_id) {
        setFlow({
          student_id: savedSid,
          student_name: '',
          job_code: '',
          job_name: '',
          match_done: false,
          report_done: false,
        })
      }
    } catch {
      clearFlow()
      prereqHint.value = { message: '原学生画像已失效，请重新生成画像并完成匹配', path: '/student', label: '前往学生画像' }
    }
  }

  // 预填：优先路由 query，其次流程状态 / 全局当前学生
  const qStudent = Number(route.query.student_id) || savedSid
  if (qStudent) {
    studentId.value = qStudent
    setCurrentStudent(qStudent)
  }
  const qJob = route.query.job_code || flow.job_code

  searchJobs('')
  if (qJob) {
    try {
      const detail = await getPortrait(qJob)
      if (!jobOptions.value.some((it) => it.job_code === qJob)) {
        jobOptions.value = [
          { job_code: qJob, 职位名称: detail.职位名称, 公司全称: detail.公司全称 },
          ...jobOptions.value,
        ]
      }
      jobCode.value = qJob
    } catch {
      // 无画像时保持空选择
    }
  }
  fetchList()

  // 报告深链：/reports?report_id=N 直接打开指定报告
  const qReport = Number(route.query.report_id)
  if (qReport) {
    try {
      await openDetail(qReport)
      if (detail.value) {
        studentId.value = detail.value.student_id
        jobCode.value = detail.value.job_code
        setCurrentStudent(detail.value.student_id)
        setFlow({
          student_id: detail.value.student_id,
          student_name: detail.value.student_name || '',
          job_code: detail.value.job_code,
          job_name: detail.value.职位名称 || '',
          match_done: true,
          report_done: true,
        })
      }
    } catch {
      // 报告不存在等错误已由拦截器提示，回到列表模式
      mode.value = 'list'
      prereqHint.value = null
    }
  }
})
</script>

<style scoped>
.card-head { display: flex; justify-content: space-between; align-items: center; }
.profile-static { color: var(--warm-text); font-size: 14px; }
.card-head > div { display: flex; gap: 10px; align-items: center; }
.card-title { font-weight: 600; }
.header-note { font-size: 13px; color: var(--warm-text-muted); }
.missing-alert { margin-bottom: 16px; }
.prereq-hint { margin-bottom: 4px; }
.missing-tag { margin-left: 6px; }
.report-title { text-align: center; margin: 8px 0 6px; color: var(--warm-text); }
.report-meta { text-align: center; font-size: 13px; color: var(--warm-text-muted); margin-bottom: 20px; }
.section-card { margin-bottom: 20px; }
.section-card :deep(.el-card__header) {
  padding: 14px 0 12px;
  border-bottom: 1px solid #e5e7eb;
}
.section-card :deep(.el-card__body) { padding: 16px 0 6px; }
.section-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 16px;
  font-weight: 700;
  color: #1f2329;
  line-height: 1.4;
}
.section-title::before {
  content: '';
  width: 4px;
  height: 16px;
  border-radius: 2px;
  background: #1f2329;
  flex-shrink: 0;
}
.sec-head { display: flex; justify-content: space-between; align-items: center; }
.sec-actions { display: flex; gap: 8px; }
.prose { max-width: 820px; font-size: 15px; color: var(--warm-text); line-height: 1.9; white-space: pre-wrap; }
.match-top { display: flex; align-items: baseline; gap: 12px; margin-bottom: 16px; flex-wrap: wrap; }
.match-score .score-num { font-size: 32px; font-weight: 700; color: var(--warm-accent); }
.match-score .score-unit { color: var(--warm-text-muted); }
.weight-line { color: var(--warm-text-secondary); font-size: 13px; display: inline-flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.w-tag { margin-right: 2px; }
.dims-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 14px 32px; margin-bottom: 8px; }
.dim-head { display: flex; justify-content: space-between; margin-bottom: 4px; color: var(--warm-text); }
.dim-score { font-size: 13px; color: var(--warm-text-muted); }
.adv-row { margin-top: 16px; }
.sub-title { margin: 18px 0 8px; color: var(--warm-text); font-size: 15px; font-weight: 600; }
.note-row { display: flex; gap: 10px; margin-bottom: 10px; align-items: flex-start; }
.note-text { font-size: 14px; color: var(--warm-text-secondary); line-height: 1.8; }
.notes { flex: 1; }
.skill-group { display: flex; gap: 12px; margin-bottom: 10px; }
.skill-label { flex: 0 0 64px; color: var(--warm-text-secondary); font-size: 14px; line-height: 24px; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.evidence-line { font-size: 14px; color: var(--warm-text-secondary); line-height: 1.9; }
.goal-line { color: var(--warm-text); margin-bottom: 12px; }
.path-timeline { padding: 4px 4px 4px 8px; }
.path-alt { margin-left: 8px; }
.plan-stage { margin-bottom: 16px; }
.stage-head { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.stage-cycle { color: var(--warm-text-muted); font-size: 13px; }
.plan-item { margin-bottom: 10px; }
.plan-item-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.plan-action { flex: 1; color: var(--warm-text); line-height: 1.75; }
.plan-basis-toggle {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-top: 2px;
  padding: 2px 7px;
  border: none;
  border-radius: 999px;
  background: #f5f6f8;
  color: var(--warm-text-secondary);
  font-size: 13px;
  line-height: 20px;
  cursor: pointer;
}
.plan-basis-toggle:hover { background: #e9ebee; color: #1f2329; }
.basis-arrow { display: inline-block; transition: transform 0.15s ease; }
.plan-item-head.open .basis-arrow { transform: rotate(180deg); }
.plan-basis-panel {
  margin: 6px 0 0 18px;
  padding: 8px 10px;
  border-radius: 6px;
  background: #f7f8fa;
  color: var(--warm-text-secondary);
  font-size: 13px;
  line-height: 1.7;
}
.note-edit-row { display: flex; gap: 10px; margin-bottom: 12px; align-items: flex-start; }
.note-dim { margin-top: 6px; }
.stage-edit { border: 1px solid var(--glass-border); border-radius: 6px; padding: 12px; margin-bottom: 12px; }
.stage-edit-head { display: flex; gap: 10px; margin-bottom: 10px; align-items: center; }
.act-edit-row { display: flex; gap: 8px; margin-bottom: 8px; align-items: center; }

/* 成长资源包（一期A） */
.pack-title { font-weight: 500; margin-right: 8px; }
.pack-dir { margin-right: 8px; }
.pack-reason { color: var(--warm-text); line-height: 1.8; margin-bottom: 8px; }
.pack-snippet { color: var(--warm-text-secondary); line-height: 1.8; background: #f7f8fa; border-radius: 6px; padding: 8px 10px; }

/* 面试准备包 + 演练（三期 3.2） */
.prep-title { font-weight: 600; }
.prep-drill-btn { margin-left: auto; }
.prep-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
.prep-error { margin-bottom: 12px; }
.prep-error-msg { font-size: 13px; color: var(--warm-text-secondary); margin-bottom: 8px; word-break: break-all; }
.prep-menu-note { font-size: 12px; color: var(--warm-text-muted); margin-bottom: 12px; }
.prep-readiness { display: flex; align-items: center; gap: 12px; }
.prep-readiness-label { color: var(--warm-text-secondary); font-size: 14px; }
.prep-section { margin-bottom: 14px; }
.prep-label { color: var(--warm-text); font-weight: 600; margin-bottom: 6px; }
.intro-brief { margin-top: 6px; color: var(--warm-text-muted); font-size: 13px; }
.prep-cat { margin-right: 8px; }
.prep-skill { font-weight: 500; margin-right: 8px; }
.prep-qcount { color: var(--warm-text-muted); font-size: 12px; }
.prep-question { margin-bottom: 10px; }
.prep-q { color: var(--warm-text); line-height: 1.7; }
.prep-kuocha { color: var(--warm-text-muted); font-size: 12px; margin-top: 2px; }
.prep-point { color: var(--warm-text-secondary); font-size: 13px; line-height: 1.8; }
.prep-follow { color: var(--warm-text-muted); font-size: 13px; }
.prep-strategy { background: #f7f8fa; border-radius: 6px; padding: 8px 10px; font-size: 13px; color: var(--warm-text-secondary); line-height: 1.8; }
.strategy-missing { color: #e6a23c; font-weight: 600; }
.strategy-ok { color: #67c23a; font-weight: 600; }
.drill-progress { display: flex; align-items: center; gap: 12px; margin-bottom: 10px; }
.drill-count { color: var(--warm-text-muted); font-size: 13px; flex-shrink: 0; }
.drill-q { color: var(--warm-text); font-weight: 600; line-height: 1.7; margin-bottom: 6px; }
.drill-hint { color: var(--warm-text-muted); font-size: 12px; margin-bottom: 8px; }
.drill-feedback { margin-top: 10px; }
.fb-row { display: flex; gap: 8px; margin-bottom: 6px; align-items: flex-start; line-height: 1.7; color: var(--warm-text-secondary); font-size: 13px; }
.fb-row .el-tag { flex-shrink: 0; margin-top: 2px; }
.drill-points { margin-top: 10px; background: #f7f8fa; border-radius: 6px; padding: 8px 10px; }
.drill-points-title { color: var(--warm-text-muted); font-size: 12px; margin-bottom: 4px; }
.drill-point { color: var(--warm-text-secondary); font-size: 13px; line-height: 1.8; }
.drill-actions { margin-top: 12px; display: flex; gap: 10px; }
.cheatsheet-link { font-size: 13px; }

/* 章节锚点导航（M5）：独立侧栏，可收起，不遮挡正文与操作按钮 */
.report-layout { display: flex; gap: 12px; align-items: flex-start; }
.report-main { flex: 1; min-width: 0; }
.report-toc {
  position: sticky;
  top: 16px;
  flex-shrink: 0;
  background: #ffffff;
  border: 1px solid #eef0f3;
  border-radius: 8px;
  padding: 8px 6px;
  width: 124px; /* 容纳最长条目"职业目标与路径"（7字×13px + item/容器内边距） */
}
.report-toc.collapsed { width: 48px; padding: 8px 4px; }
.toc-head { display: flex; align-items: center; justify-content: space-between; gap: 4px; margin-bottom: 6px; }
.report-toc.collapsed .toc-head { justify-content: center; }
.toc-title { font-size: 12px; color: var(--warm-text-muted); padding-left: 4px; }
.toc-toggle {
  border: none;
  background: #f5f6f8;
  color: var(--warm-text-secondary);
  font-size: 12px;
  line-height: 20px;
  padding: 2px 6px;
  border-radius: 6px;
  cursor: pointer;
  white-space: nowrap;
}
.toc-toggle:hover { background: #e9ebee; color: var(--warm-text); }
.toc-item {
  padding: 5px 8px;
  font-size: 13px;
  color: var(--warm-text-secondary);
  border-radius: 5px;
  cursor: pointer;
  white-space: nowrap;
}
.toc-item:hover { background: #f5f6f8; color: #1f2329; }
.toc-item.active { background: #e9ebee; color: #1f2329; font-weight: 600; }
@media (max-width: 992px) {
  .report-layout { flex-direction: column-reverse; }
  .report-toc { position: static; width: 100%; }
  .report-toc.collapsed { width: 100%; }
}

/* 历史版本与对比（P2-3） */
.ver-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 8px 0; border-bottom: 1px dashed #eef0f2; }
.ver-main { min-width: 0; }
.ver-title { font-size: 13px; color: var(--warm-text); font-weight: 500; }
.ver-sub { font-size: 12px; color: var(--warm-text-muted); margin-top: 2px; }
.ver-compare { margin-top: 12px; background: #f7f8fa; border-radius: 8px; padding: 10px 12px; }
.ver-compare-title { font-size: 13px; color: var(--warm-text); font-weight: 600; margin-bottom: 6px; }
.ver-change { font-size: 13px; color: var(--warm-text-secondary); line-height: 1.8; }
</style>
