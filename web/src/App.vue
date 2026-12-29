<template>
  <div class="app-root">
    <header class="topbar">
      <div class="logo">
        <el-icon :size="22" color="#1f2329"><Compass /></el-icon>
        <span>职业规划智能体</span>
      </div>
      <div class="auth-box">
        <el-dropdown
          v-if="authState.user"
          trigger="click"
          placement="bottom-end"
          @command="onAuthCommand"
        >
          <button type="button" class="account-trigger" :title="`当前账号：${authState.user.username}`">
            <span class="auth-avatar" aria-hidden="true">{{ authState.user.username.slice(0, 1) }}</span>
            <span class="auth-user">{{ authState.user.username }}</span>
            <el-icon class="account-caret"><ArrowDown /></el-icon>
          </button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="switch" :icon="'Switch'">切换账号</el-dropdown-item>
              <el-dropdown-item command="logout" :icon="'SwitchButton'" divided>退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button v-else size="small" plain type="primary" @click="openAuth('login')">登录 / 注册</el-button>
      </div>
    </header>
    <el-container class="layout">
      <el-aside width="220px" class="aside">
        <el-menu router :default-active="$route.path" class="menu">
          <el-menu-item index="/workbench" title="工作台">
            <el-icon><Odometer /></el-icon><span>工作台</span>
          </el-menu-item>
          <el-menu-item index="/student" title="我的画像">
            <el-icon><User /></el-icon><span>我的画像</span>
          </el-menu-item>
          <el-menu-item index="/explore" title="探方向">
            <el-icon><TrendCharts /></el-icon><span>探方向</span>
          </el-menu-item>
          <el-menu-item index="/match" title="生涯报告">
            <el-icon><Document /></el-icon><span>生涯报告</span>
          </el-menu-item>
          <el-menu-item index="/prep" title="求职准备">
            <el-icon><ChatDotRound /></el-icon><span>求职准备</span>
          </el-menu-item>
          <el-menu-item index="/plan" title="成长计划">
            <el-icon><Calendar /></el-icon><span>成长计划</span>
          </el-menu-item>
        </el-menu>

        <!-- 历史会话（全局常驻，绑定当前学生；点击跳回工作台恢复会话） -->
        <div v-if="currentStudentId" class="hist">
          <div class="hist-head">
            <span class="hist-title">历史会话</span>
            <el-button link type="primary" size="small" @click="onNewSession">+ 新会话</el-button>
          </div>
          <el-input
            v-model="histQuery"
            size="small"
            placeholder="搜索会话"
            clearable
            class="hist-search"
          />
          <div class="hist-list">
            <template v-for="g in sessionGroups" :key="g.key">
              <div class="hist-group">{{ g.key }}</div>
              <div
                v-for="s in g.items"
                :key="s.id"
                class="hist-item"
                :class="{ active: s.id === activeSessionId }"
                @click="onOpenSession(s)"
              >
                <span class="hist-name">{{ formatSessionTitle(s.title) }}</span>
                <span class="hist-meta">
                  <span v-if="s.status && s.status !== 'done'" class="hist-status" :class="s.status">
                    {{ statusLabel(s.status) }}
                  </span>
                  {{ formatSessionTime(s.last_active_at) }}
                </span>
                <el-button class="hist-del" link size="small" title="删除会话" @click.stop="onDeleteSession(s)">
                  <el-icon><Delete /></el-icon>
                </el-button>
              </div>
            </template>
            <div v-if="!filteredSessions.length" class="hist-empty">
              {{ histQuery ? '无匹配会话' : '发送消息后建立会话' }}
            </div>
          </div>
        </div>

        <div class="side-guide">
          <span class="side-guide-label">助手提示</span>
          <el-switch
            :model-value="guideEnabled"
            size="small"
            aria-label="助手提示开关"
            @change="setGuideEnabled"
          />
        </div>
      </el-aside>

      <el-container class="main-wrap" direction="vertical">
        <el-main class="main" :class="{ 'main-flush': route.path === '/workbench' }">
          <router-view v-slot="{ Component }">
            <transition name="page-fade" mode="out-in">
              <component :is="Component" />
            </transition>
          </router-view>
        </el-main>
      </el-container>
    </el-container>

    <GuideAssistant />

    <!-- 最小用户体系：登录/注册（登录后创建的档案仅自己可见） -->
    <el-dialog v-model="authDialog" :title="authDialogTitle" width="380px" append-to-body>
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="用户名">
          <el-input v-model="authForm.username" maxlength="32" placeholder="3-32 位字母、数字、下划线或中文" />
        </el-form-item>
        <el-form-item label="密码">
          <el-input
            v-model="authForm.password"
            type="password"
            show-password
            maxlength="128"
            placeholder="至少 6 位"
            @keyup.enter="submitAuth"
          />
        </el-form-item>
      </el-form>
      <div class="auth-hint">登录后新创建的画像档案仅当前账号可见。</div>
      <template #footer>
        <div class="auth-foot">
          <el-button link type="primary" @click="authMode = authMode === 'login' ? 'register' : 'login'">
            {{ authMode === 'login' ? '没有账号？去注册' : '已有账号？去登录' }}
          </el-button>
          <span class="auth-foot-right">
            <el-button @click="authDialog = false">取消</el-button>
            <el-button type="primary" :loading="authLoading" @click="submitAuth">
              {{ authMode === 'login' ? '登录' : '注册并登录' }}
            </el-button>
          </span>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
// 历史会话区（工作台第二批改造）：全局常驻在主菜单下方，绑定当前学生。
// 列表数据走 /api/agent/sessions；切换/新建通过 sessionAction 指令交给
// AgentPanel 消费（中断进行中的 SSE 流），本组件不直接操作对话内容。
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import GuideAssistant from './components/guide/GuideAssistant.vue'
import { agentDeleteSession, agentSessions, authLogin, authMe, authRegister, listStudents } from './api'
import { authDialogState, authState, clearAuth, setAuth } from './composables/useAuth'
import { useGuideAssistant } from './composables/useGuideAssistant'
import { currentStudentId, reconcileStudentList } from './composables/useStudent'
import {
  activeSessionId,
  requestSessionAction,
  sessionAction,
  sessionsVersion,
  touchSessions,
} from './composables/useAgentSession'

const route = useRoute()
const router = useRouter()
const { enabled: guideEnabled, setGuideEnabled } = useGuideAssistant()

const sessions = ref([])
const histQuery = ref('')

const statusLabel = (s) => ({ awaiting_confirm: '待确认', running: '进行中', error: '失败' }[s] || '')
const pad2 = (n) => String(n).padStart(2, '0')
const parseTime = (t) => {
  const d = new Date(String(t || '').replace(' ', 'T'))
  return Number.isNaN(d.getTime()) ? null : d
}
// 面向学生的会话标题：去除内部岗位编码等无意义字符
const formatSessionTitle = (t) =>
  String(t || '')
    .replace(/职位编码\s*/g, '')
    .replace(/CC[A-Z0-9]{8,}/g, '')
    .replace(/\s+/g, ' ')
    .trim() || '新对话'
// 列表只展示相对/简洁时间，不展示消息条数等内部元数据
const formatSessionTime = (t) => {
  const d = parseTime(t)
  if (!d) return ''
  const now = new Date()
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
  if (d.toDateString() === now.toDateString()) return `今天 ${hm}`
  const date = `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`
  return d.getFullYear() === now.getFullYear() ? date : `${d.getFullYear()}-${date}`
}
const filteredSessions = computed(() => {
  const q = histQuery.value.trim().toLowerCase()
  if (!q) return sessions.value
  return sessions.value.filter((s) => formatSessionTitle(s.title).toLowerCase().includes(q))
})
const dayKey = (t) => {
  const d = parseTime(t)
  if (!d) return '更早'
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const diff = startOfToday - new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  if (diff === 0) return '今天'
  if (diff === 86400000) return '昨天'
  return '更早'
}
const sessionGroups = computed(() => {
  const groups = new Map()
  for (const s of filteredSessions.value) {
    const key = dayKey(s.last_active_at)
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(s)
  }
  return ['今天', '昨天', '更早']
    .filter((key) => groups.has(key))
    .map((key) => ({ key, items: groups.get(key) }))
})

const studentsReady = ref(false)
const loadSessions = async () => {
  if (!studentsReady.value) return
  if (!currentStudentId.value) {
    sessions.value = []
    return
  }
  try {
    const data = await agentSessions(currentStudentId.value)
    sessions.value = data.items || []
  } catch {
    sessions.value = []
  }
}

// 启动先校验登录令牌，再用学生列表校验本地当前学生，避免“界面已登录但后端按匿名处理”
onMounted(async () => {
  if (authState.token) {
    try {
      const me = await authMe()
      authState.user = { id: me.id, username: me.username }
    } catch {
      clearAuth()
    }
  }
  try {
    const data = await listStudents()
    reconcileStudentList(data.items || [])
  } catch {
    // 接口异常时保持现有状态，不误清当前学生
  } finally {
    studentsReady.value = true
  }
})

watch([currentStudentId, sessionsVersion, studentsReady], loadSessions)

const onOpenSession = (s) => {
  requestSessionAction('switch', s.id)
  if (route.path !== '/workbench') router.push('/workbench')
}

const onNewSession = () => {
  requestSessionAction('new')
  if (route.path !== '/workbench') router.push('/workbench')
}

// ---- 最小用户体系：登录/注册（弹窗状态全局共享，便于助手提示统一唤起） ----
const authDialog = computed({
  get: () => authDialogState.open,
  set: (value) => {
    authDialogState.open = !!value
  },
})
const authMode = computed({
  get: () => authDialogState.mode,
  set: (value) => {
    authDialogState.mode = value
  },
})
const authSwitching = computed(() => authDialogState.switching)
const authLoading = ref(false)
const authForm = reactive({ username: '', password: '' })
const authDialogTitle = computed(() => {
  if (authSwitching.value && authMode.value === 'login') return '切换账号'
  return authMode.value === 'login' ? '登录' : '注册'
})

const openAuth = (mode, switching = false) => {
  authDialogState.mode = mode || 'login'
  authDialogState.switching = !!switching
  authForm.username = ''
  authForm.password = ''
  authDialogState.open = true
}

const onAuthCommand = (command) => {
  if (command === 'switch') openAuth('login', true)
  else if (command === 'logout') logout()
}

const submitAuth = async () => {
  if (authLoading.value) return
  const username = authForm.username.trim()
  const password = authForm.password
  if (!username || !password) {
    ElMessage.warning('请输入用户名和密码')
    return
  }
  authLoading.value = true
  try {
    const payload = { username, password }
    const res = authMode.value === 'login' ? await authLogin(payload) : await authRegister(payload)
    setAuth(res)
    authDialog.value = false
    ElMessage.success(
      authSwitching.value ? '已切换账号' : (authMode.value === 'login' ? '已登录' : '注册成功，已登录')
    )
    window.location.reload()
  } catch {
    // 请求拦截器已提示错误，保留弹窗便于修改
  } finally {
    authLoading.value = false
  }
}

const logout = () => {
  clearAuth()
  ElMessage.success('已退出登录')
  window.location.reload()
}

const onDeleteSession = async (s) => {
  try {
    await ElMessageBox.confirm(
      `删除会话「${s.title}」及其全部 ${s.message_count} 条消息，删除后不可恢复。确定删除？`,
      '删除会话',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  try {
    await agentDeleteSession(s.id, currentStudentId.value)
    // 删除的是当前会话：面板清空回到新会话态
    if (s.id === activeSessionId.value) requestSessionAction('new')
    touchSessions()
  } catch { /* 删除失败静默，列表下次刷新为准 */ }
}
</script>

<style>
* { margin: 0; padding: 0; box-sizing: border-box; }
html, body, #app { height: 100%; }
body { background: #fff; }

.app-root { height: 100%; position: relative; background: #fff; display: flex; flex-direction: column; }

/* ---- 顶部栏：品牌在左、登录栏在右上角 ---- */
.topbar {
  flex: 0 0 auto;
  height: 56px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 0 20px;
  background: #ffffff;
  border-bottom: 1px solid #eef0f3;
  position: relative;
  z-index: 3;
}
.logo {
  display: flex;
  align-items: center;
  gap: 8px;
  color: #1f2329;
  font-size: 17px;
  font-weight: 700;
  white-space: nowrap;
}

/* ---- 布局 ---- */
.layout { flex: 1; min-height: 0; position: relative; z-index: 2; }
.aside {
  display: flex;
  flex-direction: column;
  background: #ffffff;
  padding-top: 8px;
}
.menu { border-right: none; flex: none; background: transparent; }
.menu .el-menu-item {
  color: #4e5969;
  margin: 4px 10px;
  border-radius: 10px;
  height: 48px;
  font-size: 15px;
}
.menu .el-menu-item:hover {
  background: #f5f6f8;
}
.menu .el-menu-item.is-active {
  background: #e9ebee;
  color: #1f2329;
  font-weight: 600;
}

/* ---- 历史会话区 ---- */
.hist {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  border-top: 1px solid #f0f1f3;
  padding: 10px 10px 6px;
}
.hist-head { display: flex; align-items: center; justify-content: space-between; padding: 0 4px 6px; }
.hist-title { font-size: 13px; color: #667085; font-weight: 600; }
.hist-search { margin-bottom: 6px; }
.hist-group { font-size: 13px; color: #667085; padding: 6px 8px 2px; }
.hist-list { flex: 1; min-height: 0; overflow-y: auto; }
.hist-item {
  position: relative;
  padding: 7px 8px;
  border-radius: 8px;
  cursor: pointer;
  overflow: hidden;
}
.hist-item:hover { background: #f5f6f8; }
.hist-item.active { background: #e9ebee; }
.hist-item.active .hist-name { font-weight: 600; color: #1f2329; }
.hist-name {
  display: block;
  font-size: 14px;
  color: #4e5969;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  padding-right: 18px;
}
.hist-meta { display: flex; align-items: center; gap: 4px; font-size: 13px; color: #667085; margin-top: 2px; }
.hist-status { font-size: 13px; border-radius: 999px; padding: 0 6px; line-height: 16px; }
.hist-status.awaiting_confirm { background: #fdf2f2; color: #c2554f; }
.hist-status.running { background: #eef4fd; color: #4a7fd0; }
.hist-status.error { background: #f2f3f5; color: #667085; }
.hist-del {
  position: absolute;
  right: 6px;
  top: 7px;
  padding: 2px;
  color: #a9afb8;
  opacity: 0.5;
  transition: opacity 0.12s ease;
}
.hist-item:hover .hist-del { opacity: 1; }
.hist-del:hover { color: #f56c6c !important; }
.hist-empty { font-size: 13px; color: #667085; padding: 8px; }

.side-guide {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px 14px;
  font-size: 14px;
  color: #4e5969;
}
.side-guide-label { white-space: nowrap; }
.auth-box {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
  font-size: 15px;
  color: #4e5969;
  min-width: 0;
}
.auth-avatar {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: #1f2329;
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 14px;
  font-weight: 600;
  flex-shrink: 0;
}
.auth-user {
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
  color: #1f2329;
}
.account-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: 1px solid transparent;
  background: transparent;
  padding: 4px 8px;
  border-radius: 999px;
  cursor: pointer;
  color: inherit;
  font: inherit;
  transition: background-color 0.12s ease, border-color 0.12s ease;
}
.account-trigger:hover {
  background: #f5f6f8;
  border-color: #e5e7eb;
}
.account-caret {
  font-size: 13px;
  color: #667085;
}
.auth-hint { font-size: 13px; color: #667085; line-height: 1.7; margin-top: 4px; }
.auth-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.auth-foot-right { display: inline-flex; gap: 8px; }

.main-wrap { flex-direction: column; background: transparent; min-width: 0; min-height: 0; }

.main { flex: 1; min-height: 0; padding: 20px 24px; overflow-y: auto; background: #f7f8fa; }
/* 工作台贴边：对话占满内容区（D2 单容器唯一例外） */
.main-flush { padding: 0; overflow: hidden; }
.page-card { margin-bottom: 16px; }

/* ---- 路由过渡 ---- */
.page-fade-enter-active,
.page-fade-leave-active {
  transition: opacity 0.18s ease, transform 0.18s ease;
}
.page-fade-enter-from {
  opacity: 0;
  transform: translateY(6px);
}
.page-fade-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

@media (prefers-reduced-motion: reduce) {
  .page-fade-enter-active,
  .page-fade-leave-active {
    transition: none;
  }
}

/* ---- 窄屏适配（M8：≥平板 768px 优先，更窄降级可用） ---- */
@media (max-width: 992px) {
  .aside { width: 64px !important; }
  .menu .el-menu-item { margin: 4px 6px; padding: 0 12px !important; min-width: 0; }
  .menu .el-menu-item span { display: none; }
  /* 历史会话依赖文字布局，窄屏折叠时隐藏；登录栏保留在顶部 */
  .hist { display: none; }
  .side-guide { justify-content: center; padding: 8px 0 12px; }
  .side-guide-label { display: none; }
}
@media (max-width: 640px) {
  .topbar { padding: 0 12px; height: 52px; gap: 10px; }
  .logo span { display: none; }
}
</style>
