<template>
  <div :class="{ 'page-sheet': !embedded }">
    <el-card :class="{ 'page-card': !embedded }" shadow="never">
      <template #header>
        <div class="card-head">
          <span>职业发展关系图谱</span>
          <div class="legend">
            <span class="legend-item"><span class="line promote"></span>晋升</span>
            <span class="legend-item"><span class="line lateral"></span>换岗</span>
          </div>
        </div>
      </template>
      <div v-loading="loading" class="chart-box">
        <div ref="chartRef" class="chart"></div>
        <el-empty v-if="!loading && !nodes.length" description="图谱数据为空" />
      </div>
      <div class="tip">点击节点查看岗位画像；深色节点为已人工校准方向，浅色为其他岗位</div>
    </el-card>

    <!-- 匹配-图谱联动（M4）：高亮目标岗位及其晋升/换岗路径 -->
    <el-card v-if="highlightName" :class="{ 'page-card': !embedded }" class="highlight-card" shadow="never">
      <template #header>
        <div class="card-head">
          <span>
            目标岗位：
            <b class="highlight-name">{{ highlightName }}</b>
            <el-tag size="small" type="primary" class="from-tag">来自人岗匹配</el-tag>
          </span>
          <el-button link @click="clearHighlight">清除高亮</el-button>
        </div>
      </template>
      <template v-if="relatedEdges.length">
        <!-- 与匹配联动：展示目标岗位的晋升/换岗路径并高亮 -->
        <div v-for="(e, i) in relatedEdges" :key="i" class="path-row">
          <el-tag :type="e.edge_type === '晋升' ? 'success' : 'warning'" size="small" class="path-type">
            {{ e.edge_type }}
          </el-tag>
          <span class="path-dir">{{ e.from_job === highlightName ? '→' : '←' }}</span>
          <span class="path-target">{{ e.from_job === highlightName ? e.to_job : e.from_job }}</span>
          <span class="path-note">{{ e.note || '' }}</span>
          <el-button link type="primary" size="small" @click="openPortraitByName(e.from_job === highlightName ? e.to_job : e.from_job)">
            查看画像
          </el-button>
        </div>
      </template>
      <el-empty v-else description="图谱中暂无该岗位的晋升/换岗路径，可浏览全图查看关联" :image-size="48" />
    </el-card>

    <PortraitDrawer v-model="drawerVisible" :job-code="activeCode" />
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref, nextTick, computed } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as echarts from 'echarts/core'
import { GraphChart } from 'echarts/charts'
import { LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { getGraph, listPortraits } from '../api'

// 按需注册：仅关系图谱所需图表与组件
echarts.use([GraphChart, LegendComponent, TooltipComponent, CanvasRenderer])
import PortraitDrawer from '../components/PortraitDrawer.vue'

defineProps({ embedded: { type: Boolean, default: false } })
const route = useRoute()
const chartRef = ref(null)
const loading = ref(false)
const nodes = ref([])
const edges = ref([])
let chart = null

const drawerVisible = ref(false)
const activeCode = ref('')

// 联动高亮（M4）：路由 query.job_name 指定目标岗位
const highlightName = ref(String(route.query.job_name || ''))

// 与目标岗位直接相连的边（晋升 + 换岗，含入边与出边）
const relatedEdges = computed(() =>
  edges.value.filter((e) => e.from_job === highlightName.value || e.to_job === highlightName.value)
)

const clearHighlight = () => {
  highlightName.value = ''
  if (chart) chart.setOption(buildOption({ nodes: nodes.value, edges: edges.value }))
}

const buildOption = (data) => {
  const isHighlight = (name) => name === highlightName.value
  const isRelated = (e) => isHighlight(e.source) || isHighlight(e.target)
  const nodeItems = data.nodes.map((n) => {
    const calibrated = !!n.calibrated
    const category = n.portrait_count > 0 ? (calibrated ? '已人工校准方向' : '其他岗位') : '暂无画像'
    // 用对数压缩节点尺寸：避免数百条画像的岗位把节点撑成巨大黑块、遮挡标签
    const baseSize = Math.min(28, 14 + Math.log2(1 + (n.portrait_count || 0)) * 2)
    return {
      id: n.name,
      name: n.name,
      category,
      populated: n.portrait_count > 0,
      calibrated,
      symbolSize: baseSize + (isHighlight(n.name) ? 8 : 0),
      portrait_count: n.portrait_count,
      lateral_degree: n.lateral_degree,
      // 联动高亮：目标岗位节点描边醒目色
      itemStyle: isHighlight(n.name)
        ? { borderColor: '#e6a23c', borderWidth: 4, shadowBlur: 14, shadowColor: 'rgba(230,162,60,0.55)' }
        : undefined,
      label: isHighlight(n.name)
        ? { show: true, position: 'bottom', color: '#e6a23c', fontSize: 13, fontWeight: 'bold', width: 96, overflow: 'truncate' }
        : undefined,
    }
  })
  const edgeItems = data.edges.map((e) => ({
    source: e.from_job,
    target: e.to_job,
    edge_type: e.edge_type,
    note: e.note || '',
    lineStyle: {
      color: e.edge_type === '晋升' ? '#1f2329' : '#98a0ad',
      width: isRelated(e) ? 3.5 : 1.6,
      type: e.edge_type === '晋升' ? 'solid' : 'dashed',
      curveness: 0.12,
      opacity: highlightName.value && !isRelated(e) ? 0.2 : 0.85,
    },
    // 边类型标签默认隐藏（26 节点 × 35 边会严重重叠），仅在匹配联动高亮相关边时显示
    label: {
      show: Boolean(highlightName.value) && isRelated(e),
      formatter: e.edge_type,
      fontSize: 10,
      color: e.edge_type === '晋升' ? '#1f2329' : '#8f9194',
      backgroundColor: '#ffffff',
      padding: [1, 3],
    },
  }))
  return {
    tooltip: {
      formatter: (p) => {
        if (p.dataType === 'edge') {
          return `${p.data.source}<br/>— ${p.data.edge_type} →<br/>${p.data.target}` +
            (p.data.note ? `<br/><span style="color:#909399">${p.data.note}</span>` : '')
        }
        const calib = p.data.calibrated ? '已人工校准方向' : '其他岗位'
        return `${p.data.name}<br/>${calib}<br/>画像数量：${p.data.portrait_count}<br/>换岗关联：${p.data.lateral_degree}`
      },
    },
    legend: [{ data: ['已人工校准方向', '其他岗位'], textStyle: { color: '#4e5969' } }],
    series: [
      {
        type: 'graph',
        layout: 'force',
        roam: true,
        draggable: true,
        force: { repulsion: 340, edgeLength: 120, gravity: 0.09 },
        categories: [
          { name: '已人工校准方向', itemStyle: { color: '#1f2329' } },
          { name: '其他岗位', itemStyle: { color: '#9aa7b8', opacity: 0.85 } },
        ],
        label: { show: true, position: 'bottom', color: '#1f2329', fontSize: 11, width: 84, overflow: 'truncate' },
        labelLayout: { hideOverlap: true },
        emphasis: { focus: 'adjacency', lineStyle: { width: 4 } },
        data: nodeItems,
        links: edgeItems,
      },
    ],
  }
}

const fetchGraph = async () => {
  loading.value = true
  try {
    const data = await getGraph()
    nodes.value = data.nodes
    edges.value = data.edges
    await nextTick()
    if (chartRef.value) {
      chart = echarts.init(chartRef.value)
      chart.setOption(buildOption(data))
      chart.on('click', onNodeClick)
    }
  } finally {
    loading.value = false
  }
}

const openPortraitByName = async (name) => {
  const res = await listPortraits({ keyword: name, page_size: 10 })
  const exact = res.items.find((it) => it.职位名称 === name) || res.items[0]
  if (!exact) {
    ElMessage.info(`「${name}」暂无画像`)
    return
  }
  activeCode.value = exact.job_code
  drawerVisible.value = true
}

const onNodeClick = async (params) => {
  if (params.dataType !== 'node') return
  await openPortraitByName(params.data.name)
}

const onResize = () => chart?.resize()

onMounted(() => {
  fetchGraph()
  window.addEventListener('resize', onResize)
})
onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  chart?.dispose()
  chart = null
})
</script>

<style scoped>
.card-head { display: flex; align-items: center; justify-content: space-between; font-weight: 600; }
.legend { display: flex; gap: 16px; font-weight: normal; color: var(--warm-text-muted); font-size: 13px; }
.legend-item { display: inline-flex; align-items: center; gap: 6px; }
.line { display: inline-block; width: 26px; height: 0; }
.line.promote { border-top: 2px solid #1f2329; }
.line.lateral { border-top: 2px dashed #8f9194; }
.chart-box { height: 560px; }
.chart { height: 100%; width: 100%; }
.tip { margin-top: 8px; font-size: 13px; color: var(--warm-text-muted); }
.highlight-card { border-color: rgba(230, 162, 60, 0.45); }
.highlight-name { color: #e6a23c; }
.from-tag { margin-left: 8px; }
.path-row { display: flex; align-items: center; gap: 10px; padding: 8px 4px; border-bottom: 1px solid var(--glass-border); }
.path-row:last-child { border-bottom: none; }
.path-dir { color: var(--warm-text-muted); }
.path-target { color: var(--warm-text); font-weight: 500; min-width: 140px; }
.path-note { flex: 1; color: var(--warm-text-muted); font-size: 13px; }
</style>
