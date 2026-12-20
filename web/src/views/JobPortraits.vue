<template>
  <div :class="{ 'page-sheet': !embedded }">
    <el-card :class="{ 'page-card': !embedded }" shadow="never">
      <div class="filters">
        <el-input
          v-model="keyword"
          placeholder="按职位名称搜索，如：Java"
          clearable
          style="width: 260px"
          @keyup.enter="search"
        />
        <el-input
          v-model="industry"
          placeholder="按所属行业过滤，如：互联网"
          clearable
          style="width: 240px"
          @keyup.enter="search"
        />
        <el-button type="primary" :loading="loading" @click="search">查询</el-button>
        <el-button @click="reset">重置</el-button>
        <span class="total-tip">共 {{ total }} 个岗位画像</span>
        <el-radio-group v-model="viewMode" size="small" class="view-toggle">
          <el-radio-button value="table"><el-icon><Grid /></el-icon>&nbsp;表格</el-radio-button>
          <el-radio-button value="card"><el-icon><Postcard /></el-icon>&nbsp;卡片</el-radio-button>
        </el-radio-group>
      </div>

      <div class="industry-chips">
        <span class="chips-label">热门行业</span>
        <el-check-tag
          v-for="ind in industries"
          :key="ind"
          :checked="industry === ind"
          @click="toggleIndustry(ind)"
        >{{ ind }}</el-check-tag>
      </div>

      <!-- 卡片视图 -->
      <div v-if="viewMode === 'card'" v-loading="loading" class="job-cards">
        <div v-for="it in items" :key="it.job_code" class="job-card" @click="openDetail(it.job_code)">
          <div class="job-card-head">
            <span class="job-name">{{ it.职位名称 }}</span>
            <el-tag :type="it.is_calibrated ? 'success' : 'info'" size="small">
              {{ it.is_calibrated ? '已人工校准' : '系统生成' }}
            </el-tag>
          </div>
          <div class="job-company">{{ it.公司全称 || '-' }}</div>
          <div class="job-salary">{{ it.薪资范围 || '薪资面议' }}</div>
          <div class="job-meta">
            <el-tag size="small" effect="plain">{{ it.所属行业 || '-' }}</el-tag>
            <el-tag size="small" effect="plain" type="info">{{ it.人员规模 || '-' }}</el-tag>
            <span class="job-addr">{{ it.工作地址 || '-' }}</span>
          </div>
        </div>
        <el-empty v-if="!loading && !items.length" description="暂无匹配的岗位画像" class="cards-empty" />
      </div>

      <!-- 表格视图 -->
      <el-table v-else v-loading="loading" :data="items" stripe>
        <el-table-column prop="职位名称" label="职位名称" min-width="180" show-overflow-tooltip :tooltip-options="{ teleported: true }" />
        <el-table-column prop="公司全称" label="公司" min-width="160" show-overflow-tooltip :tooltip-options="{ teleported: true }" />
        <el-table-column prop="薪资范围" label="薪资范围" width="140" />
        <el-table-column prop="工作地址" label="工作地址" width="120" show-overflow-tooltip :tooltip-options="{ teleported: true }" />
        <el-table-column prop="所属行业" label="所属行业" width="130" show-overflow-tooltip :tooltip-options="{ teleported: true }" />
        <el-table-column prop="人员规模" label="人员规模" width="110" />
        <el-table-column label="画像状态" width="110" align="center">
          <template #default="{ row }">
            <el-tag :type="row.is_calibrated ? 'success' : 'info'" size="small">
              {{ row.is_calibrated ? '已人工校准' : '系统生成' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="90" fixed="right" align="center">
          <template #default="{ row }">
            <el-button link type="primary" @click="openDetail(row.job_code)">查看画像</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :total="total"
        layout="prev, pager, next, total, sizes"
        :page-sizes="[10, 20, 50]"
        class="pager"
        @current-change="fetchList"
        @size-change="onSizeChange"
      />
    </el-card>

    <PortraitDrawer v-model="drawerVisible" :job-code="activeCode" />
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { listPortraits } from '../api'
import PortraitDrawer from '../components/PortraitDrawer.vue'

defineProps({ embedded: { type: Boolean, default: false } })
const route = useRoute()
const keyword = ref('')
const industry = ref('')
const page = ref(1)
const pageSize = ref(20)
const total = ref(0)
const items = ref([])
const loading = ref(false)

// 卡片/表格双视图 + 行业快捷筛选
const viewMode = ref('table')
const industries = ['互联网', '软件', '教育', '金融', '制造业', '通信', '游戏', '电商']
const toggleIndustry = (ind) => {
  industry.value = industry.value === ind ? '' : ind
  search()
}

const drawerVisible = ref(false)
const activeCode = ref('')

const fetchList = async () => {
  loading.value = true
  try {
    const data = await listPortraits({
      keyword: keyword.value,
      industry: industry.value,
      page: page.value,
      page_size: pageSize.value,
    })
    items.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

const search = () => {
  page.value = 1
  fetchList()
}
const reset = () => {
  keyword.value = ''
  industry.value = ''
  search()
}
const onSizeChange = () => {
  page.value = 1
  fetchList()
}
const openDetail = (code) => {
  activeCode.value = code
  drawerVisible.value = true
}

onMounted(async () => {
  await fetchList()
  // 支持从报告页"相似岗位引用"跳转：/jobs?job_code=xxx
  const code = route.query.job_code
  if (code) openDetail(String(code))
})
</script>

<style scoped>
.filters { display: flex; gap: 10px; align-items: center; margin-bottom: 12px; flex-wrap: wrap; }
.total-tip { font-size: 13px; color: var(--warm-text-muted); margin-left: auto; }
.view-toggle { flex-shrink: 0; }
.industry-chips { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 14px; }
.chips-label { font-size: 13px; color: var(--warm-text-muted); }
.pager { margin-top: 14px; justify-content: flex-end; }

/* 卡片视图 */
.job-cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 14px;
  min-height: 120px;
}
.job-card {
  background: #ffffff;
  border: 1px solid var(--glass-border);
  border-radius: 12px;
  padding: 14px 16px;
  cursor: pointer;
  transition: transform 0.12s ease, box-shadow 0.12s ease, border-color 0.12s ease;
}
.job-card:hover {
  transform: translateY(-3px);
  background: #ffffff;
  border-color: #b8bcc4;
  box-shadow: 0 6px 16px rgba(16, 24, 40, 0.1);
}
@media (prefers-reduced-motion: reduce) {
  .job-card:hover { transform: none; }
}
.job-card-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.job-name { font-weight: 600; color: var(--warm-text); font-size: 15px; }
.job-company { margin-top: 4px; font-size: 13px; color: var(--warm-text-muted); }
.job-salary { margin-top: 8px; font-size: 17px; font-weight: 700; color: var(--warm-accent); }
.job-meta { margin-top: 10px; display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
.job-meta .el-tag {
  max-width: 100%;
  height: auto;
  min-height: 20px;
  white-space: normal;
  word-break: break-all;
  line-height: 18px;
  padding: 2px 8px;
}
.job-addr { font-size: 13px; color: var(--warm-text-muted); }
.cards-empty { grid-column: 1 / -1; }
</style>
