<template>
  <div class="page-sheet">
    <el-card class="page-card" shadow="never">
      <template #header>
        <div class="card-head">
          <span class="card-title">求职准备</span>
          <span class="header-note">简历优化 · 语音模拟面试</span>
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
                <span class="status-time">已保存于 {{ (overview.latest_upload.created_at || '').slice(0, 16) }}</span>
                <el-button size="small" link type="primary" :loading="uploading" @click="resumeInput?.click()">
                  更换简历
                </el-button>
                <span class="status-tip">优化只读取该原始简历，不覆盖原文件</span>
              </template>
              <template v-else-if="overview">
                <span class="status-label warn">缺少原始简历</span>
                <span class="status-main">还没有保存原始简历，直接上传一份即可使用简历优化（不改变现有画像）</span>
                <el-button size="small" type="primary" plain :loading="uploading" @click="resumeInput?.click()">
                  上传原始简历
                </el-button>
              </template>
              <input ref="resumeInput" type="file" accept=".docx,.pdf" style="display: none" @change="onResumeFile" />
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
            <div class="tip-line">
              {{ currentTemplate?.desc }}。只重排、提炼、量化原简历已有事实，不编造经历、数字或技能；新增建议会标注「待确认」且不写入正文。原始简历和生成文件仅保存在本机，删除学生时一并清理。
            </div>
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
                    模板：{{ templateName(detail.template_id) }} ｜ 公司：{{ detail.公司全称 || '—' }} ｜ 生成于 {{ (detail.created_at || '—').slice(0, 16) }}
                  </div>
                </div>
                <el-button type="primary" plain :icon="'Download'" @click="downloadDoc(detail)">下载优化简历 .docx</el-button>
              </div>

              <div class="stat-row">
                <el-tag type="success" effect="plain">已应用改写 {{ detail.diff?.changes?.length || 0 }} 处</el-tag>
                <el-tag v-if="detail.diff?.rejected?.length" type="danger" effect="plain">
                  因缺少原文依据未采用 {{ detail.diff.rejected.length }} 处
                </el-tag>
                <el-tag v-if="detail.diff?.suggestions?.length" type="warning" effect="plain">
                  待确认建议 {{ detail.diff.suggestions.length }} 条（未写入正文）
                </el-tag>
              </div>

              <h4 class="sec-title">改写对比</h4>
              <el-empty v-if="!detail.diff?.changes?.length" description="本次没有可应用的改写，已按原简历事实排版" :image-size="48" />
              <div v-for="(c, i) in detail.diff?.changes || []" :key="i" class="diff-card">
                <div class="diff-item-id">第 {{ i + 1 }} 处</div>
                <div class="diff-original"><span class="diff-tag">原文</span>{{ c.original }}</div>
                <div class="diff-new"><span class="diff-tag new">改写</span>{{ c.rewritten }}</div>
                <div v-if="c.reason" class="diff-reason">理由：{{ c.reason }}</div>
                <div v-if="c.source_quotes?.length" class="diff-quote">
                  原文依据：<span v-for="(q, qi) in c.source_quotes" :key="qi" class="quote-chip">「{{ q }}」</span>
                </div>
              </div>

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

              <template v-if="detail.diff?.suggestions?.length">
                <h4 class="sec-title">建议补充（待你确认，未写入简历正文）</h4>
                <div v-for="(s, i) in detail.diff.suggestions" :key="'s' + i" class="suggest-row">
                  <el-tag size="small" type="warning" effect="plain">{{ s.section || '补充建议' }}</el-tag>
                  <span class="suggest-text">{{ s.text }}</span>
                  <span class="suggest-reason">{{ s.reason }}</span>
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
              <el-table-column label="操作" width="170" align="center">
                <template #default="{ row }">
                  <el-button link type="primary" size="small" @click="loadDetail(row.id)">查看改写对比</el-button>
                  <el-button link type="primary" size="small" @click="downloadDoc(row)">下载</el-button>
                </template>
              </el-table-column>
            </el-table>
            <el-empty v-else description="还没有优化过的简历，选择目标岗位与模板后开始优化" :image-size="48" />
          </template>
        </el-tab-pane>

        <!-- 模拟面试入口 -->
        <el-tab-pane label="模拟面试" name="interview">
          <div class="entry-box">
            <div class="entry-title">支持语音与文字作答的多轮模拟面试</div>
            <div class="entry-desc">
              根据目标岗位与你的画像出题、追问；语音作答会自动转为可编辑文字（不保存录音）；
              结束后从四个维度生成评估，并记录需要补强的薄弱技能。
            </div>
            <el-button type="primary" @click="goInterview">进入模拟面试</el-button>
            <div class="tip-line">若浏览器不支持录音或识别失败，可直接输入文本作答。</div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  getPortrait,
  getResumeDocument,
  getResumeOverview,
  listPortraits,
  optimizeResume,
  pollTask,
  downloadResumeDocument,
  uploadResumeFile,
} from '../api'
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
  } catch {
    detail.value = null
  }
}

const startOptimize = async () => {
  if (!studentId.value || !jobCode.value) return
  const jobName = jobOptions.value.find((j) => j.job_code === jobCode.value)?.职位名称 || jobCode.value
  try {
    await ElMessageBox.confirm(
      `将按「${jobName}」与模板「${currentTemplate.value?.name || templateId.value}」改写简历并生成新文件（约 30-60 秒，将消耗一次 AI 生成）。
只基于原始简历已有事实改写，不编造经历/技能/数字；输出新文件，不覆盖原始简历。`,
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
      (res.rejected ? `，另有 ${res.rejected} 处因缺少原文依据未采用` : '')
    )
    await loadOverview()
    if (res.document_id) await loadDetail(res.document_id)
  } finally {
    optimizing.value = false
    optProgress.value = 0
    optStage.value = ''
  }
}

const downloadDoc = async (doc) => {
  if (!studentId.value) return
  try {
    const blob = await downloadResumeDocument(doc.id, studentId.value)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `优化简历_${doc.职位名称 || doc.id}.docx`
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('已下载优化简历')
  } catch (err) {
    ElMessage.error(err?.message || '下载失败，请稍后重试')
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

onMounted(async () => {
  if (route.query.student_id) setCurrentStudent(Number(route.query.student_id))
  if (!studentId.value) return
  searchJobs('')
  await loadOverview()
  const qJob = route.query.job_code
  if (qJob) {
    const code = String(qJob)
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
.header-note { font-size: 13px; color: var(--warm-text-muted); }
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
  font-size: 13px;
}
.status-label { font-weight: 600; color: var(--warm-text); }
.status-label.warn { color: #b7791f; }
.status-main { color: var(--warm-text); }
.status-time, .status-tip { color: var(--warm-text-muted); font-size: 12px; }
.opt-form { margin-bottom: 4px; }
.tip-line { font-size: 12.5px; color: var(--warm-text-muted); line-height: 1.8; margin-bottom: 10px; }
.opt-progress { margin: 10px 0 14px; }
.opt-stage { font-size: 12px; color: var(--warm-text-muted); }
.result-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 16px 0 8px; flex-wrap: wrap; }
.result-title { font-weight: 600; color: var(--warm-text); }
.result-meta { font-size: 12.5px; color: var(--warm-text-muted); margin-top: 4px; }
.stat-row { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.sec-title { margin: 14px 0 8px; color: var(--warm-text); font-weight: 600; }
.diff-card { border: 1px solid var(--glass-border, #e5e7eb); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; }
.diff-item-id { font-size: 11px; color: #a0a6af; margin-bottom: 4px; }
.diff-original, .diff-new { font-size: 13px; line-height: 1.7; color: var(--warm-text-secondary); }
.diff-original { color: var(--warm-text-muted); }
.diff-new { color: var(--warm-text); margin-top: 4px; }
.diff-tag { display: inline-block; font-size: 11px; padding: 0 6px; border-radius: 999px; background: #f2f3f5; color: var(--warm-text-muted); margin-right: 6px; }
.diff-tag.new { background: #e9f4ec; color: #3f9d5c; }
.diff-reason, .diff-quote { font-size: 12px; color: var(--warm-text-muted); margin-top: 4px; line-height: 1.7; }
.quote-chip { margin-right: 4px; }
.reject-alert { margin-bottom: 8px; }
.suggest-row { display: flex; align-items: baseline; gap: 8px; padding: 5px 0; border-bottom: 1px dashed #eef0f2; font-size: 13px; }
.suggest-text { color: var(--warm-text); }
.suggest-reason { color: var(--warm-text-muted); font-size: 12px; }
.entry-box { padding: 16px 4px; }
.entry-title { font-size: 15px; font-weight: 600; color: var(--warm-text); margin-bottom: 6px; }
.entry-desc { font-size: 13px; color: var(--warm-text-muted); line-height: 1.8; margin-bottom: 14px; }
</style>
