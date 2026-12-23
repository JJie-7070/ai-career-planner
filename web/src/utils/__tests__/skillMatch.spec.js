import { describe, expect, it } from 'vitest'
import { buildSkillMatcher } from '../skillMatch'

const profile = {
  专业技能: [
    'Java：熟练掌握 Java 基础、集合与并发编程，熟悉 Spring Boot、MyBatis-Plus',
    '数据库与中间件：熟悉 MySQL（索引、事务与慢查询优化）、Redis',
    '工程工具：Git、Maven、Docker、Linux 常用命令',
    '测试用例：计划确认掌握',
  ],
  项目经历: ['基于 Spring Boot 与 Vue3 的校园二手交易平台'],
  实习经历: [],
  证书清单: ['计算机三级（数据库技术）'],
}

describe('buildSkillMatcher', () => {
  it('Java 不应误命中 JavaScript', () => {
    const owns = buildSkillMatcher(profile)
    expect(owns('Java')).toBe(true)
    expect(owns('JavaScript')).toBe(false)
  })

  it('按技能名与词边界识别常见技能', () => {
    const owns = buildSkillMatcher(profile)
    expect(owns('MySQL')).toBe(true)
    expect(owns('Spring')).toBe(true)
    expect(owns('Linux')).toBe(true)
    expect(owns('测试用例')).toBe(true)
    expect(owns('Vue')).toBe(true)
    expect(owns('Python')).toBe(false)
    expect(owns('C++')).toBe(false)
  })

  it('SQL 可由 MySQL 等数据库技能别名命中', () => {
    const owns = buildSkillMatcher(profile)
    expect(owns('SQL')).toBe(true)
  })

  it('空画像不命中任何技能', () => {
    const owns = buildSkillMatcher({})
    expect(owns('Java')).toBe(false)
    expect(owns('')).toBe(false)
  })
})
