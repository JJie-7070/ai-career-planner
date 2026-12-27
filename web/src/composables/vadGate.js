// 音频 VAD 门控与端点判定状态机（纯逻辑，便于单测）。
// 输入每帧的 VAD 概率，输出：需要上传的帧、是否触发说完了、剩余静音时间。

export const VAD_DEFAULTS = {
  threshold: 0.5,
  preRollFrames: 3,
  hangoverMs: 400,
  silenceEndMs: 1500,
  minSpeechMs: 400,
}

export function createVadGate(options = {}) {
  const cfg = { ...VAD_DEFAULTS, ...options }
  let speechActive = false
  let speechStartedAt = 0
  let lastSpeechAt = 0
  let preRoll = []

  const reset = () => {
    speechActive = false
    speechStartedAt = 0
    lastSpeechAt = 0
    preRoll = []
  }

  const step = (frame, prob, now) => {
    const isSpeech = Number(prob) >= cfg.threshold
    const upload = []
    let speechEnd = false
    let silenceRemainingMs = 0

    if (isSpeech) {
      if (!speechActive) {
        speechActive = true
        speechStartedAt = now
        upload.push(...preRoll, frame)
        preRoll = []
      } else {
        upload.push(frame)
      }
      lastSpeechAt = now
      return { upload, speechEnd, speechActive, silenceRemainingMs }
    }

    if (speechActive) {
      const duration = lastSpeechAt - speechStartedAt
      if (now - lastSpeechAt <= cfg.hangoverMs) {
        upload.push(frame)
      }
      const remaining = cfg.silenceEndMs - (now - lastSpeechAt)
      if (remaining <= 0) {
        speechEnd = duration >= cfg.minSpeechMs
        speechActive = false
        silenceRemainingMs = 0
      } else {
        silenceRemainingMs = Math.round(remaining)
      }
      return { upload, speechEnd, speechActive, silenceRemainingMs }
    }

    // 静音阶段只保留最近几帧作为预缓冲，不立即上传
    preRoll.push(frame)
    if (preRoll.length > cfg.preRollFrames) preRoll.shift()
    return { upload, speechEnd, speechActive, silenceRemainingMs }
  }

  return { step, reset }
}
