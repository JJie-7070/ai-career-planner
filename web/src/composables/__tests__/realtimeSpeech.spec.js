import { describe, expect, it } from 'vitest'
import { composeSpokenQuestion } from '../realtimeSpeech.js'

describe('面试官播报文本拼接', () => {
  it('口语回应与题目之间补句号并拼接', () => {
    expect(composeSpokenQuestion('你提到用 Redis 做缓存，思路是对的', '缓存穿透怎么处理？')).toBe(
      '你提到用 Redis 做缓存，思路是对的。 缓存穿透怎么处理？'
    )
  })

  it('已有句末标点时不重复添加', () => {
    expect(composeSpokenQuestion('你刚才的回答很具体。', '下一题是什么？')).toBe(
      '你刚才的回答很具体。 下一题是什么？'
    )
  })

  it('没有回应时只播报题目', () => {
    expect(composeSpokenQuestion('', '请介绍一下你的项目')).toBe('请介绍一下你的项目')
    expect(composeSpokenQuestion('   ', '请介绍一下你的项目')).toBe('请介绍一下你的项目')
  })

  it('清理多余空白', () => {
    expect(composeSpokenQuestion('  你提到   Redis  ', '  缓存怎么设计？ ')).toBe(
      '你提到 Redis。 缓存怎么设计？'
    )
  })
})
