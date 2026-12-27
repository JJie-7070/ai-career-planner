<template>
  <div class="page-sheet">
    <!-- 匹配条件（统一生涯报告：第一步选岗与匹配） -->
    <el-card class="page-card" shadow="never">
      <template #header><span class="card-title">生涯报告</span></template>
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
            v-model="jobCodes"
            class="job-select"
            multiple
            :multiple-limit="5"
            collapse-tags
            filterable
            remote
            clearable
            :remote-method="searchJobs"
            :loading="jobSearching"
            placeholder="输入关键词搜索岗位（最多 5 个）"
          >
            <el-option
              v-for="it in jobOptions"
              :key="it.job_code"
              :value="it.job_code"
              :label="`${it.职位名称}｜${it.公司全称 || ''}`"
            >
              <div class="opt">
                <span>{{ it.职位名称 }}</span>
                <span class="opt-sub">{{ it.公司全称 }} · {{ it.薪资范围 }}</span>
              </div>
            </el-option>
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="matching" @click="match">
            {{ jobCodes.length > 1 ? '多岗位对比' : '开始匹配' }}
          </el-button>
        </el-form-item>
        <el-form-item>
          <el-button plain :loading="exportingHistory" @click="exportHistory">导出匹配历史</el-button>
        </el-form-item>
      </el-form>
      <div class="compare-tip" v-if="jobCodes.length > 1">
        已选 {{ jobCodes.length }} 个岗位，将用同一套看重程度对比
      </div>

      <!-- 看重程度高级设置 -->
      <el-collapse v-model="advancedOpen">
        <el-collapse-item title="高级设置：四方面看重程度（调整后自动重新匹配）" name="w">
          <div class="preset-row" v-if="Object.keys(presets).length">
            <span class="slider-label">快捷预设</span>
            <el-button
              v-for="(_, name) in presets"
              :key="name"
              size="small"
              plain
              type="primary"
              @click="applyPreset(name)"
            >{{ name }}</el-button>
          </div>
          <div v-for="dim in weightDims" :key="dim" class="slider-row">
            <span class="slider-label">{{ dim }}</span>
            <el-slider v-model="weightsPct[dim]" style="flex: 1" show-input :min="0" :max="100" @change="onWeightChange" />
          </div>
          <div class="weight-tip">合计 {{ sumPct }}%，提交时按比例折算</div>
        </el-collapse-item>
      </el-collapse>
    </el-card>

    <!-- 多岗位对比结果（一期B） -->
    <el-card v-if="compareItems.length > 1 || comparing" class="page-card" shadow="never">
      <template #header>
        <span class="card-title">多岗位横向对比</span>
        <el-progress
          v-if="comparing"
          :percentage="compareProgress"
          :stroke-width="10"
          style="margin-left: 16px; flex: 1"
        />
        <span v-if="comparing" class="header-note">{{ compareStage }}</span>
      </template>
      <template v-if="compareItems.length > 1">
        <el-table :data="compareRows" size="small">
          <el-table-column label="岗位" min-width="170" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="result-job">{{ row.职位名称 }}</span>
            </template>
          </el-table-column>
          <el-table-column label="总分" width="90" align="center" sortable :sort-by="'总分'">
            <template #default="{ row }">
              <span class="compare-total" :style="{ color: progressColorFn(row.总分) }">{{ row.总分 }}</span>
            </template>
          </el-table-column>
          <el-table-column label="等级" width="110" align="center">
            <template #default="{ row }">
              <el-tag :type="levelTag(row.匹配等级)" size="small">{{ row.匹配等级 }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="四方面得分（基础/技能/素养/潜力）" min-width="220">
            <template #default="{ row }">
              <span class="dim-inline">{{ row.dimText }}</span>
            </template>
          </el-table-column>
          <el-table-column label="缺失技能" min-width="200">
            <template #default="{ row }">
              <div class="tags">
                <el-tag v-for="s in row.missing.slice(0, 4)" :key="s" type="danger" effect="light" size="small">{{ s }}</el-tag>
                <el-tag v-if="row.missing.length > 4" size="small" type="info" effect="plain">+{{ row.missing.length - 4 }}</el-tag>
                <span v-if="!row.missing.length" class="no-evidence">无</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="130" align="center">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="goReportFor(row)">生成报告</el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-row :gutter="20" class="compare-radar-row">
          <el-col :xs="24" :md="12">
            <h4 class="sec-title">四方面雷达对比</h4>
            <RadarChart :indicators="compareIndicators" :series="compareSeries" :height="300" />
          </el-col>
          <el-col :xs="24" :md="12">
            <div v-if="compareErrors.length" class="compare-note">
              <div class="compare-error">· {{ compareErrors.length }} 个岗位匹配失败：{{ compareErrors.join('；') }}</div>
            </div>
          </el-col>
        </el-row>
      </template>
    </el-card>

    <!-- 匹配结果：统一报告第一章（报告详情打开时由报告内完整章节展示，避免重复） -->
    <div v-if="result && !reportDetailOpen">
    <template v-if="result">
      <el-card class="page-card" shadow="never">
        <template #header>
          <div class="result-head">
            <div>
              <span class="result-job">{{ result.职位名称 }}</span>
              <span class="result-code">{{ result.公司全称 }}</span>
            </div>
            <div class="result-score">
              <div class="score-ring">
                <el-progress
                  type="dashboard"
                  :width="104"
                  :stroke-width="10"
                  :percentage="scorePct"
                  :color="progressColorFn"
                  :format="() => ''"
                />
                <div class="score-ring-center">
                  <div class="score-ring-num">{{ result.总分 }}</div>
                  <div class="score-ring-unit">综合得分</div>
                </div>
              </div>
              <el-tag :type="levelTag(result.匹配等级)" size="large">{{ result.匹配等级 }}</el-tag>
              <el-tag :type="result.岗位画像已校准 ? 'success' : 'info'">
                {{ result.岗位画像已校准 ? '岗位画像已人工核对' : '岗位画像为系统生成' }}
              </el-tag>
              <el-button :icon="'Edit'" @click="goResumeOptimize">
                简历优化
              </el-button>
              <el-button type="primary" :icon="'Document'" @click="goReport">
                生成生涯报告
              </el-button>
            </div>
          </div>
        </template>

        <!-- 四维雷达 + 得分明细 -->
        <el-row :gutter="20">
          <el-col :xs="24" :md="9">
            <h4 class="sec-title">四方面雷达</h4>
            <RadarChart :indicators="radarIndicators" :series="radarSeries" :height="260" />
          </el-col>
          <el-col :xs="24" :md="15">
            <h4 class="sec-title">四方面得分</h4>
            <div class="dims-grid">
              <div v-for="d in result.dimensions" :key="d.维度" class="dim-cell">
                <div class="dim-head">
                  <span>{{ d.维度 }}</span>
                  <span class="dim-weight">占比 {{ (d.权重 * 100).toFixed(0) }}%</span>
                </div>
                <el-progress
                  :percentage="Math.round(d.得分)"
                  :stroke-width="14"
                  :color="progressColorFn"
                  :show-text="false"
                />
                <div class="dim-score">得分 {{ d.得分 }}</div>
              </div>
            </div>
          </el-col>
        </el-row>

        <!-- 发展路径：晋升主线 + 横向换岗（数据来自 graph_edges 确定性查询） -->
        <h4 class="sec-title">这个岗位的发展路径</h4>
        <div v-if="pathLoading" class="path-tip">正在读取发展路径…</div>
        <template v-else-if="jobPaths.length">
          <div class="path-list">
            <div v-for="(p, i) in jobPaths" :key="i" class="path-row">
              <el-tag
                :type="p.边类型 === '晋升' ? 'success' : 'info'"
                size="small"
                effect="plain"
                class="path-type"
              >{{ p.边类型 }}</el-tag>
              <span class="path-target">{{ p.目标岗位 }}</span>
              <span class="path-note">{{ p.说明 || '暂无说明' }}</span>
            </div>
          </div>
          <div class="path-tip">晋升是主线方向，换岗是可选方向，仅供参考</div>
        </template>
        <div v-else class="path-tip">暂无该岗位的公开发展路径数据</div>

        <!-- 技能匹配 -->
        <h4 class="sec-title">技能匹配</h4>
        <div class="hit-rate">
          <span class="hit-label">技能命中率</span>
          <el-progress
            class="hit-bar"
            :percentage="hitRate"
            :stroke-width="14"
            color="#1f2329"
            :format="hitFormat"
          />
        </div>
        <div class="skill-group">
          <span class="skill-label">岗位要求</span>
          <div class="tags">
            <template v-if="skillGroups.length">
              <el-tag
                v-for="(g, gi) in skillGroups"
                :key="gi"
                :type="groupSatisfied(g) ? 'success' : 'info'"
                effect="plain"
              >{{ groupLabel(g) }}</el-tag>
            </template>
            <template v-else>
              <el-tag v-for="s in result.技能匹配.required_skills" :key="s" effect="plain">{{ s }}</el-tag>
            </template>
          </div>
        </div>
        <div class="skill-group">
          <span class="skill-label">已具备</span>
          <div class="tags">
            <el-tag v-for="s in result.技能匹配.matched_skills" :key="s" type="success">{{ s }}</el-tag>
            <el-empty
              v-if="!result.技能匹配.matched_skills.length"
              :description="requiredCount ? '无命中' : '岗位描述未识别到可评分技能'"
              :image-size="36"
            />
          </div>
        </div>
        <div class="skill-group">
          <span class="skill-label">缺失技能</span>
          <div class="tags">
            <el-tag v-for="s in result.技能匹配.missing_skills" :key="s" type="danger" effect="light">{{ s }}</el-tag>
            <el-empty
              v-if="!result.技能匹配.missing_skills.length"
              :description="requiredCount ? '无缺失' : '岗位描述未识别到可评分技能'"
              :image-size="36"
            />
          </div>
        </div>
      </el-card>

      <!-- 逐项得分依据 -->
      <el-card class="page-card" shadow="never">
        <template #header><span class="card-title">四方面得分依据</span></template>
        <el-collapse v-model="openChains">
          <el-collapse-item v-for="d in result.dimensions" :key="d.维度" :name="d.维度">
            <template #title>
              <span class="chain-title">{{ d.维度 }}（得分 {{ d.得分 }}）</span>
            </template>
            <div v-if="Array.isArray(d.证据链)">
              <div v-for="(line, i) in d.证据链" :key="i" class="evidence-line">· {{ formatChainLine(line) }}</div>
            </div>
            <div v-else>
              <div v-if="d.证据链.summary" class="evidence-summary">{{ humanizeEvidence(d.证据链.summary) }}</div>
              <div v-for="(line, i) in d.证据链.items || []" :key="i" class="evidence-line">· {{ formatChainLine(line) }}</div>
            </div>
          </el-collapse-item>
        </el-collapse>
      </el-card>

      <!-- 技能名称识别说明 -->
      <el-card v-if="result.技能匹配.长尾归一记录?.length" class="page-card" shadow="never">
        <template #header>
          <span class="card-title">技能名称识别记录</span>
        </template>
        <el-table :data="result.技能匹配.长尾归一记录">
          <el-table-column prop="term" label="技能名称" width="180" show-overflow-tooltip />
          <el-table-column label="识别结果" min-width="150" show-overflow-tooltip>
            <template #default="{ row }">{{ row.normalized || '—' }}</template>
          </el-table-column>
          <el-table-column label="识别方式" width="130" align="center">
            <template #default="{ row }">
              <el-tag :type="methodTag(row.method)" size="small">{{ methodLabel(row.method) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="依据（岗位描述原文）" min-width="320">
            <template #default="{ row }">
              <span v-if="row.method === 'unresolved'" class="no-evidence">
                暂未匹配到可靠的标准技能，未计入评分
              </span>
              <div v-else-if="formatEvidence(row.evidence).length" class="evidence-text">
                <div v-for="(line, i) in formatEvidence(row.evidence)" :key="i" class="evidence-line">
                  · {{ line }}
                </div>
                <div v-if="row.evidence?.length > 2" class="evidence-more">
                  另有 {{ row.evidence.length - 2 }} 条参考记录
                </div>
              </div>
              <span v-else class="no-evidence">—</span>
            </template>
          </el-table-column>
        </el-table>
      </el-card>
    </template>
    </div>

    <div id="report-section">
      <Reports
        ref="reportsRef"
        embedded
        :initial-student-id="studentId"
        :initial-job-code="jobCodes[0] || ''"
        :initial-job-name="currentJobName"
        :match-result-id="matchResultId"
        @detail-change="reportDetailOpen = $event"
        @context-change="onReportContext"
      />
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { exportMatchHistory, getWeights, listPortraits, listStudents, runMatch, compareMatch, pollTask, getPortrait, getStudent, getMatchHistory, getMatchHistoryById, getJobPaths } from '../api'
import RadarChart from '../components/RadarChart.vue'
import Reports from './Reports.vue'
import { flow, setFlow, clearFlow } from '../composables/useFlow'
import { currentStudentId, setCurrentStudent } from '../composables/useStudent'
import { clearGuideNotice, setGuideNotice, useGuideAssistant } from '../composables/useGuideAssistant'
import { profileLabel } from '../utils/profileLabel'

const route = useRoute()
const router = useRouter()
const reportDetailOpen = ref(false)
const reportsRef = ref(null)
const matchResultId = ref(0)
const currentJobName = computed(() => {
  if (result.value?.职位名称) return result.value.职位名称
  const found = jobOptions.value.find((it) => it.job_code === jobCodes.value[0])
  return found?.职位名称 || flow.job_name || ''
})
const students = ref([])
const studentId = ref(Number(currentStudentId.value) || null)
const jobCodes = ref([])
const jobOptions = ref([])
const jobSearching = ref(false)
const matching = ref(false)
const exportingHistory = ref(false)
const advancedOpen = ref([])
const result = ref(null)

// 匹配历史批量导出 CSV（P2-3）：页面内 blob 下载，不新开标签页
const exportHistory = async () => {
  if (exportingHistory.value) return
  exportingHistory.value = true
  try {
    const blob = await exportMatchHistory(studentId.value)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `匹配历史_学生${studentId.value}.csv`
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('已导出匹配历史')
  } catch {
    // 请求拦截器已提示错误
  } finally {
    exportingHistory.value = false
  }
}

// 多岗位对比状态（一期B）
const presets = ref({})
const comparing = ref(false)
const compareProgress = ref(0)
const compareStage = ref('')
const compareItems = ref([])
let compareSeq = 0

// 前置提醒：交给机器人助手展示（不弹窗阻断）；助手关闭时退回轻提示
const { enabled: guideEnabled } = useGuideAssistant()
const notifyPrereq = (message, target, label) => {
  if (!guideEnabled.value) {
    ElMessage.warning(message)
    return
  }
  setGuideNotice({
    title: '请先完成前置项',
    message,
    action: { label, to: target },
  })
}

const weightDims = ['基础要求', '职业技能', '职业素养', '发展潜力']
const weightsPct = reactive({ 基础要求: 20, 职业技能: 40, 职业素养: 20, 发展潜力: 20 })

const sumPct = computed(() => weightDims.reduce((s, d) => s + weightsPct[d], 0))

const openChains = ref(['职业技能'])
const levelTag = (lv) =>
  (/优秀|高|A/.test(lv) ? 'success' : /良好|中|B/.test(lv) ? 'warning' : 'info')
const methodLabel = (m) =>
  ({ rag_high: '语义近似', llm: 'AI 辅助识别', unresolved: '暂未识别', error: '识别异常' }[m] || '其他')
const methodTag = (m) =>
  ({ rag_high: 'success', llm: 'warning', unresolved: 'info', error: 'danger' }[m] || 'info')

// 四维证据链条目格式化：后端证据项为结构化 dict（基础要求=项 / 职业技能=技能+状态 /
// 素养与潜力=维度），拼为"头部（状态）｜岗位依据｜学生依据｜说明"中文行；
// 字符串条目原样返回。逐项得分由维度标题呈现，不在行内重复。
const humanizeEvidence = (text) =>
  String(text ?? '')
    .replace(/（任务《[^》]*》验收完成）/g, '（成长计划验收）')
    .replace(/简历未体现/g, '画像未体现')
    .replace(/岗位未明确该维度，按中性分计/g, '岗位描述未明确该维度，按居中水平计分')
    .replace(/JD 未识别出词表技能，技能维度按低置信分处理/g, '未识别到明确技能要求，技能维度按较低分处理')
    .replace(/词表技能/g, '标准技能')
    .replace(/词表/g, '标准技能')
const clipEvidence = (text, max = 110) =>
  text.length > max ? `${text.slice(0, max)}…` : text
const formatChainLine = (item) => {
  if (item && typeof item === 'object') {
    const head = item['项'] || item['技能'] || item['维度'] || ''
    const status = item['状态'] ? `（${humanizeEvidence(item['状态'])}）` : ''
    const parts = []
    const job = humanizeEvidence(item['岗位依据'])
      .replace(/^(岗位要求|任职要求|岗位职责)[:：]\s*/, '')
      .trim()
    const student = humanizeEvidence(item['学生依据']).trim()
    const note = humanizeEvidence(item['说明']).trim()
    if (job) parts.push(`岗位要求：${clipEvidence(job)}`)
    if (student) parts.push(`画像依据：${student}`)
    if (note) parts.push(note)
    return [head ? humanizeEvidence(head) + status : '', ...parts].filter(Boolean).join('｜')
  }
  return humanizeEvidence(item)
}
const progressColorFn = (v) =>
  v >= 80 ? '#67c23a' : v >= 60 ? '#e6a23c' : '#f56c6c'

// 岗位发展路径：随单岗结果岗位名变化重新查询；无数据时显示空态，不编造
const jobPaths = ref([])
const pathLoading = ref(false)
let pathSeq = 0
const loadPaths = async (jobName) => {
  const seq = ++pathSeq
  jobPaths.value = []
  if (!jobName) {
    pathLoading.value = false
    return
  }
  pathLoading.value = true
  try {
    const data = await getJobPaths(jobName)
    if (seq !== pathSeq) return
    jobPaths.value = data.paths || []
  } catch {
    if (seq === pathSeq) jobPaths.value = []
  } finally {
    if (seq === pathSeq) pathLoading.value = false
  }
}
watch(() => result.value?.职位名称, (name) => loadPaths(name), { immediate: true })

// ---- 结果可视化 ----
const scorePct = computed(() => Math.min(100, Math.max(0, Math.round(result.value?.总分 ?? 0))))
const radarIndicators = computed(() =>
  (result.value?.dimensions || []).map((d) => ({ name: d.维度, max: 100 }))
)
const radarSeries = computed(() => [
  { name: '学生得分', value: (result.value?.dimensions || []).map((d) => d.得分) },
])
const skillGroups = computed(() => result.value?.技能匹配?.requirement_groups || [])
const matchedSkillSet = computed(() => new Set(result.value?.技能匹配?.matched_skills || []))
const groupSatisfied = (g) => (g?.技能 || []).some((s) => matchedSkillSet.value.has(s))
const groupLabel = (g) =>
  g?.类型 === '任一' ? `任一：${(g.技能 || []).join(' / ')}` : (g?.技能?.[0] || '')
const groupStats = computed(() => {
  const groups = skillGroups.value
  return { hit: groups.filter(groupSatisfied).length, total: groups.length }
})
const matchedCount = computed(() =>
  skillGroups.value.length ? groupStats.value.hit : result.value?.技能匹配?.matched_skills?.length || 0
)
const requiredCount = computed(() =>
  skillGroups.value.length ? groupStats.value.total : result.value?.技能匹配?.required_skills?.length || 0
)
const hitRate = computed(() =>
  requiredCount.value ? Math.round((matchedCount.value / requiredCount.value) * 100) : 0
)
const hitFormat = () =>
  requiredCount.value ? `命中 ${matchedCount.value} / ${requiredCount.value} 项要求` : '岗位描述未识别到可评分技能'

// 技能名称识别原文依据：展示为"【参考岗位】片段原文（截断）"，最多 2 条避免刷屏
const formatEvidence = (evidence) => {
  if (!Array.isArray(evidence) || !evidence.length) return []
  return evidence.slice(0, 2).map((e) => {
    const text = String(e['片段原文'] || '')
    return `【${e['职位名称'] || '参考岗位'}】${text.slice(0, 60)}${text.length > 60 ? '…' : ''}`
  })
}

const searchJobs = async (query) => {
  jobSearching.value = true
  try {
    const data = await listPortraits({ keyword: query || '', page_size: 20 })
    jobOptions.value = data.items
  } finally {
    jobSearching.value = false
  }
}

// 报告深链打开后回传报告归属，保持顶部画像/目标岗位与下方报告一致
const onReportContext = (ctx) => {
  if (!ctx) return
  const sid = Number(ctx.student_id || 0)
  if (sid) {
    studentId.value = sid
    setCurrentStudent(sid)
  }
  if (ctx.job_code) {
    jobCodes.value = [ctx.job_code]
    if (!jobOptions.value.some((it) => it.job_code === ctx.job_code)) {
      jobOptions.value = [
        {
          job_code: ctx.job_code,
          职位名称: ctx.job_name || '',
          公司全称: ctx.company || '',
        },
        ...jobOptions.value,
      ]
    }
  }
  setFlow({
    student_id: sid || studentId.value,
    job_code: ctx.job_code || '',
    job_name: ctx.job_name || '',
    match_done: true,
    report_done: true,
  })
}

const doMatch = async () => {
  if (!studentId.value || !jobCodes.value.length) {
    ElMessage.warning('请先生成画像并选择目标岗位（可多选对比）')
    return
  }
  const sum = sumPct.value || 1
  const weights = Object.fromEntries(weightDims.map((d) => [d, weightsPct[d] / sum]))
  if (jobCodes.value.length === 1) {
    // 单岗位：保持 single 口径走原接口
    matching.value = true
    try {
      result.value = await runMatch({ student_id: studentId.value, job_code: jobCodes.value[0], weights })
      matchResultId.value = Number(result.value.match_result_id || 0)
      // 新匹配结果展示在顶部；下方报告切回生成入口，避免旧报告详情与最新匹配结果重复
      reportDetailOpen.value = false
      reportsRef.value?.showGenerateEntry()
      // 写入流程状态，供报告预填与前置校验
      setFlow({
        student_id: studentId.value,
        job_code: jobCodes.value[0],
        job_name: result.value.职位名称 || '',
        match_done: true,
        report_done: false,
      })
      setCurrentStudent(studentId.value)
    } finally {
      matching.value = false
    }
    return
  }
  // 多岗位：异步对比任务 + 轮询
  const seq = ++compareSeq
  comparing.value = true
  compareProgress.value = 0
  compareStage.value = '任务登记中'
  compareItems.value = []
  try {
    const { task_id } = await compareMatch({ student_id: studentId.value, job_codes: jobCodes.value, weights })
    const res = await pollTask(task_id, (task) => {
      if (seq !== compareSeq) return
      compareProgress.value = task.progress || 0
      compareStage.value = task.stage || ''
    })
    if (seq !== compareSeq) return
    compareItems.value = res.items || []
    setFlow({ student_id: studentId.value, match_done: true, report_done: false })
    setCurrentStudent(studentId.value)
  } finally {
    if (seq === compareSeq) comparing.value = false
  }
}
const match = () => doMatch()
const onWeightChange = () => {
  if (result.value) doMatch() // 已有单岗位结果时滑杆释放即实时重算
}

// ---- 对比视图派生数据 ----
const compareRows = computed(() =>
  compareItems.value
    .filter((it) => it.result)
    .map((it) => {
      const dims = it.result.dimensions || []
      return {
        job_code: it.job_code,
        职位名称: it.result.职位名称 || it.job_code,
        总分: it.result.总分,
        匹配等级: it.result.匹配等级,
        dimText: dims.map((d) => d.得分).join(' / '),
        missing: it.result.技能匹配?.missing_skills || [],
      }
    })
    .sort((a, b) => b.总分 - a.总分)
)
const compareErrors = computed(() =>
  compareItems.value.filter((it) => it.error).map((it) => `${it.job_code}：${it.error}`)
)
const compareIndicators = computed(() =>
  weightDims.map((name) => ({ name, max: 100 }))
)
const compareSeries = computed(() =>
  compareRows.value.map((row) => {
    const it = compareItems.value.find((x) => x.job_code === row.job_code)
    return {
      name: row.职位名称,
      value: weightDims.map(
        (d) => (it.result.dimensions || []).find((x) => x.维度 === d)?.得分 ?? 0
      ),
    }
  })
)

const applyPreset = (name) => {
  const preset = presets.value[name] || {}
  for (const d of weightDims) if (preset[d] != null) weightsPct[d] = Math.round(preset[d] * 100)
  onWeightChange()
}

const goReportFor = (row) => {
  const item = compareItems.value.find((x) => x.job_code === row.job_code)
  if (item?.result) {
    result.value = item.result
    matchResultId.value = Number(item.match_result_id || 0)
    jobCodes.value = [row.job_code]
  }
  reportDetailOpen.value = false
  setFlow({
    student_id: studentId.value,
    job_code: row.job_code,
    job_name: row.职位名称,
    match_done: true,
    report_done: false,
  })
  setCurrentStudent(studentId.value)
  nextTick(() => {
    document.getElementById('report-section')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  })
}

const goReport = () => {
  nextTick(() => {
    document.getElementById('report-section')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  })
}

// 简历优化升级为 Agent Skill（阶段 C）：入口跳转求职准备页并携带学生+岗位定位
const goResumeOptimize = () => {
  if (!studentId.value || !result.value?.job_code) return
  router.push({
    path: '/prep',
    query: { tab: 'resume', student_id: studentId.value, job_code: result.value.job_code },
  })
}

const onStudentChange = async () => {
  if (!studentId.value) return
  const sid = Number(studentId.value)
  compareSeq += 1
  const seq = compareSeq
  comparing.value = false
  compareItems.value = []
  result.value = null
  matchResultId.value = 0
  reportDetailOpen.value = false
  jobCodes.value = []
  setCurrentStudent(sid)
  setFlow({
    student_id: sid,
    student_name: students.value.find((s) => Number(s.student_id) === sid)?.name || '',
    job_code: '',
    job_name: '',
    match_done: false,
    report_done: false,
  })
  // 切换画像后默认恢复该学生最近一次匹配的岗位与结果
  try {
    const hist = await getMatchHistory(sid, { limit: 1 })
    const latest = hist?.items?.[0]
    if (!latest) return
    const full = await getMatchHistoryById(latest.id)
    if (!full?.result) return
    if (seq !== compareSeq) return
    result.value = full.result
    matchResultId.value = Number(full.id || 0)
    jobCodes.value = [full.job_code]
    setFlow({
      student_id: sid,
      job_code: full.job_code,
      job_name: full.result.职位名称 || latest.职位名称 || '',
      match_done: true,
      report_done: false,
    })
    if (!jobOptions.value.some((it) => it.job_code === full.job_code)) {
      try {
        const detail = await getPortrait(full.job_code)
        jobOptions.value = [
          { job_code: full.job_code, 职位名称: detail.职位名称, 公司全称: detail.公司全称, 薪资范围: detail.薪资范围 },
          ...jobOptions.value,
        ]
      } catch { /* 选项补全失败不阻断结果展示 */ }
    }
  } catch { /* 无历史或读取失败时保持空态 */ }
}

onMounted(async () => {
  const reportDeepLink = Number(route.query.report_id || 0)
  try {
    const data = await listStudents()
    students.value = data.items || []
  } catch {
    students.value = []
  }
  // Agent 证据链深链：match_id → 反查该条匹配，直接渲染落库结果（不重跑匹配）
  let matchPrefill = null
  let matchRecord = null
  if (route.query.match_id) {
    try {
      matchRecord = await getMatchHistoryById(Number(route.query.match_id))
      matchPrefill = matchRecord
    } catch { /* 无效 match_id 忽略，走默认流程 */ }
  }
  // 前置提醒（不拦截页面）：优先路由深链 → 流程状态 → 全局当前学生 → 仅有一份画像时兜底
  const onlyStudentId = students.value.length === 1 ? students.value[0]?.student_id : 0
  const savedSid = Number(flow.student_id || currentStudentId.value || onlyStudentId || 0)
  if (!savedSid && !matchPrefill) {
    if (!route.query.report_id) {
      notifyPrereq('尚未生成学生画像，请先上传简历或填写信息', '/student', '前往学生画像')
    }
  } else {
    try {
      const sidToCheck = matchPrefill ? matchPrefill.student_id : savedSid
      await getStudent(sidToCheck)
      studentId.value = matchPrefill
        ? matchPrefill.student_id
        : (Number(route.query.student_id) || savedSid)
      if (studentId.value) {
        setCurrentStudent(studentId.value)
        if (!flow.student_id) {
          setFlow({
            student_id: studentId.value,
            student_name: '',
            job_code: '',
            job_name: '',
            match_done: false,
            report_done: false,
          })
        }
      }
    } catch {
      clearFlow()
      if (!route.query.report_id) {
        notifyPrereq('原学生画像已失效，请重新生成画像后再匹配', '/student', '前往学生画像')
      }
    }
  }
  let latestJobCode = ''
  if (!matchRecord && studentId.value && !reportDeepLink) {
    // 已有匹配记录时回填流程状态，并默认恢复最近一次匹配的岗位与结果
    try {
      const hist = await getMatchHistory(studentId.value, { limit: 1 })
      const latest = hist?.items?.[0]
      if (latest) {
        latestJobCode = latest.job_code
        if (!route.query.job_code || route.query.job_code === latest.job_code) {
          try {
            const full = await getMatchHistoryById(latest.id)
            if (full?.result) matchRecord = full
          } catch { /* 仅恢复岗位选择 */ }
        }
        setFlow({
          student_id: studentId.value,
          job_code: flow.job_code || latest.job_code,
          job_name: flow.job_name || latest.职位名称 || '',
          match_done: true,
        })
      }
    } catch { /* 历史读取失败不影响本页使用 */ }
  }
  if (matchRecord?.result) {
    result.value = matchRecord.result
    matchResultId.value = Number(matchRecord.id || 0)
    setFlow({
      student_id: matchRecord.student_id,
      job_code: matchRecord.job_code,
      job_name: matchRecord.result.职位名称 || '',
      match_done: true,
      report_done: false,
    })
    setCurrentStudent(matchRecord.student_id)
  }
  const qJob = reportDeepLink
    ? ''
    : (matchPrefill ? matchPrefill.job_code : '') || route.query.job_code || latestJobCode || flow.job_code

  searchJobs('')
  if (qJob) {
    // 岗位可能在默认列表之外，单独拉取画像补选项
    try {
      const detail = await getPortrait(qJob)
      if (!jobOptions.value.some((it) => it.job_code === qJob)) {
        jobOptions.value = [
          { job_code: qJob, 职位名称: detail.职位名称, 公司全称: detail.公司全称, 薪资范围: detail.薪资范围 },
          ...jobOptions.value,
        ]
      }
      jobCodes.value = [qJob]
    } catch {
      // 无画像时保持空选择
    }
  }

  try {
    const data = await getWeights()
    const recorded = matchRecord?.weights && Object.keys(matchRecord.weights).length ? matchRecord.weights : null
    const dw = recorded || data.default_weights || {}
    for (const d of weightDims) if (dw[d] != null) weightsPct[d] = Math.round(dw[d] * 100)
    presets.value = data.presets || {}
  } catch {
    // 保持前端默认 0.2/0.4/0.2/0.2
  }
})

onBeforeUnmount(() => {
  clearGuideNotice()
})
</script>

<style scoped>
.card-title { font-weight: 600; }
.profile-static { color: var(--warm-text); font-size: 15px; }
.header-note { margin-left: 12px; font-size: 14px; color: var(--warm-text-muted); }
.job-select { width: 320px; min-width: 240px; max-width: 100%; }
@media (max-width: 768px) {
  .job-select { width: 100%; }
}
.opt { display: flex; justify-content: space-between; gap: 12px; }
.opt-sub { font-size: 14px; color: var(--warm-text-muted); }
.slider-row { display: flex; align-items: center; gap: 16px; padding: 4px 24px; }
.slider-label { width: 72px; color: var(--warm-text-secondary); }
.slider-value { width: 110px; font-size: 14px; color: var(--warm-text-muted); text-align: right; }
.weight-tip { padding: 4px 24px; font-size: 14px; color: var(--warm-text-muted); }
.compare-tip { padding: 0 24px 8px; font-size: 14px; color: var(--warm-text-muted); }
.preset-row { display: flex; align-items: center; gap: 10px; padding: 4px 24px 10px; }
.compare-total { font-size: 16px; font-weight: 700; }
.dim-inline { color: var(--warm-text-secondary); font-size: 14px; }
.compare-radar-row { margin-top: 16px; }
.compare-note { color: var(--warm-text-secondary); line-height: 1.8; font-size: 14px; }
.compare-error { color: #f56c6c; }
/* 简历优化建议抽屉 */
.stats-line { font-size: 14px; color: var(--warm-text-muted); }
.advice-error { margin-top: 20px; }
.advice-retry { margin-top: 12px; }
.advice-total { margin-left: 8px; }
.gap-list { margin-bottom: 12px; }
.gap-item { margin-bottom: 10px; line-height: 1.7; }
.gap-content { margin-left: 8px; color: var(--warm-text); }
.gap-basis { margin-left: 44px; font-size: 13px; color: var(--warm-text-muted); }
.advice-overview { color: var(--warm-text); line-height: 1.8; margin-bottom: 10px; }
.suggestion-title { font-weight: 500; }
.suggestion-body { color: var(--warm-text-secondary); line-height: 1.8; margin-bottom: 6px; }
.result-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }
.result-job { font-size: 16px; font-weight: 600; }
.result-code { margin-left: 10px; font-size: 14px; color: var(--warm-text-muted); }
.result-score { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.score-ring { position: relative; width: 104px; height: 104px; }
.score-ring-center {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
}
.score-ring-num { font-size: 24px; font-weight: 700; color: var(--warm-accent); line-height: 1.1; }
.score-ring-unit { font-size: 13px; color: var(--warm-text-muted); }
.hit-rate { display: flex; align-items: center; gap: 12px; margin-bottom: 12px; }
.hit-label { flex: 0 0 76px; color: var(--warm-text-secondary); font-size: 15px; }
.hit-bar { flex: 1; max-width: 480px; }
.dims-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 18px 32px; }
.dim-head { display: flex; justify-content: space-between; margin-bottom: 6px; color: var(--warm-text); }
.dim-weight { font-size: 14px; color: var(--warm-text-muted); }
.dim-score { margin-top: 4px; font-size: 14px; color: var(--warm-text-muted); }
.sec-title { margin: 18px 0 10px; color: var(--warm-text); font-weight: 600; }
.skill-group { display: flex; gap: 12px; margin-bottom: 10px; }
.skill-label { flex: 0 0 64px; color: var(--warm-text-secondary); font-size: 15px; line-height: 24px; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.chain-title { font-weight: 500; }
.evidence-summary { color: var(--warm-text); margin-bottom: 8px; font-weight: 500; }
.evidence-line { color: var(--warm-text-secondary); line-height: 1.9; }
.evidence-text { color: var(--warm-text-secondary); font-size: 14px; }
.evidence-text .evidence-line { margin-bottom: 4px; }
.evidence-more { color: var(--warm-text-muted); font-size: 13px; }
.no-evidence { color: var(--warm-text-muted); }
.tip { margin-top: 10px; font-size: 14px; color: var(--warm-text-muted); }
.path-list { display: flex; flex-direction: column; }
.path-row { display: flex; align-items: baseline; gap: 10px; padding: 8px 0; border-bottom: 1px solid var(--glass-border); }
.path-row:last-child { border-bottom: none; }
.path-type { flex: 0 0 auto; }
.path-target { font-weight: 600; color: var(--warm-text); min-width: 120px; }
.path-note { flex: 1; color: var(--warm-text-secondary); font-size: 14px; line-height: 1.7; }
.path-tip { margin-top: 6px; font-size: 13px; color: var(--warm-text-muted); }
</style>
