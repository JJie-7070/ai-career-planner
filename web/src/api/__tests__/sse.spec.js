import { describe, it, expect } from 'vitest'
import { createSseParser } from '../sse'

describe('createSseParser', () => {
  it('兼容 CRLF 分隔并支持分片到达', () => {
    const events = []
    const parser = createSseParser((e) => events.push(e))
    parser.feed('data: {"type":"answer_delta","text":"你')
    parser.feed('好"}\r\n\r\ndata: {"type":"final_answer","text":"完成"}\r\n\r\n')
    expect(events).toEqual([
      { type: 'answer_delta', text: '你好' },
      { type: 'final_answer', text: '完成' },
    ])
  })

  it('忽略心跳、[DONE] 与非 JSON 行', () => {
    const events = []
    const parser = createSseParser((e) => events.push(e))
    parser.feed(': ping\n\ndata: [DONE]\n\ndata: not-json\n\ndata: {"type":"session","session_id":3}\n\n')
    expect(events).toEqual([{ type: 'session', session_id: 3 }])
  })

  it('flush 处理末尾无空行的完整事件', () => {
    const events = []
    const parser = createSseParser((e) => events.push(e))
    parser.feed('data: {"type":"final_answer","text":"ok"}')
    expect(events).toEqual([])
    parser.flush()
    expect(events).toEqual([{ type: 'final_answer', text: 'ok' }])
  })
})
