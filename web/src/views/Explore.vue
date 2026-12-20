<template>
  <div class="page-sheet">
    <el-card class="page-card" shadow="never">
      <template #header>
        <div class="card-head">
          <span class="card-title">探方向</span>
          <span class="header-note">方向推荐 · 市场需求 · 岗位画像 · 职业图谱</span>
        </div>
      </template>

      <el-tabs v-model="activeTab">
        <!-- 我的方向推荐（默认首屏） -->
        <el-tab-pane label="我的方向推荐" name="directions">
          <div v-if="!studentId" class="empty-wrap">
            <el-empty description="请先选择或生成学生画像，查看你的方向推荐">
              <el-button type="primary" @click="$router.push('/student')">去我的画像</el-button>
            </el-empty>
          </div>
          <template v-else>
            <div v-loading="matrixRefreshing" :element-loading-text="matrixProgressText">
              <div class="dir-head">
                <div class="dir-student">
                  <template v-if="studentDetail">
                    <b>{{ studentDetail.name || `学生 ${studentDetail.student_id}` }}</b>
                    <el-tag size="small" effect="plain">{{ studentDetail.profile?.学历 || '学历未填' }}</el-tag>
                    <el-tag size="small" effect="plain">{{ studentDetail.profile?.专业 || '专业未填' }}</el-tag>
                    <span class="metric">完整度 {{ Math.round(studentDetail.completeness || 0) }}%</span>
                  </template>
                </div>
                <el-button
                  type="primary"
                  plain
                  size="small"
                  :loading="matrixRefreshing"
                  @click="refreshMatrix"
                >更新方向推荐</el-button>
              </div>

              <el-alert
                v-if="matrixStale"
                type="warning"
                :closable="false"
                class="stale-alert"
                title="画像在方向推荐生成后有更新，推荐结果可能已过期，建议点击「更新方向推荐」重新计算"
              />
              <div v-if="matrix?.built_at" class="meta-line">
                推荐生成于 {{ (matrix.built_at || '').slice(0, 16) }}
                <span v-if="matrix?.口径说明">｜{{ matrix.口径说明 }}</span>
              </div>
              <div v-if="matrix?.数据覆盖说明" class="coverage-note">{{ matrix.数据覆盖说明 }}</div>

              <el-empty
                v-if="!matrix?.batch_id && !matrixRefreshing"
                description="方向推荐尚未计算"
              >
                <el-button type="primary" @click="refreshMatrix">生成方向推荐</el-button>
              </el-empty>

              <template v-else-if="directions.length">
                <el-table :data="visibleDirections" size="small" stripe>
                  <el-table-column type="index" label="#" width="50" align="center" />
                  <el-table-column label="方向岗位" min-width="200">
                    <template #default="{ row }">
                      <div class="job-name">{{ row.职位名称 }}</div>
                      <div class="job-ind">{{ row.所属行业 || '行业未标注' }}</div>
                    </template>
                  </el-table-column>
                  <el-table-column label="推荐指数" width="160">
                    <template #default="{ row }">
                      <div class="score-cell">
                        <el-progress
                          class="score-bar"
                          :percentage="Math.round(row.score)"
                          :stroke-width="10"
                          :color="progressColorFn"
                          :show-text="false"
                        />
                        <span class="score-num" :style="{ color: progressColorFn(row.score) }">{{ row.score }}</span>
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column label="推荐等级" width="90" align="center">
                    <template #default="{ row }">
                      <el-tag size="small" :type="levelTag(row.等级)">{{ row.等级 || '-' }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="技能要求" min-width="220">
                    <template #default="{ row }">
                      <template v-if="!row.要求技能.length">
                        <el-tag size="small" type="info" effect="plain">未识别到明确技能要求</el-tag>
                      </template>
                      <template v-else-if="row.缺失技能.length">
                        <el-tag
                          v-for="s in row.缺失技能.slice(0, 5)"
                          :key="s"
                          size="small"
                          type="warning"
                          effect="plain"
                          class="miss-tag"
                        >{{ s }}</el-tag>
                        <el-tag v-if="row.缺失技能.length > 5" size="small" type="info" effect="plain">
                          +{{ row.缺失技能.length - 5 }}
                        </el-tag>
                      </template>
                      <span v-else class="all-hit">要求技能全部命中</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="操作" width="150" align="center" fixed="right">
                    <template #default="{ row }">
                      <el-button link type="primary" size="small" @click="goMatch(row)">去匹配</el-button>
                      <el-button
                        link
                        type="primary"
                        size="small"
                        :disabled="!row.缺失技能.length"
                        @click="openAddPlan(row)"
                      >加入计划</el-button>
                    </template>
                  </el-table-column>
                </el-table>
                <div v-if="directions.length > 8" class="expand-row">
                  <el-button link type="primary" size="small" @click="showAllDirections = !showAllDirections">
                    {{ showAllDirections ? '收起全部' : `展开全部 ${directions.length} 个方向` }}
                  </el-button>
                </div>
                <div class="tip">推荐指数为已校准代表岗的方向级估算，与单岗匹配总分口径不同；点击「去匹配」查看四维证据与最终得分；「加入计划」会把勾选的缺失技能写入成长计划。</div>
              </template>
              <el-empty
                v-else-if="matrix?.batch_id && !matrixRefreshing"
                description="当前学生尚未纳入方向推荐，请点击「更新方向推荐」"
              />
            </div>
          </template>
        </el-tab-pane>

        <!-- 市场需求（个人视角） -->
        <el-tab-pane label="市场需求" name="demand">
          <div v-loading="demandLoading">
            <template v-if="demand?.built_at">
              <div class="stats-line">
                覆盖 {{ demand.岗位总数 }} 个岗位 ｜ 数据更新于 {{ (demand.built_at || '').slice(0, 16) }}
                <span v-if="studentId && studentDetail">｜ 已按「我的技能」做高亮对比</span>
              </div>
              <el-row :gutter="20">
                <el-col :xs="24" :md="12">
                  <h4 class="sec-title">市场热门技能 Top 20</h4>
                  <div ref="skillChartEl" class="chart-box"></div>
                </el-col>
                <el-col :xs="24" :md="12">
                  <h4 class="sec-title">市场热门技能 vs 我已掌握</h4>
                  <el-table :data="skillCompareRows" size="small" max-height="420">
                    <el-table-column prop="技能" label="技能" min-width="130" show-overflow-tooltip />
                    <el-table-column prop="频次" label="需求频次" width="90" align="center" sortable />
                    <el-table-column label="我的状态" width="100" align="center">
                      <template #default="{ row }">
                        <el-tag :type="row.掌握 ? 'success' : 'warning'" size="small" effect="plain">
                          {{ row.掌握 ? '已掌握' : '待补齐' }}
                        </el-tag>
                      </template>
                    </el-table-column>
                  </el-table>
                  <div v-if="!studentId" class="tip">选择学生后可对比个人技能掌握情况</div>
                </el-col>
              </el-row>

              <h4 class="sec-title">
                行业岗位数 Top 15（含薪资上限均值）
                <span class="ind-note">{{ showAllIndustries ? '全行业样本' : '已过滤为计算机相关行业，可切换全行业' }}</span>
                <el-button link type="primary" size="small" class="ind-toggle" @click="showAllIndustries = !showAllIndustries">
                  {{ showAllIndustries ? '只看计算机相关行业' : '查看全行业' }}
                </el-button>
              </h4>
              <el-table :data="visibleIndustries" size="small" max-height="420">
                <el-table-column prop="行业" label="行业" min-width="140" show-overflow-tooltip />
                <el-table-column prop="岗位数" label="岗位数" width="90" align="center" sortable />
                <el-table-column label="薪资上限均值（K/月）" width="170" align="center">
                  <template #default="{ row }">{{ row.薪资上限均值 || '-' }}</template>
                </el-table-column>
              </el-table>
            </template>
            <el-empty v-else-if="!demandLoading" description="暂无市场需求数据，请稍后重试" />
          </div>
        </el-tab-pane>

        <!-- 岗位画像 -->
        <el-tab-pane label="岗位画像" name="jobs" lazy>
          <JobPortraits embedded />
        </el-tab-pane>

        <!-- 职业图谱 -->
        <el-tab-pane label="职业图谱" name="graph" lazy>
          <JobGraph embedded />
        </el-tab-pane>
      </el-tabs>

      <PortraitDrawer v-model="drawerVisible" :job-code="activeCode" />
    </el-card>

    <!-- 缺失技能加入成长计划对话框 -->
    <el-dialog v-model="planDialog.visible" title="加入成长计划" width="520px">
      <div class="dlg-job">{{ planDialog.row?.职位名称 }}</div>
      <div class="dlg-label">将以下缺失技能加入计划任务（可取消勾选）</div>
      <el-checkbox-group v-model="planDialog.selected" class="dlg-skills">
        <el-checkbox v-for="s in planDialog.row?.缺失技能 || []" :key="s" :value="s" :label="s" />
      </el-checkbox-group>
      <div class="dlg-label">每周可投入</div>
      <el-input-number v-model="planDialog.weeklyHours" :min="1" :max="40" style="width: 130px" />
      <span class="unit">小时</span>
      <div class="tip">将生成一份新的成长计划，任务的验收标准与预计投入由 AI 细化（约 10-20 秒）。</div>
      <template #footer>
        <el-button @click="planDialog.visible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="planDialog.loading"
          :disabled="!planDialog.selected.length"
          @click="confirmAddPlan"
        >生成计划</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import * as echarts from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

// 按需注册：仅市场需求柱状图所需图表与组件
echarts.use([BarChart, GridComponent, TooltipComponent, CanvasRenderer])
import { ElMessage } from 'element-plus'
import {
  createPlan,
  getDemand,
  getMatrix,
  getStudent,
  pollTask,
  precomputeMatrix,
} from '../api'
import JobPortraits from './JobPortraits.vue'
import JobGraph from './JobGraph.vue'
import PortraitDrawer from '../components/PortraitDrawer.vue'
import { currentStudentId, setCurrentStudent } from '../composables/useStudent'

const route = useRoute()
const router = useRouter()

const VALID_TABS = ['directions', 'demand', 'jobs', 'graph']
const activeTab = ref(VALID_TABS.includes(String(route.query.tab)) ? String(route.query.tab) : 'directions')

const studentId = currentStudentId
const studentDetail = ref(null)
const matrix = ref(null)
const matrixRefreshing = ref(false)
const matrixStage = ref('')
const matrixProgress = ref(0)
const showAllDirections = ref(false)

const demand = ref(null)
const demandLoading = ref(false)
const showAllIndustries = ref(false)
const skillChartEl = ref(null)
let skillChart = null

const drawerVisible = ref(false)
const activeCode = ref('')

const planDialog = reactive({ visible: false, row: null, selected: [], weeklyHours: 10, loading: false })

const progressColorFn = (v) => (v >= 80 ? '#67c23a' : v >= 60 ? '#e6a23c' : '#f56c6c')
const levelTag = (lv) =>
  /较高|优秀|A/.test(lv || '') ? 'success' : /中等|良好|B/.test(lv || '') ? 'warning' : 'info'
const matrixProgressText = computed(() =>
  matrixProgress.value > 0 ? `${matrixStage.value || '正在计算方向推荐'}（${matrixProgress.value}%）` : '正在计算方向推荐'
)

// 按当前学生判断 stale：一个学生更新画像只提示该学生，不波及其他学生
const matrixStale = computed(() => {
  const m = matrix.value
  if (!m || !studentId.value) return false
  if (Array.isArray(m.stale_students)) {
    return m.stale_students.some((id) => Number(id) === Number(studentId.value))
  }
  return !!m.stale
})

const directions = computed(() => {
  const m = matrix.value
  if (!m?.batch_id || !studentId.value) return []

  const idx = m.学生.findIndex((s) => Number(s.student_id) === Number(studentId.value))
  if (idx === -1) return []
  return m.岗位
    .map((j, k) => {
      const score = m.matrix[idx]?.[k]
      if (score == null) return null
      const detail = m.明细?.[`${studentId.value}|${j.job_code}`] || {}
      return {
        job_code: j.job_code,
        职位名称: j.职位名称,
        所属行业: j.所属行业,
        score: Math.round(score * 10) / 10,
        等级: detail.等级 || '',
        要求技能: detail.要求技能 || [],
        缺失技能: detail.缺失技能 || [],
      }
    })
    .filter(Boolean)
    .sort((a, b) => b.score - a.score)
})
const visibleDirections = computed(() =>
  showAllDirections.value ? directions.value : directions.value.slice(0, 8)
)

const mySkillNames = computed(() => {
  const skills = studentDetail.value?.profile?.专业技能 || []
  return skills.map((s) => String(s).split(/[：:]/)[0].trim().toLowerCase()).filter(Boolean)
})
const myProfileText = computed(() => {
  const p = studentDetail.value?.profile || {}
  return [
    ...(p.专业技能 || []),
    ...(p.项目经历 || []),
    ...(p.实习经历 || []),
    ...(p.证书清单 || []),
  ].join(' ').toLowerCase()
})
const ownsSkill = (skill) => {
  const s = String(skill || '').toLowerCase()
  if (!s) return false
  return mySkillNames.value.some((n) => n === s || n.includes(s) || s.includes(n)) || myProfileText.value.includes(s)
}
const skillCompareRows = computed(() =>
  (demand.value?.skills || []).slice(0, 20).map((it) => ({
    技能: it.技能,
    频次: it.频次,
    掌握: !!studentId.value && ownsSkill(it.技能),
  }))
)

const IT_INDUSTRY_HINTS = ['计算机', '软件', '互联网', 'IT', '信息技术', '企业服务', '电子商务', '物联网', '电子', '半导体', '通信', '人工智能', '数据', '游戏', '网络', '专业技术服务', '新媒体']
const visibleIndustries = computed(() => {
  const list = demand.value?.industries || []
  if (showAllIndustries.value) return list.slice(0, 15)
  return list.filter((it) => IT_INDUSTRY_HINTS.some((k) => String(it.行业 || '').includes(k))).slice(0, 15)
})

const loadStudent = async () => {
  if (!studentId.value) {
    studentDetail.value = null
    return
  }
  try {
    studentDetail.value = await getStudent(studentId.value)
  } catch {
    studentDetail.value = null
  }
}

const refreshMatrix = async (silent = false) => {
  if (matrixRefreshing.value) return
  matrixRefreshing.value = true
  matrixStage.value = ''
  matrixProgress.value = 0
  try {
    const { task_id } = await precomputeMatrix(50)
    await pollTask(task_id, (task) => {
      matrixStage.value = task?.stage || ''
      matrixProgress.value = Number(task?.progress || 0)
    })
    matrix.value = await getMatrix(50)
    if (!silent) ElMessage.success('方向推荐已更新')
  } catch {
    // 错误提示由拦截器统一弹出
  } finally {
    matrixRefreshing.value = false
  }
}

const loadDirections = async () => {
  if (!studentId.value) return
  await loadStudent()
  try {
    matrix.value = await getMatrix(50)
  } catch {
    matrix.value = null
  }
  const idx = matrix.value?.学生?.findIndex((s) => Number(s.student_id) === Number(studentId.value))
  // 未计算 / 当前学生结果已过期 / 当前学生尚未纳入：自动触发一次预计算
  if (!matrix.value?.batch_id || matrixStale.value || idx === -1) {
    await refreshMatrix(true)
  }
}

const renderSkillChart = () => {
  if (!skillChartEl.value || !demand.value?.skills?.length) return
  skillChart = skillChart || echarts.init(skillChartEl.value)
  const top = demand.value.skills.slice(0, 20).reverse()
  skillChart.setOption({
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    grid: { left: 96, right: 24, top: 8, bottom: 24 },
    xAxis: { type: 'value', name: 'JD 出现次数' },
    yAxis: { type: 'category', data: top.map((s) => s.技能) },
    series: [{ type: 'bar', data: top.map((s) => s.频次), itemStyle: { color: '#1f2329' }, barMaxWidth: 16 }],
  }, true)
}

const loadDemand = async () => {
  demandLoading.value = true
  try {
    demand.value = await getDemand()
    await nextTick()
    renderSkillChart()
  } finally {
    demandLoading.value = false
  }
}

const goMatch = (row) => {
  router.push({ path: '/match', query: { student_id: studentId.value, job_code: row.job_code } })
}

const openAddPlan = (row) => {
  planDialog.row = row
  planDialog.selected = [...(row.缺失技能 || [])]
  planDialog.weeklyHours = 10
  planDialog.loading = false
  planDialog.visible = true
}

const confirmAddPlan = async () => {
  if (!planDialog.row || !planDialog.selected.length) return
  planDialog.loading = true
  try {
    await createPlan({
      student_id: studentId.value,
      job_code: planDialog.row.job_code,
      weekly_hours: planDialog.weeklyHours,
      extra_skills: planDialog.selected,
    })
    planDialog.visible = false
    ElMessage.success('已生成成长计划')
    router.push({ path: '/plan', query: { student_id: studentId.value } })
  } finally {
    planDialog.loading = false
  }
}

const onResize = () => skillChart?.resize()

watch(activeTab, (tab) => {
  if (route.query.tab !== tab) {
    router.replace({ path: '/explore', query: { ...route.query, tab } })
  }
  if (tab === 'directions') loadDirections()
  if (tab === 'demand') {
    if (!demand.value) loadDemand()
    else nextTick(renderSkillChart)
  }
})

watch(() => route.query.tab, (tab) => {
  if (VALID_TABS.includes(String(tab)) && tab !== activeTab.value) activeTab.value = String(tab)
})

watch(currentStudentId, () => {
  showAllDirections.value = false
  if (activeTab.value === 'directions') loadDirections()
})

onMounted(async () => {
  // 兼容 /explore?student_id=N 深链
  if (route.query.student_id && Number(route.query.student_id) !== Number(currentStudentId.value)) {
    setCurrentStudent(Number(route.query.student_id))
  }
  if (activeTab.value === 'directions') await loadDirections()
  if (activeTab.value === 'demand') await loadDemand()
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  skillChart?.dispose()
  skillChart = null
})
</script>

<style scoped>
.card-head { display: flex; align-items: center; gap: 12px; }
.card-title { font-weight: 600; }
.header-note { font-size: 13px; color: var(--warm-text-muted); }
.dir-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; }
.dir-student { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; color: var(--warm-text); }
.metric { font-size: 13px; color: var(--warm-text-muted); }
.meta-line { font-size: 12px; color: var(--warm-text-muted); margin-bottom: 10px; }
.stale-alert { margin-bottom: 10px; }
.coverage-note { margin: -2px 0 10px; color: var(--warm-text-muted); font-size: 12px; line-height: 1.6; }
.job-name { color: var(--warm-text); font-weight: 500; }
.job-ind { font-size: 12px; color: var(--warm-text-muted); margin-top: 2px; }
.score-cell { display: flex; align-items: center; gap: 8px; }
.score-bar { flex: 1; min-width: 0; }
.score-num { width: 40px; text-align: right; font-weight: 600; font-size: 13px; }
.miss-tag { margin: 0 4px 4px 0; }
.all-hit { font-size: 12.5px; color: var(--warm-text-muted); }
.expand-row { text-align: center; margin-top: 6px; }
.stats-line { font-size: 13px; color: var(--warm-text-muted); margin-bottom: 10px; }
.sec-title { margin: 12px 0 8px; color: var(--warm-text); font-weight: 600; }
.chart-box { width: 100%; height: 420px; }
.ind-note { font-weight: normal; font-size: 12px; color: var(--warm-text-muted); margin-left: 8px; }
.ind-toggle { margin-left: 8px; }
.tip { margin-top: 8px; font-size: 12.5px; color: var(--warm-text-muted); line-height: 1.7; }
.empty-wrap { padding: 16px 0; }
.dlg-job { font-weight: 600; color: var(--warm-text); margin-bottom: 10px; }
.dlg-label { font-size: 13px; color: var(--warm-text-secondary); margin: 10px 0 6px; }
.dlg-skills { display: flex; flex-wrap: wrap; gap: 6px 14px; }
.unit { margin-left: 6px; color: var(--warm-text-muted); }
</style>
