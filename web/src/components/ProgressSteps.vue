<template>
  <div class="progress-steps">
    <el-steps :active="active" align-center process-status="process">
      <el-step v-for="(s, i) in steps" :key="s" :title="s" />
    </el-steps>
    <div class="progress-foot">
      <el-icon class="spin"><Loading /></el-icon>
      <span>已用时 {{ elapsed }} 秒</span>
      <span v-if="tip" class="progress-tip">{{ tip }}</span>
    </div>
  </div>
</template>

<script setup>
// 长耗时操作的阶段进度提示（前端估算步进）
defineProps({
  steps: { type: Array, required: true },
  active: { type: Number, default: 0 },
  elapsed: { type: Number, default: 0 },
  tip: { type: String, default: '' },
})
</script>

<style scoped>
.progress-steps {
  padding: 16px 8px 10px;
}
.progress-foot {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin-top: 10px;
  color: var(--warm-text-secondary);
  font-size: 13px;
}
.progress-tip {
  color: var(--warm-text-muted);
  font-size: 12px;
}
.spin {
  animation: rotating 1.2s linear infinite;
  color: var(--el-color-primary);
}
@keyframes rotating {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
