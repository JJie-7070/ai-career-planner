// 语音能力适配（阶段 D + 升级）：浏览器 TTS + 本地 WAV 录音编码（16k 单声道）。
// ASR 在服务端走 DashScope Paraformer；前端只负责录音为 WAV 并上传，
// 不依赖任何额外前端依赖，录音文件不落库（服务端识别后即删）。
// 录音优先使用 AudioWorklet 采集 PCM，旧浏览器降级 ScriptProcessorNode。
import { ref } from 'vue'

// 浏览器 TTS 音色缓存：避免 Chromium getVoices() 顺序随机导致回退播报音色每次不同。
let preferredZhVoiceName = ''

const pickZhVoice = (list) => {
  const zhList = (list || []).filter((v) => (v.lang || '').toLowerCase().startsWith('zh'))
  if (!zhList.length) return null
  if (preferredZhVoiceName) {
    const cached = zhList.find((v) => v.name === preferredZhVoiceName)
    if (cached) return cached
  }
  const sorted = [...zhList].sort((a, b) => {
    const al = (a.lang || '').toLowerCase()
    const bl = (b.lang || '').toLowerCase()
    const ac = al === 'zh-cn' ? 0 : 1
    const bc = bl === 'zh-cn' ? 0 : 1
    if (ac !== bc) return ac - bc
    return String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN')
  })
  preferredZhVoiceName = sorted[0].name || ''
  return sorted[0]
}

export function useTts() {
  const supported = typeof window !== 'undefined' && !!window.speechSynthesis
  const speaking = ref(false)
  const available = ref(false)
  const voices = ref([])

  const loadVoices = () => {
    if (!supported) {
      available.value = false
      return
    }
    try {
      const list = window.speechSynthesis.getVoices?.() || []
      voices.value = list
      available.value = list.some((v) => (v.lang || '').toLowerCase().startsWith('zh'))
    } catch {
      available.value = false
    }
  }

  let voicesTimer = null
  if (supported) {
    loadVoices()
    try {
      window.speechSynthesis.addEventListener?.('voiceschanged', loadVoices)
    } catch { /* ignore */ }
    // 部分浏览器首次 getVoices 为空，延迟再取一次兜底
    voicesTimer = setTimeout(loadVoices, 1200)
  }

  const dispose = () => {
    if (voicesTimer) {
      clearTimeout(voicesTimer)
      voicesTimer = null
    }
    if (!supported) return
    try {
      window.speechSynthesis.removeEventListener?.('voiceschanged', loadVoices)
      window.speechSynthesis.cancel()
    } catch { /* ignore */ }
    speaking.value = false
  }

  let endHandler = null
  const finishSpeak = () => {
    speaking.value = false
    const cb = endHandler
    endHandler = null
    try { cb?.() } catch { /* ignore */ }
  }

  const speak = (text, opts = {}) => {
    if (!supported || !text || !available.value) {
      try { opts.onEnd?.() } catch { /* ignore */ }
      return
    }
    try {
      window.speechSynthesis.cancel()
      const utter = new SpeechSynthesisUtterance(String(text))
      utter.lang = 'zh-CN'
      utter.rate = 1.05
      const list = voices.value.length ? voices.value : window.speechSynthesis.getVoices?.() || []
      const zh = pickZhVoice(list)
      if (!zh) {
        available.value = false
        speaking.value = false
        try { opts.onEnd?.() } catch { /* ignore */ }
        return
      }
      utter.voice = zh
      endHandler = opts.onEnd || null
      utter.onend = finishSpeak
      utter.onerror = finishSpeak
      speaking.value = true
      window.speechSynthesis.speak(utter)
    } catch {
      finishSpeak()
    }
  }

  const stop = () => {
    if (!supported) {
      finishSpeak()
      return
    }
    try { window.speechSynthesis.cancel() } catch { /* ignore */ }
    finishSpeak()
  }

  return { supported, available, voices, speaking, speak, stop, refreshVoices: loadVoices, dispose }
}

// 实时字幕（P1，实验能力）：浏览器支持 Web Speech API 时在录音期间显示参考字幕，
// 最终作答文本仍以服务端 ASR 转写结果为准。
export function useLiveSpeech() {
  const SR =
    typeof window !== 'undefined'
      ? window.SpeechRecognition || window.webkitSpeechRecognition
      : null
  const supported = !!SR
  const text = ref('')
  let rec = null
  let active = false

  const start = () => {
    if (!supported || active) return
    try {
      rec = new SR()
      rec.lang = 'zh-CN'
      rec.continuous = true
      rec.interimResults = true
      rec.onresult = (e) => {
        let merged = ''
        for (let i = 0; i < e.results.length; i++) {
          merged += e.results[i][0]?.transcript || ''
        }
        text.value = merged.trim().slice(-200)
      }
      rec.onerror = () => { /* 实时字幕失败不影响录音与最终转写 */ }
      rec.onend = () => { active = false }
      active = true
      rec.start()
    } catch {
      active = false
      rec = null
    }
  }

  const stop = () => {
    try { rec?.stop() } catch { /* ignore */ }
    active = false
    rec = null
  }

  const clear = () => { text.value = '' }

  return { supported, text, start, stop, clear }
}

// Float32 采样 → 16k 单声道 16bit PCM WAV
export function encodeWav(chunks, sourceRate, targetRate = 16000) {
  let length = 0
  for (const c of chunks) length += c.length
  const merged = new Float32Array(length)
  let offset = 0
  for (const c of chunks) {
    merged.set(c, offset)
    offset += c.length
  }
  const ratio = sourceRate / targetRate
  const outLength = Math.max(1, Math.floor(merged.length / ratio))
  const pcm = new Int16Array(outLength)
  for (let i = 0; i < outLength; i++) {
    const pos = i * ratio
    const i0 = Math.floor(pos)
    const i1 = Math.min(merged.length - 1, i0 + 1)
    const frac = pos - i0
    const sample = merged[i0] * (1 - frac) + merged[i1] * frac
    const s = Math.max(-1, Math.min(1, sample))
    pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff
  }
  const buffer = new ArrayBuffer(44 + pcm.length * 2)
  const view = new DataView(buffer)
  const writeStr = (pos, str) => {
    for (let i = 0; i < str.length; i++) view.setUint8(pos + i, str.charCodeAt(i))
  }
  writeStr(0, 'RIFF')
  view.setUint32(4, 36 + pcm.length * 2, true)
  writeStr(8, 'WAVE')
  writeStr(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true) // PCM
  view.setUint16(22, 1, true) // mono
  view.setUint32(24, targetRate, true)
  view.setUint32(28, targetRate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  writeStr(36, 'data')
  view.setUint32(40, pcm.length * 2, true)
  const bytes = new Uint8Array(buffer)
  bytes.set(new Uint8Array(pcm.buffer), 44)
  return new Blob([bytes], { type: 'audio/wav' })
}

const WORKLET_CODE = `
class PcmCaptureProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const input = inputs[0];
    if (input && input[0] && input[0].length) {
      this.port.postMessage(input[0].slice());
    }
    return true;
  }
}
registerProcessor('pcm-capture-processor', PcmCaptureProcessor);
`

export function useWavRecorder() {
  const recording = ref(false)
  let ctx = null
  let stream = null
  let source = null
  let processor = null
  let chunks = []
  let startedAt = 0

  const supported = () => {
    if (typeof window === 'undefined' || typeof navigator === 'undefined') return false
    const AC = window.AudioContext || window.webkitAudioContext
    return !!(AC && navigator.mediaDevices && navigator.mediaDevices.getUserMedia)
  }

  const cleanup = () => {
    try {
      if (processor?.port) processor.port.onmessage = null
    } catch { /* ignore */ }
    try { processor?.disconnect() } catch { /* ignore */ }
    try { source?.disconnect() } catch { /* ignore */ }
    try { stream?.getTracks?.().forEach((t) => t.stop()) } catch { /* ignore */ }
    try { if (ctx && ctx.state !== 'closed') ctx.close() } catch { /* ignore */ }
    ctx = null; stream = null; source = null; processor = null
  }

  const start = async () => {
    if (recording.value) return
    if (!supported()) {
      throw new Error('当前浏览器不支持录音，请改用文本输入')
    }
    const AC = window.AudioContext || window.webkitAudioContext
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    })
    ctx = new AC()
    if (ctx.state === 'suspended') {
      try { await ctx.resume() } catch { /* ignore */ }
    }
    source = ctx.createMediaStreamSource(stream)
    chunks = []
    let useWorklet = false
    if (ctx.audioWorklet && typeof AudioWorkletNode !== 'undefined') {
      let workletUrl = null
      try {
        const blob = new Blob([WORKLET_CODE], { type: 'application/javascript' })
        workletUrl = URL.createObjectURL(blob)
        await ctx.audioWorklet.addModule(workletUrl)
        const node = new AudioWorkletNode(ctx, 'pcm-capture-processor', {
          numberOfInputs: 1,
          numberOfOutputs: 1,
          channelCount: 1,
        })
        node.port.onmessage = (e) => {
          if (recording.value && e.data) chunks.push(e.data)
        }
        source.connect(node)
        node.connect(ctx.destination)
        processor = node
        useWorklet = true
      } catch {
        useWorklet = false
      } finally {
        if (workletUrl) URL.revokeObjectURL(workletUrl)
      }
    }
    if (!useWorklet) {
      processor = ctx.createScriptProcessor(4096, 1, 1)
      processor.onaudioprocess = (e) => {
        if (!recording.value) return
        chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)))
      }
      source.connect(processor)
      processor.connect(ctx.destination)
    }
    startedAt = performance.now()
    recording.value = true
  }

  const stop = async () => {
    if (!recording.value && !ctx) return null
    recording.value = false
    const durationS = Math.max(0, (performance.now() - startedAt) / 1000)
    const sampleRate = ctx?.sampleRate || 16000
    const collected = chunks
    chunks = []
    cleanup()
    if (!collected.length) throw new Error('没有采集到录音内容，请检查麦克风权限')
    if (durationS < 0.3) throw new Error('录音时间太短，请完整说出你的回答')
    return { blob: encodeWav(collected, sampleRate, 16000), durationS: Math.round(durationS * 10) / 10 }
  }

  const cancel = () => {
    recording.value = false
    chunks = []
    cleanup()
  }

  return { recording, supported, start, stop, cancel }
}
