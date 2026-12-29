import { describe, it, expect } from 'vitest'
import { cleanCode, confirmDesc, formatArgs, planTitle, renderMd, routeLabel, stripStreamTail, toolLabel } from '../agentFormat'

describe('agentFormat', () => {
  it('stripStreamTail 隐藏尾部后续操作块与部分前缀', () => {
    expect(stripStreamTail('正文【后续操作】\n```json\n{}```')).toBe('正文')
    expect(stripStreamTail('正文【后续')).toBe('正文')
    expect(stripStreamTail('普通正文')).toBe('普通正文')
  })

  it('labels 与参数格式化', () => {
    expect(toolLabel('run_match')).toBe('匹配并生成生涯规划')
    expect(confirmDesc('run_match')).toContain('匹配结果与生涯规划')
    expect(toolLabel('unknown_tool')).toBe('处理请求')
    expect(routeLabel('/match?match_id=1')).toBe('生涯报告')
    expect(formatArgs({ job_keyword: 'Java', mode: 'general' })).toBe('岗位：Java ｜ 类型：综合面')
  })

  it('全流程新工具标签、确认描述与参数格式化', () => {
    expect(toolLabel('create_plan')).toBe('生成成长计划')
    expect(toolLabel('update_profile_from_text')).toBe('补充画像信息')
    expect(toolLabel('remove_profile_skill')).toBe('移除画像技能')
    expect(toolLabel('create_profile_from_upload')).toBe('上传简历生成画像')
    expect(confirmDesc('create_plan')).toContain('成长计划')
    expect(confirmDesc('update_profile_from_text')).toContain('不改动五维与竞争力')
    expect(confirmDesc('optimize_resume')).toContain('仅供参考')
    expect(confirmDesc('optimize_resume')).toContain('核对')
    expect(confirmDesc('remove_profile_skill')).toContain('移除该技能')
    expect(formatArgs({ skill: 'BI' })).toBe('技能：BI')
    const matrixDesc = confirmDesc('refresh_direction_matrix')
    expect(matrixDesc).toContain('方向推荐')
    expect(matrixDesc).not.toContain('本地')
    expect(matrixDesc).not.toContain('AI')
    expect(formatArgs({ job_keyword: 'Java', weekly_hours: 12 })).toContain('每周：12 小时')
    expect(formatArgs({ text: '我熟悉 Docker，做过课程项目' })).toContain('补充内容：')
    expect(formatArgs({ mode: 'new' })).toBe('')
    expect(formatArgs({ task_id: 9, title: '补齐 MySQL 索引', status: 'done' }))
      .toContain('任务：补齐 MySQL 索引')
    expect(formatArgs({ task_id: 9, 事项: '这是非常非常长的一段任务说明文字用于验证截断展示效果' }))
      .toContain('任务：')
  })

  it('planTitle 剥离来源与小时数后缀', () => {
    expect(planTitle('Java 后端方向成长计划（来自匹配短板）')).toBe('Java 后端方向成长计划')
    expect(planTitle('前端成长计划（每周约 10 小时）（来自报告行动计划）')).toBe('前端成长计划')
    expect(planTitle('')).toBe('')
  })

  it('cleanCode 去除内部岗位编码与工具名', () => {
    const out = cleanCode('CCL12345678 使用 get_match_history 查询')
    expect(out).not.toContain('CCL12345678')
    expect(out).toContain('匹配历史')
    expect(out).not.toContain('get_match_history')
  })

  it('renderMd 保留站内链接并净化脚本', () => {
    const html = renderMd('查看 [证据链](/match?match_id=1&job_code=CC12345678)\n<script>alert(1)</script>')
    expect(html).toContain('/match?match_id=1')
    expect(html).not.toContain('<script')
  })
})
