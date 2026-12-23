<template>
  <div ref="chartRef" class="radar-chart" :style="{ height: height + 'px' }"></div>
</template>

<script setup>
// 公共雷达图组件：浅色中性主题，自动响应数据与窗口尺寸变化
import { onMounted, onBeforeUnmount, ref, watch, nextTick } from 'vue'
import * as echarts from 'echarts/core'
import { RadarChart as EChartsRadarChart } from 'echarts/charts'
import { LegendComponent, RadarComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

// 按需注册：仅雷达图所需图表与组件
echarts.use([EChartsRadarChart, LegendComponent, RadarComponent, CanvasRenderer])

const props = defineProps({
  indicators: { type: Array, required: true }, // [{ name, max }]
  series: { type: Array, required: true }, // [{ name, value: [...] }]
  height: { type: Number, default: 260 },
  radius: { type: String, default: '' }, // 可选：容器较窄时传更小半径，避免轴标签被裁切
})

const chartRef = ref(null)
let chart = null

const buildOption = () => {
  // 多系列调色板（一期B 对比）：首色近黑，其余低饱和灰彩，浅色底下可区分
  const PALETTE = ['#1f2329', '#5c7a99', '#6e8f6e', '#b08968', '#8b7aa8']
  const seriesData = props.series.map((s, i) => ({
    ...s,
    lineStyle: { color: PALETTE[i % PALETTE.length], width: 2.5 },
    itemStyle: { color: PALETTE[i % PALETTE.length] },
    areaStyle: { color: PALETTE[i % PALETTE.length] + '38', opacity: i === 0 ? 1 : 0.5 },
    symbolSize: 5,
  }))
  return {
    legend: props.series.length > 1
      ? {
          data: props.series.map((s) => s.name),
          bottom: 0,
          textStyle: { color: '#4e5969', fontSize: 12 },
          itemWidth: 14,
        }
      : undefined,
    radar: {
      indicator: props.indicators,
      radius: props.radius || (props.series.length > 1 ? '58%' : '68%'),
      center: props.series.length > 1 ? ['50%', '46%'] : ['50%', '50%'],
      axisName: { color: '#4e5969', fontSize: 12 },
      splitArea: {
        areaStyle: { color: ['#fafbfc', '#ffffff'] },
      },
      splitLine: { lineStyle: { color: '#e5e7eb' } },
      axisLine: { lineStyle: { color: '#e5e7eb' } },
    },
    series: [{ type: 'radar', data: seriesData }],
  }
}

const render = () => {
  if (!chart) return
  // 空数据阶段（如详情页 loading 中）清空画布，避免 echarts 内部崩溃
  if (!props.indicators.length || !props.series.length) {
    chart.clear()
    return
  }
  chart.setOption(buildOption(), true)
}

const onResize = () => chart?.resize()

onMounted(async () => {
  await nextTick()
  if (!chartRef.value) return
  chart = echarts.init(chartRef.value)
  render()
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  chart?.dispose()
  chart = null
})

watch(() => [props.indicators, props.series], render, { deep: true })
</script>

<style scoped>
.radar-chart {
  width: 100%;
}
</style>
