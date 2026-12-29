<template>
  <div class="page-sheet">
    <!-- 我的画像页签：画像录入与展示 / 我的画像档案（原学生档案并入） -->
    <el-card class="page-card nav-card" shadow="never">
      <el-tabs v-model="pageTab" class="page-tabs">
        <el-tab-pane label="生成与查看画像" name="profile" />
        <el-tab-pane label="我的画像档案" name="archive" />
      </el-tabs>
    </el-card>

    <template v-if="pageTab === 'profile'">
    <!-- 双通道录入 -->
    <el-card class="page-card" shadow="never">
      <template #header>
        <div class="card-head">
          <span class="card-title">我的画像</span>
        </div>
      </template>

      <el-tabs v-model="tab">
        <!-- 简历上传 -->
        <el-tab-pane label="简历上传" name="resume">
          <el-upload
            v-if="!formLoading"
            drag
            accept=".docx,.pdf"
            :show-file-list="false"
            :before-upload="beforeUpload"
            :http-request="doUpload"
          >
            <el-icon class="el-icon--upload" :size="42"><UploadFilled /></el-icon>
            <div class="el-upload__text">拖拽简历到此处，或<em>点击上传</em></div>
          </el-upload>
          <ProgressSteps
            v-else
            :steps="parseSteps"
            :active="progressActive"
            :elapsed="elapsed"
            :tip="progressStage"
          />
          <div v-if="!formLoading" class="upload-tip">支持 .docx / .pdf，单个文件不超过 10MB</div>
        </el-tab-pane>

        <!-- 表单填写 -->
        <el-tab-pane label="表单填写" name="form">
          <div class="form-tip">至少填写一项；专业技能按「技能名：掌握程度」填写，例如「Vue：熟练」。</div>
          <el-form label-width="90px">
            <el-row :gutter="16">
              <el-col :span="8">
                <el-form-item label="姓名">
                  <el-input v-model="form.姓名" placeholder="选填" />
                </el-form-item>
              </el-col>
              <el-col :span="8">
                <el-form-item label="学历">
                  <el-select v-model="form.学历" placeholder="选填" clearable style="width: 100%">
                    <el-option v-for="d in degrees" :key="d" :label="d" :value="d" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="8">
                <el-form-item label="专业">
                  <el-input v-model="form.专业" placeholder="选填" />
                </el-form-item>
              </el-col>
            </el-row>

            <el-form-item
              v-for="field in listFields"
              :key="field.key"
              :label="field.label"
            >
              <div class="list-editor">
                <div v-for="(item, i) in form[field.key]" :key="i" class="list-row">
                  <el-input
                    v-model="form[field.key][i]"
                    :placeholder="field.placeholder"
                  />
                  <el-button
                    type="danger"
                    plain
                    circle
                    icon="Delete"
                    @click="form[field.key].splice(i, 1)"
                  />
                </div>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :icon="field.icon"
                  @click="form[field.key].push('')"
                >添加{{ field.label }}</el-button>
              </div>
            </el-form-item>

            <el-form-item label="校园经历">
              <el-input v-model="form.校园经历" type="textarea" :rows="2" placeholder="学生组织、社团、竞赛等（选填）" />
            </el-form-item>
            <el-form-item label="自我评价">
              <el-input v-model="form.自我评价" type="textarea" :rows="2" placeholder="选填" />
            </el-form-item>
            <el-form-item>
              <el-button type="primary" :loading="formLoading" @click="submitForm">
                生成画像
              </el-button>
            </el-form-item>
          </el-form>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <!-- 画像结果 -->
    <template v-if="result">
      <!-- 流程引导：一键带画像去匹配 -->
      <el-alert type="success" :closable="false" class="goto-alert">
        <template #title>
          <div class="goto-row">
            <span><template v-if="profile.姓名">已为{{ profile.姓名 }}生成画像</template><template v-else>画像已生成</template></span>
            <el-button type="primary" size="small" :icon="'Connection'" @click="goMatch">
              带画像去匹配
            </el-button>
          </div>
        </template>
      </el-alert>

      <el-card class="page-card result-card" shadow="never">
        <template #header>
          <div class="card-head">
            <span>画像结果</span>
            <el-tag :type="result.input_type === 'resume' ? 'primary' : 'success'">
              {{ result.input_type === 'resume' ? '简历解析' : '表单填写' }}
            </el-tag>
          </div>
        </template>

        <el-row :gutter="16">
          <el-col :span="16">
            <el-descriptions :column="3" border>
              <el-descriptions-item label="姓名">{{ profile.姓名 || '未填写' }}</el-descriptions-item>
              <el-descriptions-item label="学历">{{ profile.学历 || '未填写' }}</el-descriptions-item>
              <el-descriptions-item label="专业">{{ profile.专业 || '未填写' }}</el-descriptions-item>
            </el-descriptions>

            <h4 class="sec-title">专业技能</h4>
            <div class="tags">
              <el-tag
                v-for="s in profile.专业技能"
                :key="s"
                :type="isPlanSkill(s) ? 'success' : 'primary'"
                effect="plain"
                closable
                :class="{ 'plan-skill-tag': isPlanSkill(s), 'skill-tag': true }"
                :title="isPlanSkill(s) ? `${s}（通过成长计划加入，可点 × 移除）` : `${s}（可点 × 移除）`"
                @close="onRemoveSkill(s)"
              >
                {{ s.length > 24 ? s.slice(0, 24) + '…' : s }}
              </el-tag>
              <el-empty v-if="!profile.专业技能?.length" description="无" :image-size="40" />
            </div>

            <h4 class="sec-title">证书清单</h4>
            <div class="tags">
              <el-tag v-for="c in profile.证书清单" :key="c" type="success" effect="plain">{{ c }}</el-tag>
              <el-empty v-if="!profile.证书清单?.length" description="无" :image-size="40" />
            </div>

            <h4 class="sec-title">项目经历</h4>
            <ul class="plain-list">
              <li v-for="p in profile.项目经历" :key="p">{{ p }}</li>
            </ul>
            <el-empty v-if="!profile.项目经历?.length" description="无" :image-size="40" />

            <h4 class="sec-title">实习经历</h4>
            <ul class="plain-list">
              <li v-for="p in profile.实习经历" :key="p">{{ p }}</li>
            </ul>
            <el-empty v-if="!profile.实习经历?.length" description="无" :image-size="40" />
          </el-col>

          <el-col :span="8">
            <div class="score-box">
              <div class="score-item">
                <div class="score-label">画像完整度</div>
                <el-progress type="dashboard" :percentage="Math.round(result.completeness)" :color="scoreColor" />
              </div>
              <div class="score-item">
                <div class="score-label">综合竞争力</div>
                <el-progress type="dashboard" :percentage="result.competitiveness" :color="scoreColor" />
              </div>
            </div>
            <el-alert
              v-if="result.competitiveness_reason"
              :title="`竞争力理由：${result.competitiveness_reason}`"
              type="info"
              :closable="false"
              class="reason-alert"
            />
          </el-col>
        </el-row>

        <!-- 五维强度 -->
        <h4 class="sec-title">五维能力强度</h4>
        <el-row :gutter="16" class="dim-row">
          <el-col :span="10">
            <RadarChart
              :indicators="dimIndicators"
              :series="dimSeries"
              :height="240"
            />
          </el-col>
          <el-col :span="14">
            <div class="dims">
              <div v-for="(level, dim) in profile.维度强度" :key="dim" class="dim-item">
                <div class="dim-name">{{ dim }}</div>
                <el-tag :type="levelType(level)" size="large">{{ level === '简历未体现' ? '暂未体现' : level }}</el-tag>
              </div>
            </div>
          </el-col>
        </el-row>
        <el-collapse v-if="Object.keys(profile.维度依据 || {}).length" class="dim-collapse">
          <el-collapse-item title="维度判定依据">
            <div v-for="(text, dim) in profile.维度依据" :key="dim" class="evidence-row">
              <b>{{ dim }}：</b>{{ text || '暂未体现' }}
            </div>
          </el-collapse-item>
        </el-collapse>

        <!-- 画像依据 -->
        <el-collapse v-if="profile.画像依据?.length" class="dim-collapse">
          <el-collapse-item title="画像依据（原文摘录）">
            <div v-for="(text, i) in profile.画像依据" :key="i" class="evidence-row">「{{ text }}」</div>
          </el-collapse-item>
        </el-collapse>
      </el-card>
    </template>
    </template>

    <!-- 我的画像档案（原学生档案管理并入）：查看/设为当前/更新简历/删除/跳转成长计划 -->
    <template v-else>
      <el-card class="page-card" shadow="never">
        <template #header>
          <div class="card-head">
            <span class="card-title">我的画像档案</span>
            <div class="lookup">
              <el-input
                v-model="archiveKeyword"
                placeholder="按姓名/专业搜索"
                style="width: 220px"
                clearable
                @keyup.enter="fetchArchive"
                @clear="fetchArchive"
              />
              <el-button type="primary" plain :loading="archiveLoading" @click="fetchArchive">搜索</el-button>
              <el-button type="primary" @click="startNewProfile">+ 新建画像</el-button>
            </div>
          </div>
        </template>
        <el-table v-loading="archiveLoading" :data="archiveItems" size="small" stripe>
          <el-table-column label="姓名" width="120">
            <template #default="{ row }">
              <span class="name-cell">
                {{ row.name || '未命名' }}
                <el-tag v-if="isArchiveCurrent(row)" type="success" size="small">当前</el-tag>
              </span>
            </template>
          </el-table-column>
          <el-table-column label="备注" min-width="150">
            <template #default="{ row }">
              <span class="remark-text">{{ row.remark || '—' }}</span>
              <el-button link type="primary" size="small" class="remark-edit" @click="editRemark(row)">
                {{ row.remark ? '修改' : '添加' }}
              </el-button>
            </template>
          </el-table-column>
          <el-table-column prop="学历" label="学历" width="70" />
          <el-table-column prop="专业" label="专业" min-width="110" show-overflow-tooltip />
          <el-table-column label="生成方式" width="100" align="center">
            <template #default="{ row }">
              <el-tag :type="row.input_type === 'resume' ? 'primary' : 'success'" size="small">
                {{ row.input_type === 'resume' ? '简历解析' : '表单填写' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="完整度" width="110" align="center">
            <template #default="{ row }">
              <el-progress :percentage="Math.round(row.completeness || 0)" :stroke-width="8" :color="scoreColor" />
            </template>
          </el-table-column>
          <el-table-column label="竞争力" width="70" align="center">
            <template #default="{ row }">{{ row.competitiveness ?? '-' }}</template>
          </el-table-column>
          <el-table-column label="创建时间" width="130" align="center">
            <template #default="{ row }">{{ (row.created_at || '').slice(0, 16) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="130" align="center">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="archiveViewProfile(row)">查看画像</el-button>
              <el-dropdown trigger="click" @command="(cmd) => onArchiveCommand(cmd, row)">
                <el-button link type="primary" size="small" :loading="archiveUploadingId === row.student_id">
                  更多
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="plan">成长计划</el-dropdown-item>
                    <el-dropdown-item command="upload">更新简历</el-dropdown-item>
                    <el-dropdown-item command="current" :disabled="isArchiveCurrent(row)">设为当前</el-dropdown-item>
                    <el-dropdown-item command="delete" divided>删除</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </template>
          </el-table-column>
        </el-table>
        <el-empty v-if="!archiveLoading && !archiveItems.length" description="暂无学生档案，请先上传简历或填写表单生成画像" />
        <input ref="archiveFileInput" type="file" accept=".docx,.pdf" style="display: none" @change="onArchiveFile" />
      </el-card>
    </template>
  </div>
</template>

<script setup>
import { reactive, ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  uploadResume,
  submitProfile,
  getStudent,
  pollTask,
  listStudents,
  deleteStudent,
  reuploadResume,
  updateStudentRemark,
  removeStudentSkill,
} from '../api'
import RadarChart from '../components/RadarChart.vue'
import { describeProfileAccessError } from '../utils/profileAccess'
import ProgressSteps from '../components/ProgressSteps.vue'
import { flow, setFlow, clearFlow } from '../composables/useFlow'
import { currentStudentId, setCurrentStudent } from '../composables/useStudent'

const route = useRoute()
const router = useRouter()
const tab = ref('resume')
const formLoading = ref(false)
const result = ref(null)
const degrees = ['博士', '硕士', '本科', '专科']

// 解析阶段进度提示：真实任务进度来自 tasks 表（解析在请求内同步完成，抽取/评分入库在任务内）
const parseSteps = ['解析简历内容', '提取画像要点', '计算完整度与竞争力']
const progressActive = ref(0)
const progressStage = ref('')
const elapsed = ref(0)
let progressTimer = null
const startProgress = () => {
  progressActive.value = 0
  progressStage.value = ''
  elapsed.value = 0
  progressTimer = setInterval(() => {
    elapsed.value += 1
  }, 1000)
}
const stopProgress = () => {
  clearInterval(progressTimer)
  progressTimer = null
}
const onTaskUpdate = (task) => {
  const p = Number(task?.progress ?? 0)
  progressActive.value = p < 30 ? 0 : p < 80 ? 1 : 2
  if (task?.stage) progressStage.value = task.stage
}
onBeforeUnmount(stopProgress)

const listFields = [
  { key: '专业技能', label: '专业技能', placeholder: '技能名：掌握程度', icon: 'Plus' },
  { key: '证书清单', label: '证书清单', placeholder: '证书名称', icon: 'Plus' },
  { key: '项目经历', label: '项目经历', placeholder: '项目名称：职责/成果', icon: 'Plus' },
  { key: '实习经历', label: '实习经历', placeholder: '公司/岗位：工作内容', icon: 'Plus' },
]

const form = reactive({
  姓名: '',
  学历: '',
  专业: '',
  专业技能: [''],
  证书清单: [''],
  项目经历: [''],
  实习经历: [''],
  校园经历: '',
  自我评价: '',
})

const profile = computed(() => result.value?.profile || {})
const isPlanSkill = (s) => String(s || '').includes('计划确认掌握')
const removingSkill = ref('')
const onRemoveSkill = async (s) => {
  if (removingSkill.value) return
  const name = String(s || '').split('：')[0].split(':')[0].trim()
  const planTip = isPlanSkill(s)
    ? '关联的成长计划任务会恢复为未记入，之后可重新记入；'
    : ''
  try {
    await ElMessageBox.confirm(
      `将从画像中移除技能「${name}」。${planTip}旧画像会存档，并刷新当前岗位匹配结果。确定继续？`,
      '移除技能',
      { type: 'warning', confirmButtonText: '移除', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  removingSkill.value = s
  try {
    const res = await removeStudentSkill(result.value.student_id, s)
    await viewStudentProfile(result.value.student_id, false)
    ElMessage.success(res.提示 || `已移除技能「${name}」`)
  } finally {
    removingSkill.value = ''
  }
}

// 五维强度雷达（强/中/弱 → 示意分值）
const levelScore = { 强: 90, 中: 60, 弱: 30 }
const dimIndicators = computed(() =>
  Object.keys(profile.value.维度强度 || {}).map((name) => ({ name, max: 100 }))
)
const dimSeries = computed(() => [
  {
    name: '能力强度',
    value: Object.values(profile.value.维度强度 || {}).map((lv) => levelScore[lv] ?? 50),
  },
])

const scoreColor = [{ color: '#f56c6c', percentage: 40 }, { color: '#e6a23c', percentage: 70 }, { color: '#67c23a', percentage: 100 }]

const levelType = (level) =>
  ({ 强: 'success', 中: 'warning', 弱: 'danger' }[level] || 'info')

const goMatch = () => {
  router.push({ path: '/match', query: { student_id: result.value.student_id } })
}

// ---- 我的画像档案（并入原学生档案管理） ----
const pageTab = ref('profile')
const archiveItems = ref([])
const archiveLoading = ref(false)
const archiveKeyword = ref('')
const archiveUploadingId = ref(null)
const archiveFileInput = ref(null)
const archiveTargetRow = ref(null)
const forceNewProfile = ref(false)

const startNewProfile = () => {
  forceNewProfile.value = true
  pageTab.value = 'profile'
  result.value = null
}

const editRemark = (row) => {
  ElMessageBox.prompt('给这份画像档案起一个备注名，便于区分（如“2026 春招版”）', '编辑备注', {
    confirmButtonText: '保存',
    cancelButtonText: '取消',
    inputValue: row.remark || '',
    inputPlaceholder: '最多 40 字，可留空',
  }).then(async ({ value }) => {
    const remark = (value || '').trim().slice(0, 40)
    await updateStudentRemark(row.student_id, remark)
    row.remark = remark
    ElMessage.success('备注已保存')
  }).catch(() => {})
}

const isArchiveCurrent = (row) =>
  Number(flow.student_id || currentStudentId.value) === Number(row.student_id)

const fetchArchive = async () => {
  archiveLoading.value = true
  try {
    const data = await listStudents(archiveKeyword.value.trim())
    archiveItems.value = data.items || []
  } finally {
    archiveLoading.value = false
  }
}

// 首次点击「我的画像档案」页签时按需加载（此前仅在带 ?tab=archive 挂载时加载，普通点击会恒为空）
watch(pageTab, (tab) => {
  if (tab === 'archive') fetchArchive()
})

const archiveViewProfile = async (row) => {
  pageTab.value = 'profile'
  await viewStudentProfile(row.student_id)
}

const archiveOpenPlan = (row) => {
  setCurrentStudent(row.student_id)
  router.push({ path: '/plan', query: { student_id: row.student_id } })
}

const archiveSetCurrent = (row) => {
  setFlow({
    student_id: row.student_id,
    student_name: row.name,
    job_code: '',
    job_name: '',
    match_done: false,
    report_done: false,
  })
  setCurrentStudent(row.student_id)
  ElMessage.success(`当前画像已切换为「${row.name || `画像 ${row.student_id}`}」`)
}

const triggerArchiveUpload = (row) => {
  archiveTargetRow.value = row
  archiveFileInput.value?.click()
}

const onArchiveCommand = (cmd, row) => {
  if (cmd === 'plan') archiveOpenPlan(row)
  else if (cmd === 'upload') triggerArchiveUpload(row)
  else if (cmd === 'current') archiveSetCurrent(row)
  else if (cmd === 'delete') archiveRemove(row)
}

const onArchiveFile = async (event) => {
  const file = event.target.files?.[0]
  const row = archiveTargetRow.value
  if (!file || !row) return
  archiveUploadingId.value = row.student_id
  try {
    const { task_id } = await reuploadResume(row.student_id, file)
    await pollTask(task_id, () => {})
    ElMessage.success('画像已更新')
    await fetchArchive()
    if (Number(flow.student_id) === Number(row.student_id)) await archiveViewProfile(row)
  } finally {
    archiveUploadingId.value = null
    event.target.value = ''
    archiveTargetRow.value = null
  }
}

const archiveRemove = (row) => {
  ElMessageBox.confirm(
    `将删除学生「${row.name || `学生 ${row.student_id}`}」及其全部报告、匹配历史、画像历史、成长计划、AI 对话记录、简历文档与面试记录，删除后不可恢复，确定继续？`,
    '删除确认',
    { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
  ).then(async () => {
    await deleteStudent(row.student_id)
    if (isArchiveCurrent(row)) {
      clearFlow()
      setCurrentStudent(null)
      result.value = null
    }
    ElMessage.success('已删除')
    fetchArchive()
  }).catch(() => {})
}

// 持久化恢复：页面挂载时若流程状态里有画像 ID，自动从后端取回展示
onMounted(async () => {
  if (route.query.tab === 'archive') pageTab.value = 'archive'
  // 新标签页恢复：流程状态为空时回退到全局当前学生（localStorage）
  const sid = Number(flow.student_id || currentStudentId.value || 0)
  if (!sid) return
  if (!flow.student_id) {
    setFlow({
      student_id: sid,
      student_name: '',
      job_code: '',
      job_name: '',
      match_done: false,
      report_done: false,
    })
  }
  try {
    await viewStudentProfile(sid, false, true)
  } catch (err) {
    // 画像不可见或已失效：清空残留状态，并按未登录/账号不匹配/画像失效给出区分提示
    clearFlow()
    setCurrentStudent(null)
    const info = describeProfileAccessError(err, '原学生画像已失效，请重新生成画像')
    ElMessage.warning(info.message)
  }
})

const beforeUpload = (file) => {
  const ok = /\.(docx|pdf)$/i.test(file.name)
  if (!ok) {
    ElMessage.warning('仅支持 .docx / .pdf 文件')
    return false
  }
  if (file.size > 10 * 1024 * 1024) {
    ElMessage.warning('文件超过 10MB 限制')
    return false
  }
  return true
}

const showResult = (data) => {
  result.value = data
  // 写入流程状态与全局当前学生；新画像会使下游匹配/报告结果失效，一并重置
  setFlow({
    student_id: data.student_id,
    student_name: data.profile?.姓名 || '',
    job_code: '',
    job_name: '',
    match_done: false,
    report_done: false,
  })
  setCurrentStudent(data.student_id)
  ElMessage.success('画像生成完成')
}

const doUpload = async ({ file }) => {
  let mode = 'new'
  if (currentStudentId.value && !forceNewProfile.value) {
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
  formLoading.value = true
  startProgress()
  progressStage.value = '解析简历内容'
  try {
    const req = mode === 'update'
      ? reuploadResume(currentStudentId.value, file)
      : uploadResume(file)
    const { task_id } = await req
    showResult(await pollTask(task_id, onTaskUpdate))
  } catch (err) {
    // axios HTTP 错误已由拦截器提示；仅补任务失败/超时的提示
    if (!err?.response) ElMessage.error(err?.message || '画像生成失败')
  } finally {
    forceNewProfile.value = false
    stopProgress()
    formLoading.value = false
  }
}

const submitForm = async () => {
  const payload = { ...form }
  for (const f of listFields) payload[f.key] = form[f.key].map((s) => s.trim()).filter(Boolean)
  // 专业技能硬校验：匹配引擎按"："切分技能名（matching.extract_student_skills），
  // 缺少"："的条目整条进长尾归一并大概率诚实拒绝，导致技能无法参与评分
  const badSkills = payload['专业技能'].filter((s) => !/[：:]/.test(s))
  if (badSkills.length) {
    ElMessage.warning(
      `专业技能第 ${payload['专业技能'].indexOf(badSkills[0]) + 1} 条格式不正确，请按「技能名：掌握程度」填写，例如「Vue：熟练」`
    )
    return
  }
  if (currentStudentId.value && !forceNewProfile.value) {
    try {
      await ElMessageBox.confirm(
        '表单填写会新建一份画像档案，不会覆盖当前画像。是否继续？',
        '新建画像档案',
        { type: 'info', confirmButtonText: '新建并生成', cancelButtonText: '取消' }
      )
    } catch {
      return
    }
  }
  formLoading.value = true
  startProgress()
  try {
    const { task_id } = await submitProfile(payload)
    showResult(await pollTask(task_id, onTaskUpdate))
  } catch (err) {
    if (!err?.response) ElMessage.error(err?.message || '画像生成失败')
  } finally {
    forceNewProfile.value = false
    stopProgress()
    formLoading.value = false
  }
}

const viewStudentProfile = async (id, resetFlow = true, silent = false) => {
  const data = await getStudent(id, silent ? { silent: true } : {})
  result.value = {
    student_id: data.student_id,
    input_type: data.input_type,
    profile: data.profile,
    completeness: data.completeness,
    competitiveness: data.competitiveness,
    competitiveness_reason: data.profile?.竞争力理由 || '',
  }
  if (resetFlow) {
    setFlow({
      student_id: data.student_id,
      student_name: data.profile?.姓名 || '',
      job_code: '',
      job_name: '',
      match_done: false,
      report_done: false,
    })
    setCurrentStudent(data.student_id)
  }
}
</script>

<style scoped>
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-weight: 600;
}
.nav-card :deep(.el-card__body) { padding: 0 18px; }
.page-tabs :deep(.el-tabs__header) { margin-bottom: 0; }
.page-tabs :deep(.el-tabs__nav-wrap::after) { display: none; }
.name-cell { display: inline-flex; align-items: center; gap: 6px; }
.remark-text { color: var(--warm-text-secondary); }
.remark-edit { margin-left: 6px; }
/* 画像结果以纯文本/列表为主，白卡 + 细边保证可读性 */
.result-card {
  background: #ffffff;
  border-color: var(--glass-border);
}
.goto-alert {
  margin-bottom: 16px;
}
.goto-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.lookup { display: flex; gap: 8px; }
.list-editor { width: 100%; }
.list-row { display: flex; gap: 8px; margin-bottom: 8px; }
.upload-tip { margin-top: 8px; font-size: 13px; color: var(--warm-text-muted); }
.form-tip { margin: 0 0 12px; font-size: 14px; color: var(--warm-text-muted); }
.sec-title { margin: 16px 0 8px; color: var(--warm-text); font-weight: 600; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.plan-skill-tag {
  border-color: #67c23a;
  color: #3f9d5c;
  background: #ffffff;
}
.skill-tag :deep(.el-tag__close) { display: none; }
.skill-tag:hover :deep(.el-tag__close),
.plan-skill-tag :deep(.el-tag__close) { display: inline-flex; }
.plain-list { padding-left: 20px; color: var(--warm-text-secondary); line-height: 1.8; }
.score-box { display: flex; justify-content: space-around; padding: 8px 0; }
.score-item { text-align: center; }
.score-label { margin-bottom: 8px; color: var(--warm-text-secondary); font-size: 15px; }
.reason-alert { margin-top: 12px; white-space: pre-wrap; }
.dims { display: flex; gap: 24px; flex-wrap: wrap; padding: 4px 0 12px; align-items: center; justify-content: center; height: 100%; }
.dim-item { text-align: center; }
.dim-name { margin-bottom: 6px; color: var(--warm-text-secondary); font-size: 15px; }
.dim-row { margin-bottom: 8px; }
.dim-collapse { margin-top: 8px; }
.evidence-row { color: var(--warm-text-secondary); line-height: 1.8; }
</style>
