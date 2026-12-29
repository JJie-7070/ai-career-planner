// Agent 面板展示层工具（从 AgentPanel.vue 抽出）：标签映射、参数格式化、Markdown 渲染。
// 仅做纯展示转换，不持有任何状态，便于单测与复用。
import DOMPurify from 'dompurify'
import { marked } from 'marked'

marked.setOptions({ breaks: true })

export const TOOL_LABELS = {
  get_student_summary: '查询画像摘要',
  get_profile_status: '查询画像状态',
  get_match_history: '查询匹配历史',
  get_report_status: '查询报告状态',
  get_report_detail: '查看报告摘要',
  get_plan_status: '查询计划进度',
  get_plan_tasks: '查询计划任务',
  get_direction_top: '方向推荐',
  get_match_detail: '查询得分依据',
  get_interview_summary: '查询面试评估',
  run_match: '匹配并生成生涯规划',
  create_report: '生成生涯报告',
  sync_profile_from_task: '技能记入画像',
  optimize_resume: '简历优化',
  start_mock_interview: '模拟面试',
  navigate: '页面跳转',
  create_profile_from_upload: '上传简历生成画像',
  update_profile_from_text: '补充画像信息',
  remove_profile_skill: '移除画像技能',
  create_plan: '生成成长计划',
  regenerate_plan: '重新生成成长计划',
  update_plan_task: '更新计划任务',
  search_jobs: '搜索岗位',
  refresh_direction_matrix: '更新方向推荐',
}

export const ROUTE_LABELS = {
  '/workbench': '工作台',
  '/student': '我的画像',
  '/explore': '探方向',
  '/match': '生涯报告',
  '/reports': '生涯报告',
  '/prep': '求职准备',
  '/interview': '模拟面试',
  '/plan': '成长计划',
}

export const routeLabel = (path) => ROUTE_LABELS[String(path || '').split('?')[0]] || '目标页面'
export const toolLabel = (tool) => TOOL_LABELS[tool] || '处理请求'
export const confirmName = (tool) => toolLabel(tool)

// 确认卡面向用户的业务描述：不展示后端工具描述中的内部术语与统一消耗提示
export const CONFIRM_DESCS = {
  run_match: '执行岗位匹配并自动生成匹配结果与生涯规划（约 1 分钟，将消耗一次 AI 生成）',
  create_report: '单独生成或重新生成一份生涯报告/生涯规划（约 1 分钟，将消耗一次 AI 生成）',
  optimize_resume: '按所选岗位与模板改写简历并生成新文件（将消耗一次 AI 生成；改写内容与模板版式仅供参考，请自行核对后使用）',
  start_mock_interview: '创建一场模拟面试并进入面试页',
  sync_profile_from_task: '把任务技能记入画像并更新当前岗位匹配结果（画像更新不调用 AI）',
  update_profile_from_text: '把这段补充信息抽取为画像事实并更新画像（将消耗一次 AI 生成，不改动五维与竞争力）',
  remove_profile_skill: '从画像移除该技能并刷新当前岗位匹配（不调用 AI；关联成长计划任务恢复为未记入）',
  create_plan: '生成一份成长计划（约 10-20 秒，将消耗一次 AI 生成；同岗位现有当前计划会转为旧计划）',
  regenerate_plan: '重新生成成长计划（将消耗一次 AI 生成；旧同岗位计划会转为旧计划）',
  update_plan_task: '修改成长计划任务（不调用 AI，不自动同步画像）',
  refresh_direction_matrix: '根据最新画像重新计算方向推荐（约几秒）',
}
export const confirmDesc = (tool) => CONFIRM_DESCS[tool] || '确认执行该操作'

// 确认卡只展示用户能理解的业务参数，隐藏内部编号/编码（岗位用提问内容与描述表达）
export const formatArgs = (args) => {
  const parts = []
  const kw = args?.job_keyword
  if (kw) parts.push(`岗位：${kw}`)
  if (args?.mode && args?.mode !== 'new' && args?.mode !== 'update') {
    parts.push(`类型：${args.mode === 'general' ? '综合面' : '技术面'}`)
  }
  if (args?.weekly_hours) parts.push(`每周：${args.weekly_hours} 小时`)
  if (args?.task_id) {
    const label = String(args.title || args['事项'] || `#${args.task_id}`).trim()
    parts.push(`任务：${label.length > 20 ? label.slice(0, 20) + '…' : label}`)
  }
  if (args?.text) {
    const t = String(args.text).trim()
    parts.push(`补充内容：${t.length > 40 ? t.slice(0, 40) + '…' : t}`)
  }
  if (args?.skill) {
    const s = String(args.skill).trim()
    parts.push(`技能：${s.length > 24 ? s.slice(0, 24) + '…' : s}`)
  }
  if (args?.status) parts.push(`状态：${args.status === 'done' ? '标记完成' : '改回未完成'}`)
  return parts.join(' ｜ ')
}

// 计划标题展示净化：剥离生成时附加的来源后缀（如"（来自匹配短板）"）与旧的小时数后缀
export const planTitle = (title) =>
  String(title || '')
    .replace(/（每周约[^）]*小时）/g, '')
    .replace(/（来自[^）]*）/g, '')
    .trim()

// 流式预览隐藏尾部的【后续操作】JSON 块，避免用户看到原始协议内容闪现
export const FOLLOWUP_START = '【后续操作】'
export const stripStreamTail = (raw) => {
  const idx = raw.indexOf(FOLLOWUP_START)
  if (idx >= 0) return raw.slice(0, idx)
  for (let k = Math.min(raw.length, FOLLOWUP_START.length - 1); k > 0; k--) {
    if (raw.endsWith(FOLLOWUP_START.slice(0, k))) return raw.slice(0, -k)
  }
  return raw
}

// 展示层净化：历史会话文本可能含岗位编码（CC/CCL 开头内部编号），对用户无意义。
// 表格中连带删除"职位编码"列头，避免空列对不上。
export const cleanCode = (t) =>
  t
    .replace(/职位编码[ \t]*\|/g, '')
    .replace(/\|[ \t]*CC[A-Z0-9]{8,}[ \t]*\|/g, '|')
    .replace(/CC[A-Z0-9]{8,}/g, '')
    // 仅合并同一行内的空单元格；不能用 \s，否则会把 |\n| 的表格行折叠成一行
    .replace(/\|[ \t]*\|/g, '| ')
    // 历史消息兜底：把内部表名/工具名/算法术语换成面向学生的说法
    .replace(/match_result\s*#?\d*/gi, '匹配记录')
    .replace(/interview_session\s*#?\d*/gi, '模拟面试')
    .replace(/report\s*#\d+/gi, '生涯报告')
    .replace(/get_match_history/g, '匹配历史')
    .replace(/get_match_detail/g, '得分依据')
    .replace(/get_student_summary/g, '画像摘要')
    .replace(/get_direction_top/g, '方向推荐')
    .replace(/get_report_status/g, '报告状态')
    .replace(/get_plan_status/g, '计划进度')
    .replace(/get_plan_tasks/g, '计划任务')
    .replace(/get_interview_summary/g, '面试评估')
    .replace(/get_profile_status/g, '画像状态')
    .replace(/get_report_detail/g, '报告摘要')
    .replace(/run_match/g, '匹配与生涯规划')
    .replace(/create_plan/g, '生成成长计划')
    .replace(/regenerate_plan/g, '重新生成成长计划')
    .replace(/update_profile_from_text/g, '补充画像信息')
    .replace(/remove_profile_skill/g, '移除画像技能')
    .replace(/update_plan_task/g, '更新计划任务')
    .replace(/refresh_direction_matrix/g, '更新方向推荐')
    .replace(/create_profile_from_upload/g, '上传简历生成画像')
    .replace(/search_jobs/g, '搜索岗位')
    .replace(/\ballow_llm\b/g, '')
    .replace(/长尾归一/g, '技能名称识别')
    .replace(/未归一/g, '暂未识别')
    .replace(/诚实拒绝，?/g, '')
    .replace(/词表/g, '标准技能')
    .replace(/岗位池/g, '可推荐岗位')
    .replace(/矩阵推荐/g, '方向推荐')
    .replace(/中性分/g, '居中水平')
    .replace(/证据链/g, '得分依据')
    .replace(/四维/g, '四方面')
    .replace(/同步技能到画像/g, '技能记入画像')
    .replace(/点亮/g, '掌握')

// Markdown 渲染：表格/加粗/链接 → 真实元素；站内链接参数中的岗位编码先遮蔽
// 避免 cleanCode 破坏 href；输出经 DOMPurify 净化（marked 新版无内置 sanitize）
export const renderMd = (raw) => {
  const text = String(raw ?? '')
  const urls = []
  // 占位符只用 ASCII 字母数字下划线：marked 会对 href 中的非 ASCII 字符做百分号编码
  const masked = text.replace(/\]\((\/[^)\s]*)\)/g, (_, u) => {
    urls.push(u)
    return `](SITEURLPLACEHOLDER${urls.length - 1}END)`
  })
  const html = DOMPurify.sanitize(marked.parse(cleanCode(masked)))
  return html.replace(/SITEURLPLACEHOLDER(\d+)END/g, (_, i) => urls[Number(i)] ?? '')
}
