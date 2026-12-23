<template>
  <div class="flow-steps">
    <el-steps align-center>
      <el-step
        v-for="s in steps"
        :key="s.path"
        :title="s.title"
        :description="s.desc"
        :status="statusOf(s)"
        class="flow-step clickable"
        :class="{ current: route.name === s.name }"
        @click="go(s)"
      />
    </el-steps>
  </div>
</template>

<script setup>
// 流程步骤条（7 项菜单主链路）：状态由真实完成情况驱动，未完成前置项提示并留在本页
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { flow } from '../composables/useFlow'

const route = useRoute()
const router = useRouter()

const steps = [
  { name: 'student', path: '/student', title: '我的画像', desc: '上传/更新画像' },
  { name: 'explore', path: '/explore', title: '探方向', desc: '方向推荐与市场需求' },
  { name: 'match', path: '/match', title: '人岗匹配', desc: '四方面评分与依据', need: '学生画像' },
  { name: 'reports', path: '/reports', title: '生涯报告', desc: '目标路径与行动计划', need: '学生画像 + 人岗匹配' },
  { name: 'prep', path: '/prep', title: '求职准备', desc: '简历优化与模拟面试' },
  { name: 'plan', path: '/plan', title: '成长计划', desc: '补技能与复测' },
]

const studentDone = computed(() => !!flow.student_id)
const matchDone = computed(() => studentDone.value && !!flow.match_done)

const prereqOk = (s) => {
  if (s.name === 'match') return studentDone.value
  if (s.name === 'reports') return studentDone.value && matchDone.value
  return true
}

const statusOf = (s) => {
  const isCurrent = route.name === s.name
  if (s.name === 'student') {
    return studentDone.value ? 'success' : isCurrent ? 'process' : 'wait'
  }
  if (s.name === 'match') {
    if (isCurrent && !studentDone.value) return 'error'
    if (matchDone.value) return 'success'
    return isCurrent ? 'process' : 'wait'
  }
  if (s.name === 'reports') {
    if (isCurrent && !(studentDone.value && matchDone.value)) return 'error'
    if (flow.report_done) return 'success'
    return isCurrent ? 'process' : 'wait'
  }
  return isCurrent ? 'process' : 'wait'
}

const go = (s) => {
  if (route.name === s.name) return
  if (!prereqOk(s)) {
    ElMessage.warning(`请先完成前置项：${s.need}`)
    return
  }
  router.push(s.path)
}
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
