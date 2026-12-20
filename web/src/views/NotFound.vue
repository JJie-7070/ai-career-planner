<template>
  <div class="page-sheet not-found">
    <el-result icon="warning" title="页面不存在" sub-title="访问的路径不存在或已被移动">
      <template #extra>
        <el-button type="primary" @click="goHome">返回工作台</el-button>
      </template>
    </el-result>
  </div>
</template>

<script setup>
import { useRouter } from 'vue-router'

const router = useRouter()
const goHome = () => router.replace('/workbench')
</script>

<style scoped>
.not-found { min-height: 420px; display: flex; align-items: center; justify-content: center; }
</style>
