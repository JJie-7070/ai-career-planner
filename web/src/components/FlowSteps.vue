<template>
  <div class="flow-steps">
    <el-steps align-center>
      <el-step
        v-for="s in steps"
        :key="s.name"
        :title="s.title"
        :description="s.desc"
        :status="statusOf(s)"
        class="flow-step clickable"
        :class="{ current: isCurrent(s) }"
        @click="go(s)"
      />
    </el-steps>
  </div>
</template>

<script setup>
// 核心链路步骤条（仅保留 3 个有真实完成态的节点）：状态以后端事实为准，不依赖 sessionStorage
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { getStudentProgress } from '../api'
import { flow } from '../composables/useFlow'
import { currentStudentId } from '../composables/useStudent'

const route = useRoute()
const router = useRouter()

const steps = [
  { name: 'student', path: '/student', title: '我的画像', desc: '上传/更新画像' },
  { name: 'match', path: '/match', title: '人岗匹配', desc: '四方面评分与依据', need: '我的画像' },
  // 人岗匹配已并入生涯报告同一页面（匹配结果是报告第一章），步骤条保留三节点
  { name: 'reports', path: '/match', title: '生涯报告', desc: '匹配结果与行动计划', need: '人岗匹配' },
]

const progress = ref({ has_profile: false, has_match: false, has_report: false })
let seq = 0

const loadProgress = async () => {
  const sid = Number(currentStudentId.value || 0)
  const my = ++seq
  if (!sid) {
    progress.value = { has_profile: false, has_match: false, has_report: false }
    return
  }
  try {
    const data = await getStudentProgress(sid)
    if (my !== seq) return
    progress.value = {
      has_profile: !!data.has_profile,
      has_match: !!data.has_match,
      has_report: !!data.has_report,
    }
  } catch {
    if (my === seq) progress.value = { has_profile: false, has_match: false, has_report: false }
  }
}

const studentDone = computed(() => !!progress.value.has_profile)
const matchDone = computed(() => studentDone.value && !!progress.value.has_match)
const reportDone = computed(() => matchDone.value && !!progress.value.has_report)

const prereqOk = (s) => {
  if (s.name === 'match') return studentDone.value
  if (s.name === 'reports') return matchDone.value
  return true
}

const isCurrent = (s) => {
  // 统一生涯报告页同时承载“匹配结果 + 生涯规划”：未生成报告时高亮匹配节点，已生成后高亮报告节点
  if (s.name === 'reports') return route.name === 'match' && reportDone.value
  if (s.name === 'match') return route.name === 'match' && !reportDone.value
  return route.name === s.name
}

const statusOf = (s) => {
  const done = s.name === 'student' ? studentDone.value : s.name === 'match' ? matchDone.value : reportDone.value
  if (done) return 'success'
  return isCurrent(s) ? 'process' : 'wait'
}

const go = (s) => {
  if (isCurrent(s)) return
  if (!prereqOk(s)) {
    ElMessage.warning(`请先完成：${s.need}`)
    return
  }
  router.push(s.path)
}

// 学生切换 / 页面切换 / 匹配与报告生成后重新取事实状态
watch(
  [
    () => currentStudentId.value,
    () => route.name,
    () => flow.match_done,
    () => flow.report_done,
    () => flow.student_id,
  ],
  loadProgress
)
onMounted(loadProgress)
</script>

<style scoped>
.flow-steps {
  /* 纵向 flex 容器内禁止收缩：内容高度由步骤内容决定，滚动交给下方主内容区 */
  flex: 0 0 auto;
  position: relative;
  z-index: 1;
  /* 不单独成卡：直接落在页面浅灰底色上，去掉背景、边框与阴影，避免与主内容割裂 */
  padding: 4px 8px 2px;
  background: transparent;
  border: none;
  box-shadow: none;
  border-radius: 0;
  margin: 8px 16px 0;
  overflow-x: auto;
}
.flow-step :deep(.el-step__title) {
  font-size: 13px;
  white-space: nowrap;
}
.flow-step :deep(.el-step__description) {
  font-size: 12px;
}
.flow-step.clickable {
  cursor: pointer;
}
.flow-step.clickable:hover :deep(.el-step__title) {
  color: var(--el-color-primary);
}
.flow-step.current :deep(.el-step__title) {
  font-weight: 600;
}
/* 窄屏（平板/小窗）：隐藏两行描述，只保留步骤标题，避免标题被截断 */
@media (max-width: 1100px) {
  .flow-steps { padding: 4px 8px 2px; margin: 6px 12px 0; }
  .flow-step :deep(.el-step__description) { display: none; }
  .flow-step :deep(.el-step__title) { font-size: 12px; }
}
</style>
