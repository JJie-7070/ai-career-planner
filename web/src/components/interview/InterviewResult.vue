<template>
  <div class="eval-result">
    <div class="eval-head">
      <div class="eval-score">
        <div class="eval-num">{{ session.evaluation.overall_score }}</div>
        <div class="eval-unit">综合得分</div>
      </div>
      <div class="eval-meta">
        <div class="eval-job">
          {{ session.职位名称 }} · {{ session.mode_label }} · {{ session.difficulty_label }}
        </div>
        <div class="eval-summary">{{ session.evaluation.summary }}</div>
        <div class="eval-actions">
          <el-button type="primary" :loading="planLoading" @click="$emit('add-plan')">加入成长计划</el-button>
          <el-button plain :loading="exporting" @click="$emit('export')">导出面试报告 .docx</el-button>
          <el-button plain @click="$emit('retry')">再面一次</el-button>
          <el-button link type="primary" @click="$emit('go-plan')">去成长计划查看</el-button>
        </div>
        <div class="plan-hint">「加入成长计划」会先列出本次薄弱技能供确认，确认后按默认每周 10 小时生成计划（可在成长计划页调整）。</div>
      </div>
    </div>

    <el-alert
      v-for="(w, i) in session.evaluation.warnings || []"
      :key="i"
      type="warning"
      :title="w"
      :closable="false"
      class="eval-warning"
    />

    <h4 class="sec-title">四维评估（附回答原文依据）</h4>
    <div v-for="d in session.evaluation.dimensions || []" :key="d.dimension" class="dim-card">
      <div class="dim-head">
        <span class="dim-name">{{ d.dimension }}</span>
        <el-progress
          class="dim-bar"
          :percentage="d.score"
          :stroke-width="10"
          :color="scoreColor(d.score)"
          :show-text="false"
        />
        <span class="dim-score">{{ d.score }} 分</span>
      </div>
      <div v-if="d.comment" class="dim-comment">{{ d.comment }}</div>
      <div v-if="d.evidence_valid && d.evidence_quote" class="dim-evidence">
        <el-tag size="small" type="success" effect="plain">依据 · Q{{ d.evidence_turn }}</el-tag>
        <span class="quote-text">「{{ d.evidence_quote }}」</span>
      </div>
      <div v-else class="dim-evidence missing">
        <el-tag size="small" type="danger" effect="plain">依据不足</el-tag>
        <span class="quote-text">未能在有效作答原文中找到引用，该维度按 0 分处理</span>
      </div>
    </div>

    <h4 class="sec-title">评分标准</h4>
    <div class="rubric-box">
      <div class="rubric-rule">{{ overallRule }}</div>
      <div v-for="r in rubricList" :key="r.dimension" class="rubric-row">
        <div class="rubric-name">{{ r.dimension }}</div>
        <div class="rubric-desc">
          <span>{{ r.desc }}：</span>
          <span v-for="(lv, i) in r.levels || []" :key="i" class="rubric-lv">
            {{ lv.range }} {{ lv.desc }}{{ i < (r.levels || []).length - 1 ? '；' : '' }}
          </span>
        </div>
      </div>
    </div>

    <el-row :gutter="20" class="eval-grid">
      <el-col :xs="24" :md="12">
        <h4 class="sec-title">优势</h4>
        <ul class="plain-list">
          <li v-for="(s, i) in session.evaluation.strengths || []" :key="'s' + i">{{ s }}</li>
        </ul>
        <el-empty v-if="!(session.evaluation.strengths || []).length" description="暂无" :image-size="40" />
        <h4 class="sec-title">短板</h4>
        <ul class="plain-list">
          <li v-for="(s, i) in session.evaluation.weaknesses || []" :key="'w' + i">{{ s }}</li>
        </ul>
        <el-empty v-if="!(session.evaluation.weaknesses || []).length" description="暂无" :image-size="40" />
      </el-col>
      <el-col :xs="24" :md="12">
        <h4 class="sec-title">薄弱技能（生成成长计划时可直接加入）</h4>
        <div class="tags">
          <el-tag v-for="s in session.evaluation.weak_skills || []" :key="s" type="warning" effect="plain">{{ s }}</el-tag>
          <el-tag
            v-for="s in session.evaluation.weak_skills_unmapped || []"
            :key="'u' + s"
            type="info"
            effect="plain"
          >待归类：{{ s }}</el-tag>
        </div>
        <el-empty
          v-if="!(session.evaluation.weak_skills || []).length && !(session.evaluation.weak_skills_unmapped || []).length"
          description="未识别到需要补强的技能"
          :image-size="40"
        />
        <h4 class="sec-title">改进建议</h4>
        <ul class="plain-list">
          <li v-for="(s, i) in session.evaluation.next_steps || []" :key="'n' + i">{{ s }}</li>
        </ul>
      </el-col>
    </el-row>

    <template v-if="trendRows.length > 1">
      <h4 class="sec-title">同岗位历史面试对比</h4>
      <el-table :data="trendRows" size="small" stripe>
        <el-table-column label="时间" width="140" align="center">
          <template #default="{ row }">{{ (row.created_at || '').slice(0, 16) }}</template>
        </el-table-column>
        <el-table-column prop="mode_label" label="类型" width="72" align="center" />
        <el-table-column prop="difficulty_label" label="深度" width="72" align="center" />
        <el-table-column label="总分" width="80" align="center">
          <template #default="{ row }">
            <b>{{ row.overall_score }}</b>
            <span v-if="row.delta !== null" class="delta" :class="row.delta >= 0 ? 'up' : 'down'">
              {{ row.delta >= 0 ? '+' : '' }}{{ row.delta }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="四维得分" min-width="210">
          <template #default="{ row }">
            <span v-for="dim in DIMENSIONS" :key="dim" class="dim-chip">
              {{ dim.slice(0, 2) }} {{ row.dimension_scores?.[dim] ?? '-' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="薄弱技能" min-width="150">
          <template #default="{ row }">
            {{ (row.weak_skills || []).join('、') || '—' }}
          </template>
        </el-table-column>
      </el-table>
    </template>

    <h4 class="sec-title">本场问答回顾与参考答法</h4>
    <el-collapse>
      <el-collapse-item
        v-for="t in session.turns || []"
        :key="t.seq"
        :name="String(t.seq)"
      >
        <template #title>
          <b>Q{{ t.seq }}</b>&nbsp;{{ t.question }}
        </template>
        <div class="review-head">
          <el-tag size="small" effect="plain">{{ t.question_type || '面试题' }}</el-tag>
          <el-tag v-if="t.is_followup" size="small" type="warning" effect="plain">追问</el-tag>
          <el-tag v-if="t.skipped" size="small" type="warning" effect="plain">标记不会</el-tag>
          <span v-if="t.focus" class="review-focus">考察：{{ t.focus }}</span>
          <span v-if="t.duration_s > 0" class="review-duration">作答用时 {{ Math.round(t.duration_s) }} 秒</span>
        </div>
        <div class="review-q">{{ t.question }}</div>
        <div class="review-a">
          <span class="review-label">你的回答：</span>{{ t.skipped ? '（标记不会，未作答）' : (t.answer_text || '（未作答）') }}
        </div>
        <div v-if="processStats(t)" class="voice-metrics">
          {{ processStats(t).text }}
        </div>
        <div v-if="t.feedback" class="review-block">
          <div class="rb-title">即时反馈（参考）</div>
          <div class="rb-text">{{ t.feedback.comment }}</div>
          <div v-if="t.feedback.hits?.length" class="rb-line">得分点：{{ t.feedback.hits.join('；') }}</div>
          <div v-if="t.feedback.missed?.length" class="rb-line">遗漏点：{{ t.feedback.missed.join('；') }}</div>
          <div v-if="t.feedback.tip" class="rb-line">建议：{{ t.feedback.tip }}</div>
        </div>
        <div v-if="guidanceMap[t.seq]" class="review-block guidance">
          <div class="rb-title">参考答法与关键要点</div>
          <div class="rb-text pre">{{ guidanceMap[t.seq].reference_answer }}</div>
          <ul v-if="guidanceMap[t.seq].key_points?.length" class="plain-list">
            <li v-for="(k, ki) in guidanceMap[t.seq].key_points" :key="ki">{{ k }}</li>
          </ul>
          <div v-if="guidanceMap[t.seq].sources?.length" class="rb-source">
            参考来源：{{ guidanceMap[t.seq].sources.join('、') }}
          </div>
          <div class="rb-note">参考答法仅供练习对照，请结合自身真实经历调整，不要照搬编造。</div>
        </div>
      </el-collapse-item>
    </el-collapse>
  </div>
</template>

<script setup>
// 模拟面试结果区子组件：纯展示评估结果，操作以事件上抛回父页面。
import { DIMENSIONS, processStats, scoreColor } from './interviewFormat'

defineProps({
  session: { type: Object, required: true },
  trendRows: { type: Array, default: () => [] },
  guidanceMap: { type: Object, default: () => ({}) },
  rubricList: { type: Array, default: () => [] },
  overallRule: { type: String, default: '' },
  planLoading: { type: Boolean, default: false },
  exporting: { type: Boolean, default: false },
})
defineEmits(['add-plan', 'export', 'retry', 'go-plan'])
</script>

<style scoped>
.sec-title { margin: 14px 0 8px; color: var(--warm-text); font-weight: 600; }
.eval-head { display: flex; gap: 18px; align-items: center; padding: 12px; background: #f7f8fa; border-radius: 10px; margin-bottom: 10px; }
.eval-score { text-align: center; padding: 0 12px; }
.eval-num { font-size: 40px; font-weight: 700; color: var(--warm-text); line-height: 1.1; }
.eval-unit { font-size: 12px; color: var(--warm-text-muted); }
.eval-meta { flex: 1; min-width: 0; }
.eval-job { font-weight: 600; color: var(--warm-text); margin-bottom: 4px; }
.eval-summary { font-size: 13px; color: var(--warm-text-secondary); line-height: 1.8; margin-bottom: 8px; white-space: pre-wrap; }
.eval-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.plan-hint { font-size: 12px; color: var(--warm-text-muted); line-height: 1.7; margin-top: 6px; }
.eval-warning { margin-bottom: 8px; }
.dim-card { border: 1px solid var(--glass-border, #e5e7eb); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; }
.dim-head { display: flex; align-items: center; gap: 10px; }
.dim-name { width: 84px; font-size: 13px; color: var(--warm-text); font-weight: 500; flex-shrink: 0; }
.dim-bar { flex: 1; }
.dim-score { width: 46px; text-align: right; font-weight: 600; font-size: 13px; }
.dim-comment { font-size: 12.5px; color: var(--warm-text-secondary); line-height: 1.7; margin-top: 6px; }
.dim-evidence { display: flex; align-items: baseline; gap: 8px; margin-top: 6px; font-size: 12.5px; color: var(--warm-text-muted); }
.quote-text { color: var(--warm-text-secondary); }
.dim-evidence.missing .quote-text { color: #c2554f; }
.rubric-box { background: #f7f8fa; border-radius: 8px; padding: 10px 12px; font-size: 12.5px; color: var(--warm-text-secondary); line-height: 1.8; }
.rubric-rule { color: var(--warm-text); margin-bottom: 4px; }
.rubric-row { display: flex; gap: 8px; }
.rubric-name { width: 84px; flex-shrink: 0; color: var(--warm-text); }
.rubric-desc { flex: 1; min-width: 0; }
.eval-grid { margin-top: 4px; }
.plain-list { margin: 0; padding-left: 18px; color: var(--warm-text-secondary); font-size: 13px; line-height: 1.9; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.delta { margin-left: 4px; font-size: 11px; }
.delta.up { color: #3f9d5c; }
.delta.down { color: #c2554f; }
.dim-chip { display: inline-block; margin-right: 8px; font-size: 12px; color: var(--warm-text-secondary); white-space: nowrap; }
.review-head { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.review-focus, .review-duration { font-size: 12px; color: var(--warm-text-muted); }
.review-q { font-weight: 500; color: var(--warm-text); margin-bottom: 6px; line-height: 1.7; }
.review-a { font-size: 13px; color: var(--warm-text-secondary); line-height: 1.8; white-space: pre-wrap; }
.review-label { color: var(--warm-text-muted); }
.voice-metrics { font-size: 12px; color: var(--warm-text-muted); margin-top: 6px; }
.review-block { margin-top: 10px; padding: 8px 10px; background: #f8f9fb; border-radius: 8px; font-size: 13px; color: var(--warm-text-secondary); line-height: 1.8; }
.review-block.guidance { background: #f7faf8; }
.rb-title { font-weight: 600; color: var(--warm-text); margin-bottom: 4px; }
.rb-text.pre { white-space: pre-wrap; }
.rb-line { color: var(--warm-text-secondary); }
.rb-source { font-size: 12px; color: var(--warm-text-muted); margin-top: 4px; }
.rb-note { font-size: 12px; color: var(--warm-text-muted); margin-top: 4px; }
</style>
