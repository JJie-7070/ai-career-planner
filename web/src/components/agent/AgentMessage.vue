<template>
  <!-- 用户消息 -->
  <div v-if="m.kind === 'user'" class="ap-msg user">{{ m.text }}</div>

  <!-- 助手文本（Markdown 分段渲染 + 预测提问 + 快捷跳转） -->
  <div v-else-if="m.kind === 'text'" class="ap-text-block">
    <div class="ap-msg bot md" v-html="renderMd(m.text)"></div>
    <div v-if="m.predictions && m.predictions.length" class="ap-predict">
      <div class="ap-predict-title">猜你想继续问</div>
      <div v-for="(p, pi) in m.predictions" :key="pi" class="ap-predict-item">
        <button
          type="button"
          class="ap-predict-main"
          :disabled="sending"
          @click="$emit('prediction', p)"
        >
          <span class="ap-predict-idx">{{ pi + 1 }}</span>
          <span class="ap-predict-text">{{ p }}</span>
        </button>
        <div class="ap-predict-actions">
          <button
            type="button"
            class="ap-predict-fill"
            title="填入对话框"
            aria-label="填入对话框"
            :disabled="sending"
            @click="$emit('prediction', p)"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path d="M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v7A2.5 2.5 0 0 1 17.5 16H10l-4.2 3.2a.5.5 0 0 1-.8-.4V16A2.5 2.5 0 0 1 4 13.5v-7Z" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" />
            </svg>
          </button>
          <button
            type="button"
            class="ap-predict-send"
            title="立即发送"
            aria-label="立即发送"
            :disabled="sending"
            @click="$emit('prediction-send', p)"
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path d="M5 12h14M13 6l6 6-6 6" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>
      </div>
    </div>
    <div v-if="m.routes && m.routes.length" class="ap-routes">
      <span class="ap-routes-label">快捷前往</span>
      <button
        v-for="(r, ri) in m.routes"
        :key="ri"
        type="button"
        class="ap-route-btn"
        @click="$emit('route', r)"
      >{{ r.label }}</button>
    </div>
  </div>

  <!-- 流式渲染中 -->
  <div v-else-if="m.kind === 'stream'" class="ap-msg bot md streaming" v-html="renderMd(m.text)"></div>

  <!-- 跳转提示 -->
  <div v-else-if="m.kind === 'nav'" class="ap-msg dim">
    已为你打开 <a @click="router.push(m.route)">「{{ routeLabel(m.route) }}」</a>
  </div>

  <!-- 错误 -->
  <div v-else-if="m.kind === 'error'" class="ap-msg err">⚠ {{ m.text }}</div>

  <!-- 任务卡：进行中 -->
  <div v-else-if="m.kind === 'progress'" class="ap-card">
    <div class="tc-head">{{ m.title }}<span class="tc-state run">{{ m.stage || '执行中' }}</span></div>
    <el-progress :percentage="m.progress ?? 0" :stroke-width="8" />
  </div>

  <!-- 任务卡：匹配结果 -->
  <div v-else-if="m.kind === 'match'" class="ap-card">
    <div class="tc-head">人岗匹配 · {{ m.payload.岗位 }}<span class="tc-state ok">完成</span></div>
    <div class="tc-row"><span class="k">综合得分</span><span class="v">{{ m.payload.总分 }}</span>
      <span class="tc-total">{{ m.payload.匹配等级 }}</span></div>
    <div class="tc-dim">
      <span v-for="(v, k) in m.payload.维度得分" :key="k">{{ k }} {{ v }}</span>
    </div>
    <div class="tc-dim" v-if="m.payload.缺失技能?.length">
      <span class="miss">缺失：{{ m.payload.缺失技能.join('、') }}</span>
    </div>
    <div class="tc-row" v-if="m.payload['报告id']">
      <span class="k">生涯规划</span>
      <span class="v">{{ m.payload.报告完整 ? '已生成（内容完整）' : '已生成（部分内容缺失）' }}</span>
    </div>
    <div class="tc-link">
      <a @click="router.push(m.payload.详情路由)">
        {{ m.payload['报告id'] ? '查看匹配结果与生涯规划' : '查看得分依据' }}
      </a>
    </div>
  </div>

  <!-- 任务卡：报告 -->
  <div v-else-if="m.kind === 'report'" class="ap-card">
    <div class="tc-head">生涯报告<span class="tc-state ok">完成</span></div>
    <div class="tc-row"><span class="k">状态</span>
      <span class="v">{{ m.payload.complete ? '内容完整，可查看' : '部分内容缺失，可查看' }}</span></div>
    <div class="tc-link">
      <a @click="router.push(`/reports?report_id=${m.payload['报告id']}`)">打开报告</a>
    </div>
  </div>

  <!-- 任务卡：画像状态 / 简历建档 / 文字补充 -->
  <div v-else-if="m.kind === 'profile'" class="ap-card">
    <div class="tc-head">{{ m.payload.操作 || '我的画像' }}<span class="tc-state ok">完成</span></div>
    <div class="tc-row">
      <span class="k">{{ m.payload.姓名 || '我的画像' }}</span>
      <span class="v">{{ m.payload.学历 || '学历未填' }} · {{ m.payload.专业 || '专业未填' }}</span>
    </div>
    <div class="tc-row">
      <span class="k">完整度 / 竞争力</span>
      <span class="v">{{ m.payload.完整度 ?? '-' }}% / {{ m.payload.竞争力 ?? '-' }}</span>
    </div>
    <div class="tc-dim" v-if="m.payload.技能摘录?.length">
      <span v-for="s in m.payload.技能摘录.slice(0, 4)" :key="s">{{ s }}</span>
    </div>
    <div class="tc-row" v-if="m.payload.提示">
      <span class="k">{{ m.payload.提示 }}</span>
    </div>
    <div class="tc-link" v-if="m.payload.详情路由">
      <a @click="router.push(m.payload.详情路由)">查看我的画像</a>
    </div>
  </div>

  <!-- 任务卡：成长计划 -->
  <div v-else-if="m.kind === 'plan'" class="ap-card">
    <div class="tc-head">成长计划<span class="tc-state ok">完成</span></div>
    <div class="tc-row">
      <span class="k">{{ planTitle(m.payload.标题) || '成长计划' }}</span>
      <span class="v">{{ m.payload.岗位 || '' }}</span>
    </div>
    <div class="tc-row" v-if="m.payload.任务标题">
      <span class="k">{{ m.payload.任务标题 }}</span>
      <span class="v">{{ m.payload.任务状态 === 'done' ? '已完成' : '待完成' }}</span>
    </div>
    <div class="tc-row" v-if="m.payload.进度">
      <span class="k">进度</span>
      <span class="v">{{ m.payload.进度.完成 }}/{{ m.payload.进度.总数 }}</span>
    </div>
    <div class="tc-link" v-if="m.payload.详情路由">
      <a @click="router.push(m.payload.详情路由)">打开成长计划</a>
    </div>
  </div>

  <!-- 任务卡：简历优化 Skill 产物 -->
  <div v-else-if="m.kind === 'resume'" class="ap-card">
    <div class="tc-head">简历优化<span class="tc-state ok">完成</span></div>
    <div class="tc-row"><span class="k">目标岗位</span><span class="v">{{ m.payload.岗位 }}</span></div>
    <div class="tc-row">
      <span class="k">模板 / 改写</span>
      <span class="v">{{ m.payload.template_name || '内置模板' }} · {{ m.payload.changes ?? 0 }} 处</span>
      <span class="tc-total" v-if="m.payload.rejected">未采用 {{ m.payload.rejected }} 处</span>
    </div>
    <div class="tc-link">
      <a @click="router.push(m.payload['详情路由'])">查看改写对比并下载</a>
    </div>
  </div>

  <!-- 任务卡：模拟面试评估摘要 -->
  <div v-else-if="m.kind === 'interview'" class="ap-card">
    <div class="tc-head">模拟面试评估<span class="tc-state ok">已完成</span></div>
    <div class="tc-row">
      <span class="k">{{ m.payload.岗位 }} · {{ m.payload.面试类型 }}</span>
      <span class="v tc-total">{{ m.payload.总分 }} 分</span>
    </div>
    <div class="tc-dim" v-if="m.payload.维度得分">
      <span v-for="(v, k) in m.payload.维度得分" :key="k">{{ k }} {{ v }}</span>
    </div>
    <div class="tc-row" v-if="m.payload.薄弱技能?.length">
      <span class="k">薄弱技能</span>
      <span class="v">{{ m.payload.薄弱技能.join('、') }}</span>
    </div>
    <div class="tc-link">
      <a @click="router.push(m.payload['详情路由'])">查看评估详情</a>
    </div>
  </div>

  <!-- 任务卡：方向推荐 -->
  <div v-else-if="m.kind === 'directions'" class="ap-card">
    <div class="tc-head">方向推荐指数</div>
    <div v-for="d in m.payload.方向推荐 || []" :key="d.岗位" class="tc-row">
      <span class="k">{{ d.岗位 }}</span><span class="v dir-score">{{ d.分数 }}</span>
    </div>
  </div>

  <!-- 任务卡：歧义候选 -->
  <div v-else-if="m.kind === 'ambiguous'" class="ap-card">
    <div class="tc-head">匹配到多个岗位，请选择</div>
    <div v-for="c in m.payload.候选岗位 || []" :key="c.职位编码" class="tc-row">
      <span class="k">{{ c.职位名称 }}｜{{ c.公司全称 }}</span>
      <el-button
        size="small"
        link
        type="primary"
        @click="$emit('pick-job', { job_code: c['职位编码'], job_name: c['职位名称'] })"
      >选这个</el-button>
    </div>
  </div>

  <!-- 任务卡：技能同步 -->
  <div v-else-if="m.kind === 'sync'" class="ap-card">
    <div class="tc-head">技能已记入画像<span class="tc-state ok">完成</span></div>
    <div class="tc-row">
      <span class="k">已掌握</span>
      <span class="v">{{ (m.payload.synced_skills || []).join('、') || '（画像里已有该技能）' }}</span>
    </div>
    <div v-if="m.payload.match_updated && m.payload.match" class="tc-row">
      <span class="k">当前岗位匹配</span>
      <span class="v">
        {{ m.payload.match.previous_total != null ? `${m.payload.match.previous_total} → ` : '' }}{{ m.payload.match['总分'] }} 分（{{ m.payload.match['匹配等级'] }}）
      </span>
    </div>
    <div class="tc-link"><a @click="router.push('/plan')">打开成长计划</a></div>
  </div>

  <!-- 确认卡 -->
  <div v-else-if="m.kind === 'confirm' && !m.handled" class="ap-card confirm">
    <div class="tc-head">待确认 · {{ confirmName(m.tool) }}</div>
    <div class="tc-args" v-if="formatArgs(m.arguments)">{{ formatArgs(m.arguments) }}</div>
    <div class="tc-note">{{ confirmDesc(m.tool) }}</div>
    <div class="tc-btns">
      <el-button size="small" type="primary" :loading="sending" :disabled="sending" @click="$emit('confirm', m, true)">确认执行</el-button>
      <el-button size="small" :disabled="sending" @click="$emit('confirm', m, false)">取消</el-button>
    </div>
  </div>
  <div v-else-if="m.kind === 'confirm' && m.handled" class="ap-msg dim">
    {{ m.approved ? '已确认执行' : '已取消' }} · {{ confirmName(m.tool) }}
  </div>
</template>

<script setup>
// Agent 消息渲染子组件：纯展示 + 将用户操作以事件上抛（确认/快捷操作/选择岗位）。
import { useRouter } from 'vue-router'
import { confirmDesc, confirmName, formatArgs, planTitle, renderMd, routeLabel } from './agentFormat'

defineProps({
  m: { type: Object, required: true },
  sending: { type: Boolean, default: false },
})
defineEmits(['confirm', 'prediction', 'prediction-send', 'route', 'pick-job'])
const router = useRouter()
</script>

<style scoped>
.ap-msg {
  border-radius: 14px;
  padding: 9px 13px;
  font-size: 15px;
  line-height: 1.75;
  margin: 12px 0;
  white-space: pre-wrap;
  word-break: break-word;
}
.ap-msg.user {
  width: fit-content;
  max-width: 78%;
  margin-left: auto;
  background: #f2f3f5;
  color: #1f2329;
  border-radius: 16px 16px 4px 16px;
  padding: 9px 14px;
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.08);
}
.ap-text-block { margin: 18px 0; }
.ap-msg.bot {
  background: transparent;
  color: #303338;
  padding: 0;
  border-radius: 0;
  max-width: 100%;
  margin: 0;
  white-space: normal;
}
.ap-msg.err {
  background: #fdf2f2;
  color: #c2554f;
  border: 1px solid #f3c6c3;
  font-size: 14px;
  max-width: 100%;
}
.ap-msg.dim {
  font-size: 14px;
  color: var(--warm-text-muted);
  margin: 8px 0;
  padding: 0;
  white-space: normal;
}
.ap-card {
  background: #fff;
  border: 1px solid #e7e9ee;
  border-radius: 14px;
  padding: 14px 16px;
  margin: 12px 0;
  font-size: 14px;
  box-shadow: 0 2px 10px rgba(16, 24, 40, 0.04);
  max-width: 100%;
}
.confirm { border-style: dashed; border-color: var(--warm-accent, #1f2329); background: #fcfcfd; }
.tc-head { font-weight: 600; color: var(--warm-text); display: flex; align-items: center; gap: 8px; }
.tc-state { margin-left: auto; font-size: 13px; border-radius: 999px; padding: 1px 8px; background: #f2f3f5; color: var(--warm-text-muted); }
.tc-state.ok { background: #e9f4ec; color: #3f9d5c; }
.tc-state.run { background: #eef1f4; color: var(--warm-text); }
.tc-row { display: flex; align-items: center; gap: 8px; margin-top: 6px; font-size: 14px; }
.tc-row .k { color: var(--warm-text-muted); }
.tc-row .v { color: var(--warm-text); font-weight: 600; }
.tc-total { margin-left: auto; font-weight: 700; color: var(--warm-text); }
.dir-score { margin-left: auto; }
.tc-dim { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 6px; }
.tc-dim span { font-size: 13px; background: #f2f3f5; border-radius: 999px; padding: 1px 8px; color: var(--warm-text-secondary); }
.tc-dim .miss { background: #fdf2f2; color: #c2554f; }
.tc-link { margin-top: 6px; font-size: 13px; color: var(--warm-text-muted); }
.tc-link a { color: var(--warm-text-secondary); cursor: pointer; text-decoration: underline; }
.tc-args { font-size: 14px; color: var(--warm-text-secondary); margin-top: 6px; }
.tc-note { font-size: 14px; color: var(--warm-text-secondary); margin-top: 6px; line-height: 1.7; }
.tc-btns { margin-top: 10px; display: flex; gap: 8px; }

.ap-msg.md { max-width: 100%; font-size: 15px; line-height: 1.85; }
.ap-msg.md :deep(p) { margin: 8px 0; }
.ap-msg.md :deep(p:first-child) { margin-top: 0; }
.ap-msg.md :deep(p:last-child) { margin-bottom: 0; }
.ap-msg.md :deep(h1), .ap-msg.md :deep(h2), .ap-msg.md :deep(h3) {
  margin: 16px 0 6px;
  font-size: 15px;
  font-weight: 600;
  color: var(--warm-text);
  line-height: 1.6;
}
.ap-msg.md :deep(h1:first-child), .ap-msg.md :deep(h2:first-child), .ap-msg.md :deep(h3:first-child) {
  margin-top: 0;
}
.ap-msg.md :deep(strong) { font-weight: 600; color: var(--warm-text); }
.ap-msg.md :deep(hr) { border: none; border-top: 1px solid #eef0f3; margin: 12px 0; }
.ap-msg.md :deep(ul) { margin: 6px 0; padding-left: 22px; }
.ap-msg.md :deep(ol) { margin: 6px 0; padding-left: 22px; }
.ap-msg.md :deep(li) { margin: 3px 0; }
.ap-msg.md :deep(table) { border-collapse: collapse; margin: 10px 0; font-size: 14px; max-width: 100%; display: block; overflow-x: auto; }
.ap-msg.md :deep(th), .ap-msg.md :deep(td) { border: 1px solid #e5e7eb; padding: 4px 9px; text-align: left; }
.ap-msg.md :deep(th) { background: #f7f8fa; }
.ap-msg.md :deep(a) { color: var(--warm-text-secondary); text-decoration: underline; cursor: pointer; }
.ap-msg.md :deep(code) { background: #f2f3f5; border-radius: 4px; padding: 0 4px; font-size: 13px; }
.ap-msg.md :deep(pre) { background: #f2f3f5; border-radius: 8px; padding: 10px 12px; margin: 8px 0; overflow-x: auto; }
.ap-msg.md :deep(pre code) { background: transparent; padding: 0; }
.ap-msg.streaming::after { content: '▍'; color: var(--warm-text-muted); animation: ap-caret 0.9s step-end infinite; }
@keyframes ap-caret { 50% { opacity: 0; } }
@media (prefers-reduced-motion: reduce) { .ap-msg.streaming::after { animation: none; } }

.ap-predict {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 640px;
}
.ap-predict-title {
  font-size: 13px;
  color: #667085;
  line-height: 1.5;
}
.ap-predict-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  border: 1px solid #e2e5ea;
  border-radius: 10px;
  background: #fff;
  padding: 6px 8px 6px 12px;
  transition: background 0.12s ease, border-color 0.12s ease;
}
.ap-predict-item:hover {
  background: #f5f7fa;
  border-color: #cfd4dc;
}
.ap-predict-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  border: none;
  background: transparent;
  padding: 2px 0;
  text-align: left;
  font-size: 14px;
  line-height: 1.6;
  color: var(--warm-text-secondary);
  cursor: pointer;
  font-family: inherit;
}
.ap-predict-main:hover:not(:disabled) { color: var(--warm-text); }
.ap-predict-main:disabled { cursor: not-allowed; opacity: 0.6; }
.ap-predict-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ap-predict-idx {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #f0f2f5;
  color: #667085;
  font-size: 12px;
  line-height: 18px;
  text-align: center;
  flex-shrink: 0;
}
.ap-predict-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.ap-predict-fill {
  width: 26px;
  height: 26px;
  border: 1px solid #d5d9df;
  border-radius: 50%;
  background: #fff;
  color: var(--warm-text-secondary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  cursor: pointer;
  transition: border-color 0.12s ease, color 0.12s ease, background 0.12s ease;
}
.ap-predict-fill:hover:not(:disabled) { border-color: #1f2329; color: #1f2329; background: #f5f6f8; }
.ap-predict-send {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  border: none;
  background: #1f2329;
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  padding: 0;
  transition: background 0.12s ease;
}
.ap-predict-send:hover:not(:disabled) { background: #303640; }
.ap-predict-fill:disabled, .ap-predict-send:disabled { cursor: not-allowed; opacity: 0.5; }
.ap-routes {
  margin-top: 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ap-routes-label { font-size: 13px; color: #667085; }
.ap-route-btn {
  font-size: 13px;
  line-height: 20px;
  border: 1px solid #cfd4dc;
  border-radius: 999px;
  padding: 5px 12px;
  color: var(--warm-text);
  cursor: pointer;
  background: #fff;
  font-family: inherit;
  transition: background 0.12s ease, border-color 0.12s ease;
}
.ap-route-btn:hover { background: #f5f6f8; border-color: #1f2329; }

@media (max-width: 768px) {
  .ap-msg.user { max-width: 88%; }
}
</style>
