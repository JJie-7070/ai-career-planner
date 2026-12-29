<template>
  <div class="page-sheet">
    <el-card class="page-card" shadow="never">
      <template #header>
        <div class="card-head">
          <span class="card-title">求职准备</span>
        </div>
      </template>

      <el-tabs v-model="activeTab">
        <!-- 简历优化 Skill -->
        <el-tab-pane label="简历优化" name="resume">
          <div v-if="!studentId" class="empty-wrap">
            <el-empty description="请先选择或生成学生画像，再使用简历优化">
              <el-button type="primary" @click="$router.push('/student')">去我的画像</el-button>
            </el-empty>
          </div>
          <template v-else>
            <!-- 原始简历状态 -->
            <div class="status-box" v-loading="overviewLoading">
              <template v-if="overview?.latest_upload">
                <span class="status-label">原始简历</span>
                <span class="status-main">{{ overview.latest_upload.file_name }}</span>
                <el-button size="small" link type="primary" :loading="uploading" @click="resumeInput?.click()">
                  更换简历
                </el-button>
              </template>
              <template v-else-if="overview">
                <span class="status-label warn">缺少原始简历</span>
                <span class="status-main">还没有保存原始简历，请先上传</span>
                <el-button size="small" type="primary" plain :loading="uploading" @click="resumeInput?.click()">
                  上传原始简历
                </el-button>
              </template>
              <input ref="resumeInput" type="file" accept=".docx,.pdf" style="display: none" @change="onResumeFile" />
            </div>
            <div class="tip-line">
              仅基于原简历事实改写，不覆盖原简历；改写内容与模板版式仅供参考，请核对后使用；支持 .docx / .pdf（10MB 内）。
            </div>

            <!-- 优化表单 -->
            <el-form inline class="opt-form">
              <el-form-item label="目标岗位">
                <el-select
                  v-model="jobCode"
                  filterable
                  remote
                  clearable
                  :remote-method="searchJobs"
                  :loading="jobSearching"
                  placeholder="输入关键词搜索岗位"
                  style="width: 320px"
                >
                  <el-option
                    v-for="it in jobOptions"
                    :key="it.job_code"
                    :value="it.job_code"
                    :label="`${it.职位名称}｜${it.公司全称 || ''}`"
                  />
                </el-select>
              </el-form-item>
              <el-form-item label="简历模板">
                <el-select v-model="templateId" style="width: 210px">
                  <el-option
                    v-for="t in templates"
                    :key="t.id"
                    :value="t.id"
                    :label="t.name"
                  />
                </el-select>
              </el-form-item>
              <el-form-item>
                <el-button
                  type="primary"
                  :loading="optimizing"
                  :disabled="!jobCode || !overview?.latest_upload"
                  @click="startOptimize"
                >开始优化简历</el-button>
              </el-form-item>
            </el-form>
            <div v-if="optimizing" class="opt-progress">
              <el-progress :percentage="optProgress" :stroke-width="10" />
              <span class="opt-stage">{{ optStage || '任务已提交，等待执行' }}</span>
            </div>

            <!-- 优化结果 / 历史详情 -->
            <template v-if="detail">
              <div class="result-head">
                <div>
                  <div class="result-title">优化简历 · {{ detail.职位名称 }}</div>
                  <div class="result-meta">
                    模板：{{ templateName(detail.template_id) }} ｜ 公司：{{ detail.公司全称 || '—' }}
                  </div>
                </div>
                <div class="result-actions">
                  <el-button type="primary" plain :icon="'Download'" @click="downloadDoc(detail, 'docx')">下载 Word</el-button>
                  <el-button
                    type="primary"
                    plain
                    :loading="pdfBusyId === detail.id"
                    @click="handlePdf(detail)"
                  >{{ detail.pdf_available ? '下载 PDF' : '生成并下载 PDF' }}</el-button>
                </div>
              </div>

              <div class="stat-row">
                <el-tag type="success" effect="plain">已应用改写 {{ detail.diff?.changes?.length || 0 }} 处</el-tag>
                <el-tag v-if="detail.diff?.rejected?.length" type="danger" effect="plain">
                  因缺少原文依据未采用 {{ detail.diff.rejected.length }} 处
                </el-tag>
                <el-tag v-if="pendingSuggestions.length" type="warning" effect="plain">
                  待确认建议 {{ pendingSuggestions.length }} 条
                </el-tag>
                <el-tag v-if="detail.pdf_status === 'failed'" type="warning" effect="plain">
                  PDF 生成失败，可重试
                </el-tag>
              </div>

              <div v-if="metrics" class="metrics-box">
                <div class="metrics-title">优化前后对比</div>
                <div class="metrics-grid">
                  <div class="metric-cell">
                    <span class="metric-label">岗位关键词覆盖</span>
                    <span class="metric-value">
                      {{ pct(metrics.before.keyword_hit_rate) }} → {{ pct(metrics.after.keyword_hit_rate) }}
                    </span>
                  </div>
                  <div class="metric-cell">
                    <span class="metric-label">量化要点占比</span>
                    <span class="metric-value">
                      {{ pct(metrics.before.quantified_rate) }} → {{ pct(metrics.after.quantified_rate) }}
                    </span>
                  </div>
                  <div class="metric-cell">
                    <span class="metric-label">行动表达率</span>
                    <span class="metric-value">
                      {{ pct(metrics.before.action_verb_rate) }} → {{ pct(metrics.after.action_verb_rate) }}
                    </span>
                  </div>
                  <div class="metric-cell">
                    <span class="metric-label">关键词命中</span>
                    <span class="metric-value">
                      {{ metrics.before.keyword_hits }}/{{ metrics.before.keyword_total }} →
                      {{ metrics.after.keyword_hits }}/{{ metrics.after.keyword_total }}
                    </span>
                  </div>
                </div>
              </div>
              <el-alert
                v-if="detail.diff?.reorder?.length"
                type="info"
                :closable="false"
                class="reorder-tip"
                :title="`已按岗位相关度调整 ${detail.diff.reorder.length} 处经历/要点顺序（仅调整顺序，未改动事实）`"
              />
              <el-alert
                v-for="(w, wi) in detail.diff?.validation?.warnings || []"
                :key="'w' + wi"
                type="warning"
                :closable="false"
                class="reject-alert"
                :title="w"
              />

              <div class="sec-head-row">
                <h4 class="sec-title">改写对比</h4>
                <el-button
                  v-if="detail.diff?.changes?.length"
                  link
                  size="small"
                  @click="diffOpen = !diffOpen"
                >{{ diffOpen ? '收起改写对比' : '展开改写对比' }}</el-button>
              </div>
              <el-empty
                v-if="!detail.diff?.changes?.length"
                description="本次没有可应用的改写，已按原简历事实排版"
                :image-size="48"
              />
              <template v-if="diffOpen">
                <div v-for="(c, i) in detail.diff?.changes || []" :key="i" class="diff-card">
                  <div class="diff-card-head">
                    <span class="diff-item-id">改写 {{ i + 1 }}</span>
                    <el-tag v-if="c.user_confirmed" size="small" type="success" effect="plain">你确认补充</el-tag>
                    <el-button
                      v-if="c.reason || c.source_quotes?.length"
                      link
                      size="small"
                      @click="toggleBasis(i)"
                    >{{ basisOpen[i] ? '收起依据' : '查看改写依据' }}</el-button>
                  </div>
                  <div v-if="c.original" class="diff-original"><span class="diff-tag">原文</span>{{ c.original }}</div>
                  <div class="diff-new"><span class="diff-tag new">改写</span>{{ c.rewritten }}</div>
                  <div v-show="basisOpen[i]" class="diff-basis">
                    <div v-if="c.reason" class="diff-reason">理由：{{ c.reason }}</div>
                    <div v-if="c.source_quotes?.length" class="diff-quote">
                      原文依据：<span v-for="(q, qi) in c.source_quotes" :key="qi" class="quote-chip">「{{ q }}」</span>
                    </div>
                  </div>
                </div>
              </template>

              <template v-if="detail.diff?.rejected?.length">
                <h4 class="sec-title">因缺少原文依据未采用的改写</h4>
                <el-alert
                  v-for="(r, i) in detail.diff.rejected"
                  :key="'r' + i"
                  type="warning"
                  :closable="false"
                  class="reject-alert"
                  :title="r.reason"
                  :description="r.rewritten"
                />
              </template>

              <template v-if="suggestionList.length">
                <h4 class="sec-title">建议补充（待确认）</h4>
                <div v-if="pendingSuggestions.length" class="suggest-hint">
                  这些是岗位相关但原简历没有依据的方向，系统不会自动写入；采纳后会按你确认的内容重新生成一份新简历。
                </div>
                <div v-if="pendingSuggestions.length" class="batch-bar">
                  <el-checkbox
                    v-if="pendingSuggestions.length > 1"
                    :model-value="allPicked"
                    @change="toggleAllPicked"
                  >全选</el-checkbox>
                  <el-button size="small" type="primary" :disabled="!pickedCount" @click="openBatchApply">
                    采纳所选（{{ pickedCount }} 条）并重新生成
                  </el-button>
                </div>
                <div v-for="s in pendingSuggestions" :key="'s' + s.index" class="suggest-row">
                  <el-checkbox
                    class="suggest-pick"
                    :model-value="!!batchPick[s.index]"
                    @change="(v) => setBatchPick(s.index, v)"
                  />
                  <div class="suggest-main">
                    <el-tag size="small" type="warning" effect="plain">{{ s.section || '补充建议' }}</el-tag>
                    <span class="suggest-text">{{ s.text }}</span>
                    <span class="suggest-reason" :title="s.reason">{{ s.reason }}</span>
                  </div>
                  <div class="suggest-actions">
                    <el-button size="small" type="primary" plain @click="openApplySuggestion(s)">
                      采纳并重新生成
                    </el-button>
                    <el-button size="small" link @click="ignoreSuggestion(s.index)">暂不需要</el-button>
                  </div>
                </div>
                <div v-if="ignoredSuggestions.length" class="ignored-block">
                  <el-button link size="small" @click="showIgnored = !showIgnored">
                    {{ showIgnored ? '收起已忽略' : `已忽略 ${ignoredSuggestions.length} 条` }}
                  </el-button>
                  <template v-if="showIgnored">
                    <div v-for="s in ignoredSuggestions" :key="'ig' + s.index" class="suggest-row ignored">
                      <el-tag size="small" type="info" effect="plain">{{ s.section || '补充建议' }}</el-tag>
                      <span class="suggest-text">{{ s.text }}</span>
                    </div>
                  </template>
                </div>
              </template>
            </template>

            <!-- 历史优化简历 -->
            <h4 class="sec-title">历史优化简历</h4>
            <el-table v-if="documents.length" :data="documents" size="small" stripe>
              <el-table-column prop="id" label="#" width="60" align="center" />
              <el-table-column label="目标岗位" min-width="200" show-overflow-tooltip>
                <template #default="{ row }">{{ row.职位名称 }}{{ row.公司全称 ? ' · ' + row.公司全称 : '' }}</template>
              </el-table-column>
              <el-table-column label="模板" width="150">
                <template #default="{ row }">{{ templateName(row.template_id) }}</template>
              </el-table-column>
              <el-table-column prop="changes" label="改写数" width="70" align="center" />
              <el-table-column prop="rejected" label="未采用" width="70" align="center" />
              <el-table-column label="生成时间" width="150" align="center">
                <template #default="{ row }">{{ (row.created_at || '').slice(0, 16) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="230" align="center">
                <template #default="{ row }">
                  <el-button link type="primary" size="small" @click="loadDetail(row.id)">查看改写对比</el-button>
                  <el-button link type="primary" size="small" @click="downloadDoc(row, 'docx')">Word</el-button>
                  <el-button
                    link
                    type="primary"
                    size="small"
                    :loading="pdfBusyId === row.id"
                    @click="handlePdf(row)"
                  >{{ row.pdf_available ? 'PDF' : '生成 PDF' }}</el-button>
                </template>
              </el-table-column>
            </el-table>
            <el-empty v-else description="还没有优化过的简历，选择目标岗位与模板后开始优化" :image-size="48" />
          </template>
        </el-tab-pane>

        <!-- 模拟面试入口 -->
        <el-tab-pane label="模拟面试" name="interview">
          <div class="entry-box">
            <div class="entry-title">模拟面试</div>
            <div class="entry-desc">
              支持实时语音通话与文字作答，多轮追问，结束后按四方面给出评分与改进建议。
            </div>
            <div class="tip-line">语音仅用于实时识别与播报，不保存录音文件；作答文字用于生成评估。</div>
            <el-button type="primary" @click="goInterview">进入模拟面试</el-button>
          </div>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <el-dialog
      v-model="applyDialog.visible"
      :title="applyDialog.isObjective ? '确认新的求职意向' : '补充真实内容'"
      width="560px"
    >
      <div class="apply-hint">{{ applyDialog.hint }}</div>
      <el-input
        v-model="applyDialog.text"
        type="textarea"
        :rows="4"
        :placeholder="applyDialog.placeholder"
      />
      <template #footer>
        <el-button @click="applyDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="applyDialog.loading" @click="confirmApplySuggestion">
          确认并重新生成
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="batchDialog.visible" title="批量采纳建议并重新生成" width="640px">
      <div class="apply-hint">
        确认后会按你填写的内容写入新简历并重新生成文件；原简历与旧优化文档保持不变。补充内容必须是你真实具备的经历，生成结果请核对后使用。
      </div>
      <div v-for="it in batchDialog.items" :key="it.index" class="batch-item">
        <div class="batch-item-head">
          <el-tag size="small" type="warning" effect="plain">{{ it.section || '补充建议' }}</el-tag>
          <span class="batch-sug">{{ it.suggestion }}</span>
        </div>
        <el-input
          v-model="it.text"
          type="textarea"
          :rows="2"
          :placeholder="it.isObjective ? '填写确认后的求职意向' : '请填写你确实具备的真实内容'"
        />
      </div>
      <template #footer>
        <el-button @click="batchDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="batchDialog.loading" @click="confirmBatchApply">
          确认并重新生成
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  applyResumeSuggestion,
  applyResumeSuggestionsBatch,
  getMatchHistory,
  getPortrait,
  getResumeDocument,
  getResumeOverview,
  ignoreResumeSuggestion,
  listPortraits,
  listReports,
  optimizeResume,
  pollTask,
  downloadResumeDocument,
  generateResumePdf,
  uploadResumeFile,
} from '../api'
import { flow } from '../composables/useFlow'
import { currentStudentId, setCurrentStudent } from '../composables/useStudent'

const route = useRoute()
const router = useRouter()

const activeTab = ref(route.query.tab === 'interview' ? 'interview' : 'resume')
const studentId = currentStudentId
const overview = ref(null)
const overviewLoading = ref(false)
const jobCode = ref('')
const jobOptions = ref([])
const jobSearching = ref(false)
const templateId = ref('tech')
const optimizing = ref(false)
const optProgress = ref(0)
const optStage = ref('')
const detail = ref(null)
const documents = ref([])
const uploading = ref(false)
const resumeInput = ref(null)
const diffOpen = ref(true)
const basisOpen = ref({})
const showIgnored = ref(false)
const pdfBusyId = ref(null)
const applyDialog = ref({
  visible: false,
  loading: false,
  isObjective: false,
  index: -1,
  section: '',
  text: '',
  hint: '',
  placeholder: '',
})

const batchPick = ref({})
const batchDialog = ref({ visible: false, loading: false, items: [] })
const metrics = computed(() => detail.value?.diff?.metrics || null)
const pct = (v) => `${Math.round((Number(v) || 0) * 100)}%`
const pickedIndices = computed(() =>
  pendingSuggestions.value.filter((s) => batchPick.value[s.index]).map((s) => s.index)
)
const pickedCount = computed(() => pickedIndices.value.length)
const allPicked = computed(
  () => pendingSuggestions.value.length > 0 && pickedCount.value === pendingSuggestions.value.length
)
const suggestionStates = computed(() => detail.value?.diff?.suggestion_states || {})
const suggestionList = computed(() =>
  (detail.value?.diff?.suggestions || []).map((s, index) => ({
    ...s,
    index,
    status: suggestionStates.value[String(index)]?.status || 'pending',
  }))
)
const pendingSuggestions = computed(() =>
  suggestionList.value.filter((s) => s.status === 'pending')
)
const ignoredSuggestions = computed(() =>
  suggestionList.value.filter((s) => s.status === 'ignored')
)

const templates = computed(() => overview.value?.templates || [])
const currentTemplate = computed(() => templates.value.find((t) => t.id === templateId.value))
const templateName = (id) => templates.value.find((t) => t.id === id)?.name || id

const searchJobs = async (query) => {
  jobSearching.value = true
  try {
    const data = await listPortraits({ keyword: query || '', page_size: 20 })
    const seen = new Set()
    jobOptions.value = (data.items || []).filter((it) => {
      const key = `${it.职位名称 || ''}|${it.公司全称 || ''}`
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
  } finally {
    jobSearching.value = false
  }
}

const loadOverview = async () => {
  if (!studentId.value) return
  overviewLoading.value = true
  try {
    overview.value = await getResumeOverview(studentId.value)
    documents.value = overview.value.documents || []
    if (!templates.value.some((t) => t.id === templateId.value) && templates.value.length) {
      templateId.value = templates.value[0].id
    }
  } finally {
    overviewLoading.value = false
  }
}

const onResumeFile = async (event) => {
  const file = event.target.files?.[0]
  if (!file || !studentId.value) return
  if (!/\.(docx|pdf)$/i.test(file.name)) {
    ElMessage.warning('仅支持 .docx / .pdf 文件')
    event.target.value = ''
    return
  }
  if (file.size > 10 * 1024 * 1024) {
    ElMessage.warning('文件超过 10MB 限制')
    event.target.value = ''
    return
  }
  uploading.value = true
  try {
    await uploadResumeFile(studentId.value, file)
    ElMessage.success('原始简历已保存，可开始优化')
    await loadOverview()
  } finally {
    uploading.value = false
    event.target.value = ''
  }
}

const loadDetail = async (docId) => {
  if (!studentId.value) return
  try {
    detail.value = await getResumeDocument(docId, studentId.value)
    diffOpen.value = true
    basisOpen.value = {}
    showIgnored.value = false
    batchPick.value = {}
  } catch {
    detail.value = null
  }
}

const toggleBasis = (index) => {
  basisOpen.value = { ...basisOpen.value, [index]: !basisOpen.value[index] }
}

const openApplySuggestion = (s) => {
  const isObjective = /求职意向|objective/i.test(s.section || '')
  applyDialog.value = {
    visible: true,
    loading: false,
    isObjective,
    index: s.index,
    section: s.section || '',
    text: isObjective ? (s.text || '') : '',
    hint: isObjective
      ? '确认后将把求职意向调整为下面的内容，并重新生成一份新简历（不覆盖原简历）。生成结果请核对后使用。'
      : '请填写你确实具备的真实内容；系统会把它写入新简历，并保留原简历不变。生成结果请核对后使用。',
    placeholder: isObjective ? '填写确认后的求职意向' : '例如：我确实有 Hive/Spark 课程项目经历，具体做了……',
  }
}

const confirmApplySuggestion = async () => {
  if (!detail.value || applyDialog.value.loading) return
  const text = (applyDialog.value.text || '').trim()
  if (!text) {
    ElMessage.warning(applyDialog.value.isObjective ? '请填写确认后的求职意向' : '请填写你确实具备的真实内容')
    return
  }
  applyDialog.value.loading = true
  try {
    const { task_id } = await applyResumeSuggestion(detail.value.id, applyDialog.value.index, {
      student_id: studentId.value,
      text,
    })
    const res = await pollTask(task_id, () => {})
    applyDialog.value.visible = false
    ElMessage.success('已按确认内容生成新的优化简历')
    await loadOverview()
    if (res.document_id) await loadDetail(res.document_id)
  } finally {
    applyDialog.value.loading = false
  }
}

const setBatchPick = (index, value) => {
  batchPick.value = { ...batchPick.value, [index]: !!value }
}

const toggleAllPicked = (value) => {
  const next = {}
  for (const s of pendingSuggestions.value) next[s.index] = !!value
  batchPick.value = next
}

const openBatchApply = () => {
  if (!pickedCount.value) return
  const picked = pendingSuggestions.value.filter((s) => batchPick.value[s.index])
  batchDialog.value = {
    visible: true,
    loading: false,
    items: picked.map((s) => {
      const isObjective = /求职意向|objective/i.test(s.section || '')
      return {
        index: s.index,
        section: s.section || '',
        suggestion: s.text || '',
        isObjective,
        text: isObjective ? (s.text || '') : '',
      }
    }),
  }
}

const confirmBatchApply = async () => {
  if (!detail.value || batchDialog.value.loading) return
  const items = batchDialog.value.items || []
  if (!items.length) return
  if (items.some((it) => !(it.text || '').trim())) {
    ElMessage.warning('请为每条建议填写确认后的真实内容')
    return
  }
  if (items.filter((it) => it.isObjective).length > 1) {
    ElMessage.warning('一次只能采纳一条求职意向建议')
    return
  }
  batchDialog.value.loading = true
  try {
    const { task_id } = await applyResumeSuggestionsBatch(detail.value.id, {
      student_id: studentId.value,
      items: items.map((it) => ({ index: it.index, text: it.text.trim() })),
    })
    const res = await pollTask(task_id, () => {})
    batchDialog.value.visible = false
    ElMessage.success(`已按确认内容采纳 ${items.length} 条建议并生成新的优化简历`)
    await loadOverview()
    if (res.document_id) await loadDetail(res.document_id)
  } finally {
    batchDialog.value.loading = false
  }
}

const ignoreSuggestion = async (index) => {
  if (!detail.value) return
  try {
    const updated = await ignoreResumeSuggestion(detail.value.id, index, studentId.value)
    if (updated?.diff) detail.value = updated
    else await loadDetail(detail.value.id)
    ElMessage.success('已忽略这条建议')
  } catch {
    // 请求拦截器已提示
  }
}

const startOptimize = async () => {
  if (!studentId.value || !jobCode.value) return
  const jobName = jobOptions.value.find((j) => j.job_code === jobCode.value)?.职位名称 || jobCode.value
  try {
    await ElMessageBox.confirm(
      `将按「${jobName}」与模板「${currentTemplate.value?.name || templateId.value}」改写简历并生成新文件（约 30-60 秒，将消耗一次 AI 生成）。\n只基于原始简历已有事实改写，不编造经历、技能或数字；输出新文件，不覆盖原始简历。\n改写内容与模板版式仅供参考，请自行核对后使用。`,
      '开始优化简历',
      { type: 'info', confirmButtonText: '确认优化', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  optimizing.value = true
  optProgress.value = 0
  optStage.value = '提交任务'
  try {
    const { task_id } = await optimizeResume({
      student_id: studentId.value,
      job_code: jobCode.value,
      template_id: templateId.value,
    })
    const res = await pollTask(task_id, (task) => {
      optProgress.value = Number(task?.progress ?? 0)
      optStage.value = task?.stage || ''
    })
    ElMessage.success(
      `优化完成：采用改写 ${res.changes ?? 0} 处` +
      (res.reordered ? `，按岗位相关度调整 ${res.reordered} 处顺序` : '') +
      (res.rejected ? `，另有 ${res.rejected} 处因缺少原文依据未采用` : '') +
      (res.pdf_available ? '，已生成 PDF' : '，PDF 生成失败可稍后重试')
    )
    await loadOverview()
    if (res.document_id) await loadDetail(res.document_id)
  } finally {
    optimizing.value = false
    optProgress.value = 0
    optStage.value = ''
  }
}

const downloadDoc = async (doc, format = 'docx') => {
  if (!studentId.value) return
  try {
    const blob = await downloadResumeDocument(doc.id, studentId.value, format)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `优化简历_${doc.职位名称 || doc.id}.${format === 'pdf' ? 'pdf' : 'docx'}`
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success(format === 'pdf' ? '已下载 PDF 简历' : '已下载 Word 简历')
  } catch (err) {
    ElMessage.error(err?.message || '下载失败，请稍后重试')
  }
}

const handlePdf = async (doc) => {
  if (!studentId.value || pdfBusyId.value) return
  if (doc.pdf_available) {
    await downloadDoc(doc, 'pdf')
    return
  }
  pdfBusyId.value = doc.id
  try {
    const updated = await generateResumePdf(doc.id, studentId.value)
    if (detail.value?.id === doc.id) detail.value = updated
    await loadOverview()
    if (updated?.pdf_available) {
      await downloadDoc(updated, 'pdf')
    } else {
      ElMessage.warning('PDF 暂未生成，请稍后重试')
    }
  } catch {
    // 请求拦截器已提示错误
  } finally {
    pdfBusyId.value = null
  }
}

const goInterview = () => {
  router.push({
    path: '/interview',
    query: { student_id: studentId.value, ...(jobCode.value ? { job_code: jobCode.value } : {}) },
  })
}

watch(activeTab, (tab) => {
  if (route.query.tab !== tab) router.replace({ path: '/prep', query: { ...route.query, tab } })
})
watch(() => route.query.tab, (t) => {
  if ((t === 'interview' || t === 'resume') && t !== activeTab.value) activeTab.value = t
})

const resolvePrefillJob = async () => {
  let code = route.query.job_code || flow.job_code || ''
  if (!code && studentId.value) {
    try {
      const reports = await listReports(studentId.value)
      const latestReport = (reports.items || [])[0]
      if (latestReport?.job_code) code = latestReport.job_code
    } catch { /* 无报告时继续回退 */ }
  }
  if (!code && studentId.value) {
    try {
      const hist = await getMatchHistory(studentId.value, { limit: 1 })
      const latestMatch = (hist.items || [])[0]
      if (latestMatch?.job_code) code = latestMatch.job_code
    } catch { /* 无匹配历史时保持空 */ }
  }
  return code ? String(code) : ''
}

onMounted(async () => {
  if (route.query.student_id) setCurrentStudent(Number(route.query.student_id))
  if (!studentId.value) return
  searchJobs('')
  await loadOverview()
  const code = await resolvePrefillJob()
  if (code) {
    try {
      const d = await getPortrait(code)
      if (!jobOptions.value.some((it) => it.job_code === code)) {
        jobOptions.value = [
          { job_code: code, 职位名称: d.职位名称, 公司全称: d.公司全称 },
          ...jobOptions.value,
        ]
      }
    } catch { /* 岗位无画像时仍允许用编码提交 */ }
    jobCode.value = code
  }
  if (route.query.document_id) await loadDetail(Number(route.query.document_id))
})
</script>

<style scoped>
.card-head { display: flex; align-items: center; gap: 12px; }
.card-title { font-weight: 600; }
.header-note { font-size: 14px; color: var(--warm-text-muted); }
.empty-wrap { padding: 16px 0; }
.status-box {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #f7f8fa;
  margin-bottom: 12px;
  font-size: 14px;
}
.status-label { font-weight: 600; color: var(--warm-text); }
.status-label.warn { color: #b7791f; }
.status-main { color: var(--warm-text); }
.status-time { color: var(--warm-text-muted); font-size: 13px; }
.opt-form { margin-bottom: 12px; }
.tip-line { font-size: 14px; color: var(--warm-text-muted); line-height: 1.7; margin-bottom: 10px; }
.opt-progress { margin: 10px 0 14px; }
.opt-stage { font-size: 13px; color: var(--warm-text-muted); }
.result-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 16px 0 8px; flex-wrap: wrap; }
.result-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.result-title { font-size: 16px; font-weight: 600; color: var(--warm-text); }
.result-meta { font-size: 14px; color: var(--warm-text-muted); margin-top: 4px; }
.stat-row { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.metrics-box { background: #f7f8fa; border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; }
.metrics-title { font-size: 14px; font-weight: 600; color: var(--warm-text); margin-bottom: 8px; }
.metrics-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 8px 16px; }
.metric-cell { display: flex; flex-direction: column; gap: 2px; }
.metric-label { font-size: 13px; color: var(--warm-text-muted); }
.metric-value { font-size: 14px; color: var(--warm-text); font-weight: 600; }
.reorder-tip { margin-bottom: 8px; }
.batch-bar { display: flex; align-items: center; gap: 12px; margin-bottom: 6px; }
.suggest-pick { margin-top: 2px; flex-shrink: 0; }
.batch-item { margin-bottom: 12px; }
.batch-item-head { display: flex; align-items: flex-start; gap: 8px; margin-bottom: 6px; }
.batch-sug { font-size: 14px; color: var(--warm-text); line-height: 1.6; }
.sec-title { margin: 14px 0 8px; color: var(--warm-text); font-weight: 600; }
.sec-head-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.sec-head-row .sec-title { margin-bottom: 8px; }
.diff-card { border: 1px solid var(--glass-border, #e5e7eb); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; }
.diff-card-head { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.diff-item-id { font-size: 14px; color: var(--warm-text-muted); flex: 1; }
.diff-original, .diff-new { font-size: 15px; line-height: 1.75; color: var(--warm-text-secondary); }
.diff-original { color: var(--warm-text-secondary); }
.diff-new { color: var(--warm-text); margin-top: 4px; }
.diff-tag { display: inline-block; font-size: 13px; padding: 0 6px; border-radius: 999px; background: #f2f3f5; color: var(--warm-text-muted); margin-right: 6px; }
.diff-tag.new { background: #e9f4ec; color: #3f9d5c; }
.diff-basis { margin-top: 4px; }
.diff-reason, .diff-quote { font-size: 14px; color: var(--warm-text-muted); margin-top: 4px; line-height: 1.7; }
.quote-chip { margin-right: 4px; }
.reject-alert { margin-bottom: 8px; }
.suggest-hint { font-size: 14px; color: var(--warm-text-muted); line-height: 1.7; margin-bottom: 8px; }
.suggest-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 8px 0; border-bottom: 1px dashed #eef0f2; font-size: 14px; }
.suggest-row.ignored { opacity: 0.75; }
.suggest-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.suggest-text { color: var(--warm-text); line-height: 1.7; }
.suggest-reason { color: var(--warm-text-muted); font-size: 14px; line-height: 1.6; }
.suggest-actions { display: flex; align-items: center; gap: 4px; flex-shrink: 0; }
.ignored-block { margin-top: 8px; }
.apply-hint { font-size: 14px; color: var(--warm-text-muted); line-height: 1.7; margin-bottom: 8px; }
.entry-box { padding: 16px 4px; }
.entry-title { font-size: 15px; font-weight: 600; color: var(--warm-text); margin-bottom: 6px; }
.entry-desc { font-size: 14px; color: var(--warm-text-muted); line-height: 1.7; margin-bottom: 12px; }
</style>
