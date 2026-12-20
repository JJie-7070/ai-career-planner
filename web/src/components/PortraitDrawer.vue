<template>
  <el-drawer v-model="visible" :title="headerTitle" size="560px">
    <div v-loading="loading" style="min-height: 200px">
      <template v-if="detail">
        <el-descriptions :column="2" border>
          <el-descriptions-item label="职位名称">{{ detail.职位名称 }}</el-descriptions-item>
          <el-descriptions-item label="公司全称">{{ detail.公司全称 || '-' }}</el-descriptions-item>
          <el-descriptions-item label="薪资范围">{{ detail.薪资范围 || '-' }}</el-descriptions-item>
          <el-descriptions-item label="工作地址">{{ detail.工作地址 || '-' }}</el-descriptions-item>
          <el-descriptions-item label="所属行业">{{ detail.所属行业 || '-' }}</el-descriptions-item>
          <el-descriptions-item label="人员规模">{{ detail.人员规模 || '-' }}</el-descriptions-item>
        </el-descriptions>

        <div class="calib-row">
          <el-tag :type="detail.is_calibrated ? 'success' : 'info'">
            {{ detail.is_calibrated ? (softFilled === 5 ? '已人工校准' : '技能与证书已人工校准 · 软能力待补') : '系统自动生成' }}
          </el-tag>
          <span v-if="detail.is_calibrated" class="calib-note">
            软能力维度有明确岗位依据 {{ softFilled }}/5；岗位描述未说明的维度未作加减分
          </span>
        </div>

        <h4 class="sec-title">专业技能要求</h4>
        <div class="tags">
          <el-tag v-for="s in portrait.专业技能 || []" :key="s" type="primary" effect="plain">{{ s }}</el-tag>
          <el-empty v-if="!portrait.专业技能?.length" description="无" :image-size="36" />
        </div>

        <h4 class="sec-title">证书要求</h4>
        <div class="tags">
          <el-tag v-for="c in portrait.证书要求 || []" :key="c" type="success" effect="plain">{{ c }}</el-tag>
          <el-empty v-if="!portrait.证书要求?.length" description="无" :image-size="36" />
        </div>

        <h4 class="sec-title">能力要求</h4>
        <el-descriptions :column="1" border>
          <el-descriptions-item
            v-for="[name, text] in abilities"
            :key="name"
            :label="name"
          >{{ text }}</el-descriptions-item>
        </el-descriptions>

        <el-collapse v-if="portrait.画像依据?.length" class="mt">
          <el-collapse-item title="画像依据（岗位描述原文）">
            <div v-for="(t, i) in portrait.画像依据" :key="i" class="evidence-row">「{{ t }}」</div>
          </el-collapse-item>
        </el-collapse>
        <el-collapse v-if="detail.职位描述" class="mt">
          <el-collapse-item title="JD 原文">
            <div class="jd-text">{{ detail.职位描述 }}</div>
          </el-collapse-item>
        </el-collapse>
      </template>
    </div>
  </el-drawer>
</template>

<script setup>
import { ref, computed, watch } from 'vue'
import { getPortrait } from '../api'

const props = defineProps({ jobCode: { type: String, default: '' } })
const visible = defineModel({ type: Boolean, default: false })

const loading = ref(false)
const detail = ref(null)

const portrait = computed(() => detail.value?.portrait || {})
const headerTitle = computed(() => detail.value?.职位名称 || props.jobCode)
const SOFT_DIMS = ['创新能力', '学习能力', '抗压能力', '沟通能力', '实习能力']
const abilities = computed(() =>
  SOFT_DIMS.map((k) => [k, portrait.value[k]]).filter(([, text]) => text)
)
// 校准口径诚实化：JD 未明确说明的软能力维度不视作已校准，避免「已人工校准」被误解为五维齐全
const softFilled = computed(
  () => SOFT_DIMS.filter((k) => portrait.value[k] && !String(portrait.value[k]).includes('未明确')).length
)

watch(
  [visible, () => props.jobCode],
  async ([v, code]) => {
    if (v && code) {
      loading.value = true
      detail.value = null
      try {
        detail.value = await getPortrait(code)
      } finally {
        loading.value = false
      }
    }
  }
)
</script>

<style scoped>
.calib-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-top: 12px; }
.calib-note { font-size: 12px; color: var(--warm-text-muted); }
.sec-title { margin: 16px 0 8px; color: var(--warm-text); font-weight: 600; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.mt { margin-top: 12px; }
.evidence-row { color: var(--warm-text-secondary); line-height: 1.8; }
.jd-text { white-space: pre-wrap; color: var(--warm-text-secondary); line-height: 1.8; font-size: 13px; }
</style>
