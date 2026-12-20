import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 开发环境将 /api 代理到本地 FastAPI 后端
export default defineConfig({
  plugins: [vue()],
  test: {
    environment: 'jsdom',
    include: ['src/**/__tests__/*.spec.js'],
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
        // 实时语音通话走 WebSocket（/api/interview/sessions/{id}/stream）
        ws: true,
        // http-proxy 默认无超时：目标异常时请求永久挂起（前端表现为一直转圈关不掉）。
        // proxyTimeout 到期返回 504，前端立刻收到错误；后端常态 LLM 10-30s，60s 安全
        timeout: 60000,
        proxyTimeout: 60000,
      },
    },
  },
})
