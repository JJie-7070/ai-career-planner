import { describe, expect, it } from 'vitest'
import { createVadGate } from '../vadGate.js'

const frame = (id) => new Int16Array([id])

describe('VAD 门控与端点判定', () => {
  it('静音阶段不上传，只保留预缓冲', () => {
    const gate = createVadGate()
    for (let i = 0; i < 5; i++) {
      const res = gate.step(frame(i), 0.1, i * 100)
      expect(res.upload).toHaveLength(0)
      expect(res.speechEnd).toBe(false)
    }
    const start = gate.step(frame(5), 0.9, 500)
    // 3 帧预缓冲 + 当前帧
    expect(start.upload.map((f) => f[0])).toEqual([2, 3, 4, 5])
    expect(start.speechActive).toBe(true)
  })

  it('语音持续时逐帧上传，结束后按拖尾与静音时长提交', () => {
    const gate = createVadGate()
    expect(gate.step(frame(1), 0.9, 0).upload).toHaveLength(1)
    expect(gate.step(frame(2), 0.9, 100).upload).toHaveLength(1)
    expect(gate.step(frame(3), 0.9, 200).upload).toHaveLength(1)
    expect(gate.step(frame(4), 0.9, 300).upload).toHaveLength(1)
    expect(gate.step(frame(5), 0.9, 400).upload).toHaveLength(1)
    // 拖尾 400ms 内仍上传
    expect(gate.step(frame(6), 0.1, 600).upload).toHaveLength(1)
    expect(gate.step(frame(7), 0.1, 900).upload).toHaveLength(0)
    // 未到 1.5 秒静音不提交，返回剩余时间
    const mid = gate.step(frame(8), 0.1, 1100)
    expect(mid.speechEnd).toBe(false)
    expect(mid.silenceRemainingMs).toBe(800)
    // 超过 1.5 秒静音提交
    const end = gate.step(frame(9), 0.1, 2000)
    expect(end.speechEnd).toBe(true)
    expect(end.speechActive).toBe(false)
  })

  it('极短语音抖动不触发说完了', () => {
    const gate = createVadGate()
    gate.step(frame(1), 0.9, 0)
    const end = gate.step(frame(2), 0.1, 1600)
    expect(end.speechEnd).toBe(false)
  })

  it('短语音（不足 400ms）结束后不提交', () => {
    const gate = createVadGate()
    gate.step(frame(1), 0.9, 0)
    gate.step(frame(2), 0.9, 100)
    gate.step(frame(3), 0.1, 200)
    const end = gate.step(frame(4), 0.1, 1800)
    expect(end.speechEnd).toBe(false)
  })

  it('reset 清空状态与预缓冲', () => {
    const gate = createVadGate()
    gate.step(frame(1), 0.9, 0)
    gate.reset()
    const res = gate.step(frame(2), 0.1, 100)
    expect(res.speechActive).toBe(false)
    expect(res.upload).toHaveLength(0)
  })
})
