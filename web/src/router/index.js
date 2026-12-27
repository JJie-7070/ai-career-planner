import { createRouter, createWebHistory } from 'vue-router'

// 7 项学生主菜单：工作台 / 我的画像 / 探方向 / 人岗匹配 / 生涯报告 / 求职准备 / 成长计划
// 旧路由兼容：/insights → /explore；/jobs → /explore?tab=jobs；/graph → /explore（图谱页已移除）；
// /students → /student?tab=archive。旧路径保留可跳转，避免报告/Agent 深链失效。
const routes = [
  { path: '/', redirect: '/workbench' },
  {
    path: '/workbench',
    name: 'workbench',
    component: () => import('../views/Workbench.vue'),
    meta: { title: '学生工作台' },
  },
  {
    path: '/student',
    name: 'student',
    component: () => import('../views/StudentProfile.vue'),
    meta: { title: '我的画像' },
  },
  {
    path: '/explore',
    name: 'explore',
    component: () => import('../views/Explore.vue'),
    meta: { title: '探方向' },
  },
  {
    path: '/match',
    name: 'match',
    component: () => import('../views/Match.vue'),
    meta: { title: '生涯报告' },
  },
  // 合并页兼容：旧 /reports 深链重定向到 /match（保留 report_id/job_code 等参数）
  {
    path: '/reports',
    redirect: (to) => ({ path: '/match', query: { ...to.query } }),
  },
  {
    path: '/prep',
    name: 'prep',
    component: () => import('../views/Prep.vue'),
    meta: { title: '求职准备' },
  },
  {
    path: '/interview',
    name: 'interview',
    component: () => import('../views/Interview.vue'),
    meta: { title: '模拟面试' },
  },
  {
    path: '/plan',
    name: 'plan',
    component: () => import('../views/Plan.vue'),
    meta: { title: '成长计划' },
  },
  // 旧路由兼容重定向
  {
    path: '/insights',
    redirect: (to) => ({ path: '/explore', query: { ...to.query } }),
  },
  {
    path: '/jobs',
    redirect: (to) => ({ path: '/explore', query: { ...to.query, tab: 'jobs' } }),
  },
  {
    path: '/graph',
    redirect: (to) => ({ path: '/explore', query: { ...to.query } }),
  },
  {
    path: '/students',
    redirect: (to) => ({ path: '/student', query: { ...to.query, tab: 'archive' } }),
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('../views/NotFound.vue'),
    meta: { title: '页面不存在' },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.afterEach((to) => {
  document.title = `${to.meta.title || ''} · 大学生职业规划智能体`
})

export default router
