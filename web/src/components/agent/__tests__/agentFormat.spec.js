import { describe, it, expect } from 'vitest'
import { cleanCode, formatArgs, renderMd, routeLabel, stripStreamTail, toolLabel } from '../agentFormat'

describe('agentFormat', () => {
  it('stripStreamTail 隐藏尾部后续操作块与部分前缀', () => {
    expect(stripStreamTail('正文【后续操作】\n```json\n{}```')).toBe('正文')
    expect(stripStreamTail('正文【后续')).toBe('正文')
    expect(stripStreamTail('普通正文')).toBe('普通正文')
  })

  it('labels 与参数格式化', () => {
    expect(toolLabel('run_match')).toBe('人岗匹配')
    expect(toolLabel('unknown_tool')).toBe('处理请求')
    expect(routeLabel('/match?match_id=1')).toBe('人岗匹配')
    expect(formatArgs({ job_keyword: 'Java', mode: 'general' })).toBe('岗位：Java ｜ 类型：综合面')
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
