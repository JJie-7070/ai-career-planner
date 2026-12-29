<template>
  <Teleport to="body">
    <transition name="guide-fade">
      <div
        v-if="enabled && !guideSuppressed && spotlight"
        class="guide-backdrop"
        aria-hidden="true"
        @click="dismissSpotlight"
      ></div>
    </transition>
  </Teleport>
  <div
    v-if="enabled && !guideSuppressed"
    class="guide-root"
    :class="{
      expanded,
      dragging,
      spotlight,
      'bubble-below': bubbleBelow,
      'bubble-align-right': bubbleAlignRight,
    }"
    :style="{ left: pos.x + 'px', top: pos.y + 'px' }"
  >
    <transition name="guide-fade">
      <div
        v-if="expanded"
        class="guide-bubble"
        role="complementary"
        aria-label="页面操作提示"
        @mouseenter="pauseTimer"
        @mouseleave="resumeTimer"
      >
        <div class="guide-head">
          <span class="guide-avatar" aria-hidden="true">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
              <rect x="4" y="7" width="16" height="12" rx="5" stroke="#1f2329" stroke-width="1.6" />
              <circle cx="9" cy="13" r="1.4" fill="#1f2329" />
              <circle cx="15" cy="13" r="1.4" fill="#1f2329" />
              <path d="M12 7V4" stroke="#1f2329" stroke-width="1.6" stroke-linecap="round" />
              <circle cx="12" cy="3.5" r="1.2" fill="#1f2329" />
              <path d="M9.5 16.2C10.5 17 13.5 17 14.5 16.2" stroke="#1f2329" stroke-width="1.4" stroke-linecap="round" />
            </svg>
          </span>
          <span class="guide-title">{{ guide.notice?.title || guide.title }}</span>
          <button class="guide-close" type="button" title="收起提示" aria-label="收起提示" @click="collapse">×</button>
        </div>
        <div v-if="guide.notice" class="guide-notice">
          <p class="guide-notice-msg">{{ guide.notice.message }}</p>
          <button
            v-if="guide.notice.action"
            type="button"
            class="guide-notice-action"
            @click="runNoticeAction"
          >{{ guide.notice.action.label }}</button>
        </div>
        <ul v-if="guide.tips.length" class="guide-tips" :class="{ 'has-notice': guide.notice }">
          <li v-for="(tip, i) in guide.tips" :key="i">{{ tip }}</li>
        </ul>
      </div>
    </transition>
    <button
      class="guide-launcher"
      type="button"
      title="页面操作提示（可拖动）"
      aria-label="页面操作提示（可拖动）"
      :aria-expanded="expanded"
      @pointerdown="onPointerDown"
      @click="onLauncherClick"
    >
      <svg width="26" height="26" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
        <rect x="4" y="7" width="16" height="12" rx="5" stroke="#1f2329" stroke-width="1.6" />
        <circle cx="9" cy="13" r="1.4" fill="#1f2329" />
        <circle cx="15" cy="13" r="1.4" fill="#1f2329" />
        <path d="M12 7V4" stroke="#1f2329" stroke-width="1.6" stroke-linecap="round" />
        <circle cx="12" cy="3.5" r="1.2" fill="#1f2329" />
        <path d="M9.5 16.2C10.5 17 13.5 17 14.5 16.2" stroke="#1f2329" stroke-width="1.4" stroke-linecap="round" />
      </svg>
    </button>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getGuideContent } from './guideContent'
import { openAuthDialog } from '../../composables/useAuth'
import {
  clearGuideNotice,
  guideNotice,
  hasAutoPrompted,
  markAutoPrompted,
  useGuideAssistant,
} from '../../composables/useGuideAssistant'

const POS_KEY = 'guide_assistant_pos'
const LAUNCHER_SIZE = 46
const EDGE_MARGIN = 8
const AUTO_COLLAPSE_MS = 10000

const route = useRoute()
const router = useRouter()
const { enabled, guideSuppressed } = useGuideAssistant()

const guide = computed(() => {
  const base = getGuideContent(route.name)
  return { ...base, notice: guideNotice.value }
})
const runNoticeAction = () => {
  const action = guideNotice.value?.action
  if (!action) return
  collapse()
  if (action.kind === 'login') {
    openAuthDialog('login', !!action.switching)
    return
  }
  if (action.to) router.push(action.to)
}
const expanded = ref(false)
// 首次进入页面时聚焦引导：页面模糊变暗，助手气泡与浮球保持高亮
const spotlight = ref(false)
const dragging = ref(false)
const pos = ref({ x: 0, y: 0 })
const viewport = ref({ w: 1280, h: 800 })
const userMoved = ref(false)
const suppressClick = ref(false)

let timerId = null
let timerStartedAt = 0
let timerRemaining = AUTO_COLLAPSE_MS
let dragOrigin = { x: 0, y: 0, px: 0, py: 0 }
let dragMoved = false

const clamp = (value, min, max) => Math.min(Math.max(value, min), Math.max(min, max))

const defaultPosition = () => {
  const w = window.innerWidth
  const h = window.innerHeight
  const margin = w <= 768 ? 16 : 24
  // 工作台输入栏在底部，默认放在输入栏右上方；其他页面默认右下角
  const bottomOffset = route.name === 'workbench' ? 104 : 24
  return {
    x: clamp(w - margin - LAUNCHER_SIZE, EDGE_MARGIN, w - LAUNCHER_SIZE - EDGE_MARGIN),
    y: clamp(h - bottomOffset - LAUNCHER_SIZE, EDGE_MARGIN, h - LAUNCHER_SIZE - EDGE_MARGIN),
  }
}

const readSavedPos = () => {
  try {
    const raw = localStorage.getItem(POS_KEY)
    if (!raw) return null
    const saved = JSON.parse(raw)
    if (typeof saved?.x !== 'number' || typeof saved?.y !== 'number') return null
    return { x: saved.x, y: saved.y }
  } catch {
    return null
  }
}

const savePos = () => {
  try {
    localStorage.setItem(POS_KEY, JSON.stringify(pos.value))
  } catch {
    // 存储不可用时仅本次拖动生效
  }
}

const applyDefaultPosition = () => {
  pos.value = defaultPosition()
}

const syncViewport = () => {
  viewport.value = { w: window.innerWidth, h: window.innerHeight }
  if (userMoved.value) {
    pos.value = {
      x: clamp(pos.value.x, EDGE_MARGIN, viewport.value.w - LAUNCHER_SIZE - EDGE_MARGIN),
      y: clamp(pos.value.y, EDGE_MARGIN, viewport.value.h - LAUNCHER_SIZE - EDGE_MARGIN),
    }
  } else {
    applyDefaultPosition()
  }
}

const bubbleBelow = computed(() => pos.value.y < 260)
const bubbleAlignRight = computed(() => pos.value.x + 300 > viewport.value.w - EDGE_MARGIN)

// ---------------- 展开/收起与自动收起 ----------------
const clearTimer = () => {
  if (timerId) {
    clearTimeout(timerId)
    timerId = null
  }
}

const scheduleCollapse = (delay) => {
  clearTimer()
  timerRemaining = delay
  timerStartedAt = Date.now()
  timerId = setTimeout(() => {
    timerId = null
    collapse()
  }, delay)
}

const expand = () => {
  if (!enabled.value) return
  expanded.value = true
  if (guideNotice.value) {
    // 页面级重要提示不自动收起，等用户关闭或离开页面
    clearTimer()
    timerRemaining = AUTO_COLLAPSE_MS
    return
  }
  scheduleCollapse(AUTO_COLLAPSE_MS)
}

const collapse = () => {
  expanded.value = false
  spotlight.value = false
  clearTimer()
  timerRemaining = AUTO_COLLAPSE_MS
}

const dismissSpotlight = () => {
  collapse()
}

const pauseTimer = () => {
  if (!timerId) return
  clearTimeout(timerId)
  timerId = null
  const elapsed = Date.now() - timerStartedAt
  timerRemaining = Math.max(800, timerRemaining - elapsed)
}

const resumeTimer = () => {
  if (!expanded.value || timerId || guideNotice.value) return
  scheduleCollapse(timerRemaining)
}

const tryAutoPrompt = (routeName) => {
  // 路由尚未解析时不触发，避免首屏加载时把兜底内容当成当前页提示
  if (!routeName) return
  const content = getGuideContent(routeName)
  if (!enabled.value || !content?.autoExpand) return
  if (hasAutoPrompted(routeName)) return
  markAutoPrompted(routeName)
  spotlight.value = true
  nextTick(() => expand())
}

// ---------------- 拖拽 ----------------
const onPointerMove = (e) => {
  const dx = e.clientX - dragOrigin.x
  const dy = e.clientY - dragOrigin.y
  if (!dragMoved && Math.abs(dx) + Math.abs(dy) > 4) dragMoved = true
  if (!dragMoved) return
  const w = viewport.value.w
  const h = viewport.value.h
  pos.value = {
    x: clamp(dragOrigin.px + dx, EDGE_MARGIN, w - LAUNCHER_SIZE - EDGE_MARGIN),
    y: clamp(dragOrigin.py + dy, EDGE_MARGIN, h - LAUNCHER_SIZE - EDGE_MARGIN),
  }
}

const endDrag = () => {
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', endDrag)
  window.removeEventListener('pointercancel', endDrag)
  dragging.value = false
  if (dragMoved) {
    userMoved.value = true
    savePos()
    suppressClick.value = true
    setTimeout(() => {
      suppressClick.value = false
    }, 60)
  }
}

const onPointerDown = (e) => {
  if (e.button !== undefined && e.button !== 0) return
  dragging.value = true
  dragMoved = false
  dragOrigin = { x: e.clientX, y: e.clientY, px: pos.value.x, py: pos.value.y }
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', endDrag)
  window.addEventListener('pointercancel', endDrag)
}

const onLauncherClick = () => {
  if (suppressClick.value) return
  if (expanded.value) collapse()
  else expand()
}

// ---------------- 路由与开关 ----------------
watch(
  () => route.name,
  (name, prev) => {
    if (prev && name !== prev) {
      clearGuideNotice()
      collapse()
    }
    if (!userMoved.value) applyDefaultPosition()
    tryAutoPrompt(name)
  },
  { immediate: true }
)

watch(guideNotice, (notice) => {
  if (!notice) return
  nextTick(() => expand())
})

watch(enabled, (value) => {
  if (!value) {
    collapse()
    return
  }
  if (guideNotice.value) {
    nextTick(() => expand())
    return
  }
  tryAutoPrompt(route.name)
})

watch(guideSuppressed, (value) => {
  if (value) collapse()
})

onMounted(() => {
  viewport.value = { w: window.innerWidth, h: window.innerHeight }
  const saved = readSavedPos()
  if (saved) {
    userMoved.value = true
    pos.value = {
      x: clamp(saved.x, EDGE_MARGIN, viewport.value.w - LAUNCHER_SIZE - EDGE_MARGIN),
      y: clamp(saved.y, EDGE_MARGIN, viewport.value.h - LAUNCHER_SIZE - EDGE_MARGIN),
    }
  } else {
    applyDefaultPosition()
  }
  window.addEventListener('resize', syncViewport)
})

onBeforeUnmount(() => {
  clearTimer()
  window.removeEventListener('resize', syncViewport)
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', endDrag)
  window.removeEventListener('pointercancel', endDrag)
})
</script>

<style scoped>
.guide-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1400;
  background: rgba(15, 23, 42, 0.34);
  backdrop-filter: blur(3px) saturate(0.9);
  -webkit-backdrop-filter: blur(3px) saturate(0.9);
}
.guide-root {
  position: fixed;
  z-index: 1500;
  width: 46px;
  height: 46px;
  pointer-events: none;
}
.guide-root.spotlight .guide-bubble {
  border-color: #1f2329;
  box-shadow:
    0 0 0 3px rgba(255, 255, 255, 0.95),
    0 0 0 6px rgba(31, 35, 41, 0.2),
    0 18px 48px rgba(16, 24, 40, 0.28);
}
.guide-root.spotlight .guide-launcher {
  border-color: #1f2329;
  box-shadow:
    0 0 0 3px rgba(255, 255, 255, 0.95),
    0 0 0 6px rgba(31, 35, 41, 0.2),
    0 10px 26px rgba(16, 24, 40, 0.26);
}
.guide-launcher {
  pointer-events: auto;
  width: 46px;
  height: 46px;
  border-radius: 50%;
  background: #fff;
  border: 1px solid #e5e7eb;
  box-shadow: 0 6px 18px rgba(16, 24, 40, 0.14);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: grab;
  padding: 0;
  touch-action: none;
  user-select: none;
  transition: box-shadow 0.12s ease;
}
.guide-launcher:hover {
  box-shadow: 0 8px 22px rgba(16, 24, 40, 0.18);
}
.guide-root.dragging .guide-launcher {
  cursor: grabbing;
  box-shadow: 0 10px 26px rgba(16, 24, 40, 0.22);
}
.guide-bubble {
  pointer-events: auto;
  position: absolute;
  bottom: 56px;
  right: 0;
  width: 300px;
  max-width: calc(100vw - 24px);
  background: #fff;
  border: 1px solid #e5e7eb;
  border-radius: 14px;
  box-shadow: 0 10px 30px rgba(16, 24, 40, 0.16);
  padding: 12px 14px 12px;
  box-sizing: border-box;
}
.guide-root.bubble-below .guide-bubble {
  bottom: auto;
  top: 56px;
}
.guide-root.bubble-align-right .guide-bubble {
  right: 0;
  left: auto;
}
.guide-root:not(.bubble-align-right) .guide-bubble {
  left: 0;
  right: auto;
}
.guide-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.guide-avatar {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: #f5f6f8;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.guide-title {
  font-size: 14px;
  font-weight: 600;
  color: #1f2329;
  flex: 1;
  min-width: 0;
}
.guide-close {
  border: none;
  background: transparent;
  color: #667085;
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 6px;
}
.guide-close:hover {
  background: #f5f6f8;
  color: #1f2329;
}
.guide-tips {
  margin: 0;
  padding: 0;
  list-style: none;
}
.guide-tips li {
  position: relative;
  padding-left: 12px;
  font-size: 14px;
  line-height: 1.7;
  color: #4e5969;
  margin-bottom: 4px;
}
.guide-tips li:last-child {
  margin-bottom: 0;
}
.guide-notice {
  margin-bottom: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #fff7e6;
  border: 1px solid #ffe0a3;
}
.guide-notice-msg {
  margin: 0;
  font-size: 14px;
  line-height: 1.7;
  color: #7a4a00;
  font-weight: 500;
}
.guide-notice-action {
  margin-top: 8px;
  padding: 5px 12px;
  border: none;
  border-radius: 999px;
  background: #1f2329;
  color: #fff;
  font-size: 13px;
  line-height: 1.5;
  cursor: pointer;
  transition: background 0.12s ease;
}
.guide-notice-action:hover { background: #303640; }
.guide-tips.has-notice {
  padding-top: 8px;
  border-top: 1px solid #eef0f3;
}
.guide-tips li::before {
  content: "";
  position: absolute;
  left: 0;
  top: 8px;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #9aa1ab;
}
.guide-fade-enter-active,
.guide-fade-leave-active {
  transition: opacity 0.15s ease, transform 0.15s ease;
}
.guide-fade-enter-from,
.guide-fade-leave-to {
  opacity: 0;
  transform: translateY(4px);
}
@media (prefers-reduced-motion: reduce) {
  .guide-fade-enter-active,
  .guide-fade-leave-active,
  .guide-launcher {
    transition: none;
  }
}
</style>
