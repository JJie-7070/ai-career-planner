// 实时语音通话组合式函数：WebSocket 协议、麦克风采集与本地 VAD、播放队列、打断、降级与重连。
// 音频仅在内存中流转，不落盘；第三方密钥只在后端，前端仅持短期票据。
import { computed, onBeforeUnmount, ref } from 'vue'
import { getInterviewRealtimeTicket } from '../api'
import { useTts } from './useSpeech'
import { createSileroVad, isVadSupported } from './useVad'
import { createVadGate } from './vadGate'
import { composeSpokenQuestion } from './realtimeSpeech'

const TARGET_RATE = 16000
const FRAME_SECONDS = 0.1
const SPEECH_THRESHOLD = 0.022
const INTERRUPT_THRESHOLD = 0.055
const SILENCE_END_MS = 1500
const MIN_SPEECH_MS = 400
const INTERRUPT_HOLD_MS = 450
const POST_INTERRUPT_BUFFER_FRAMES = 30

const WORKLET_SOURCE = `
class CallPcmProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const input = inputs[0];
    if (input && input[0] && input[0].length) {
      this.port.postMessage(input[0].slice());
    }
    return true;
  }
}
registerProcessor('call-pcm-processor', CallPcmProcessor);
`

export function useRealtimeCall({ sessionId, studentId, wantFeedback = true, onFinished } = {}) {
  const tts = useTts()
  // 默认开口不打断（半双工），手动点击「打断播报」仍可随时打断；可在界面切换允许开口打断
  const halfDuplex = ref(true)
  const vad = isVadSupported() ? createSileroVad() : null
  const vadGate = createVadGate()
  let vadReady = false
  let vadInitStarted = false
  let vadChain = Promise.resolve()
  let noiseFloor = 0.01
  let browserTtsNoticeShown = false
  let awaitingPlaybackDone = false
  let playbackDoneSent = false

  const connecting = ref(false)
  const connected = ref(false)
  const reconnecting = ref(false)
  const phase = ref('idle') // 服务端阶段：listening / thinking / speaking / awaiting_finish / awaiting_next / evaluating / finished
  const seq = ref(null)
  const answered = ref(0)
  const total = ref(6)
  const maxSeconds = ref(60)
  const muted = ref(false)
  const closing = ref(false)
  const messages = ref([])
  const partialText = ref('')
  const errorInfo = ref(null)
  const noticeText = ref('')
  const micError = ref('')
  const micReady = ref(false)
  const audioLevel = ref(0)
  const playbackActive = ref(false)
  const browserSpeaking = ref(false)
  const callSeconds = ref(0)
  const sendingText = ref(false)
  const silenceRemainingMs = ref(0)

  const uiPhase = computed(() => {
    if (phase.value === 'finished') return 'finished'
    if (playbackActive.value || browserSpeaking.value) return 'speaking'
    if (phase.value === 'listening' && tts.speaking.value) return 'speaking'
    return phase.value
  })

  // ---------- 状态与消息 ----------

  let msgId = 0
  const pushMessage = (item) => {
    const m = { id: ++msgId, ...item }
    messages.value.push(m)
    return m
  }
  const findQuestion = (s) =>
    messages.value.find((m) => m.role === 'assistant' && m.kind === 'question' && m.seq === s)

  const clearError = () => {
    errorInfo.value = null
  }

  const applySessionState = (msg) => {
    const prevPhase = phase.value
    phase.value = msg.phase || phase.value
    if (msg.seq !== undefined) seq.value = msg.seq
    if (msg.answered !== undefined) answered.value = Number(msg.answered) || 0
    if (msg.total !== undefined) total.value = Number(msg.total) || total.value
    if (msg.max_seconds !== undefined) maxSeconds.value = Number(msg.max_seconds) || 60
    if (msg.muted !== undefined) muted.value = !!msg.muted
    if (msg.closing !== undefined) closing.value = !!msg.closing
    if (phase.value === 'listening') {
      if (prevPhase !== 'listening') {
        speechActive = false
        interruptLoudSince = 0
        silenceRemainingMs.value = 0
        vadGate.reset()
        if (vad) vad.reset()
      }
      if (postInterruptActive && postInterruptFrames.length && ws && ws.readyState === WebSocket.OPEN) {
        for (const frame of postInterruptFrames) ws.send(frame)
      }
      postInterruptFrames = []
      postInterruptActive = false
    }
    if (prevPhase !== 'listening' && phase.value !== 'listening') {
      postInterruptFrames = []
      postInterruptActive = false
      speechActive = false
      interruptLoudSince = 0
      silenceRemainingMs.value = 0
    }
  }

  // ---------- WebSocket ----------

  let ws = null
  let closedByUser = false
  let finished = false
  let fatalError = false
  let reconnectAttempts = 0
  let reconnectTimer = null
  let heartbeatTimer = null
  let callTimer = null
  let lastQuestionText = ''
  let currentSeq = null
  let initialStateSeen = false
  let pendingResumeNotice = ''

  const wsUrl = (path) => {
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    return `${proto}://${window.location.host}${path}`
  }

  const sendJson = (obj) => {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(obj))
      return true
    }
    return false
  }

  const resetPlaybackState = () => {
    awaitingPlaybackDone = false
    playbackDoneSent = false
  }

  // 本地音频队列全部播完后通知服务端，服务端再切 listening 并打开 ASR
  const maybeSendPlaybackDone = () => {
    if (!awaitingPlaybackDone || playbackDoneSent) return
    if (playbackActive.value || browserSpeaking.value) return
    if (phase.value !== 'speaking') return
    playbackDoneSent = true
    sendJson({ event: 'playback_done', seq: seq.value ?? currentSeq })
  }

  const stopHeartbeat = () => {
    if (heartbeatTimer) {
      clearInterval(heartbeatTimer)
      heartbeatTimer = null
    }
  }

  const startHeartbeat = () => {
    stopHeartbeat()
    heartbeatTimer = setInterval(() => {
      sendJson({ event: 'ping' })
    }, 20000)
  }

  const connect = async () => {
    if (closedByUser || finished) return
    connecting.value = true
    try {
      const ticket = await getInterviewRealtimeTicket(sessionId, studentId, wantFeedback ? 1 : 0)
      if (closedByUser || finished) return
      const socket = new WebSocket(wsUrl(ticket.ws_path))
      socket.binaryType = 'arraybuffer'
      ws = socket
      socket.onopen = () => {
        if (ws !== socket) return
        const wasReconnect = reconnectAttempts > 0
        connecting.value = false
        connected.value = true
        reconnecting.value = false
        reconnectAttempts = 0
        if (wasReconnect) pendingResumeNotice = '连接已恢复，继续当前题目。'
        startHeartbeat()
      }
      socket.onmessage = (ev) => {
        if (ws !== socket) return
        if (typeof ev.data === 'string') {
          try {
            handleMessage(JSON.parse(ev.data))
          } catch {
            /* 忽略无法解析的消息 */
          }
        } else if (ev.data instanceof ArrayBuffer) {
          enqueuePcm(ev.data)
        }
      }
      socket.onerror = () => {
        /* 统一由 onclose 处理重连/报错 */
      }
      socket.onclose = () => {
        if (ws !== socket) return
        connected.value = false
        stopHeartbeat()
        if (closedByUser || finished || fatalError) return
        scheduleReconnect()
      }
    } catch (err) {
      connecting.value = false
      connected.value = false
      if (closedByUser || finished) return
      if (err?.code === 'ERR_CANCELED' || err?.name === 'CanceledError') return
      const detail = err?.response?.data?.detail || '获取通话凭证失败，请检查网络后重试'
      if (reconnectAttempts < 2) {
        scheduleReconnect()
      } else {
        errorInfo.value = { code: 'ticket_failed', message: detail, recoverable: true, fallback: 'classic' }
      }
    }
  }

  const scheduleReconnect = () => {
    if (closedByUser || finished || fatalError) return
    if (reconnectAttempts >= 2) {
      reconnecting.value = false
      errorInfo.value = {
        code: 'connection_lost',
        message: '语音通话连接中断，已作答内容已保存，可改用文字/录音模式继续',
        recoverable: true,
        fallback: 'classic',
      }
      return
    }
    reconnectAttempts += 1
    reconnecting.value = true
    if (reconnectTimer) clearTimeout(reconnectTimer)
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null
      connect()
    }, 800 * reconnectAttempts)
  }

  const handleMessage = (msg) => {
    const event = msg.event
    if (event === 'session_state') {
      applySessionState(msg)
      if (!initialStateSeen) {
        initialStateSeen = true
        if (
          Number(msg.answered) > 0 &&
          msg.status !== 'finished' &&
          msg.phase !== 'evaluating' &&
          msg.phase !== 'finished'
        ) {
          pushMessage({
            role: 'system',
            kind: 'notice',
            text: `已恢复当前面试（已完成 ${msg.answered} 题），继续当前题目。`,
          })
        }
      }
      if (pendingResumeNotice) {
        pushMessage({ role: 'system', kind: 'notice', text: pendingResumeNotice })
        pendingResumeNotice = ''
      }
      return
    }
    if (event === 'asr_partial') {
      partialText.value = msg.text || ''
      if (noticeText.value && partialText.value) noticeText.value = ''
      return
    }
    if (event === 'asr_final') {
      const text = msg.text || ''
      partialText.value = ''
      if (text) {
        const seqNo = seq.value ?? currentSeq
        const exists = messages.value.some(
          (m) => m.role === 'user' && m.seq === seqNo && m.kind === 'answer' && m.text === text
        )
        if (!exists) pushMessage({ role: 'user', kind: 'answer', seq: seqNo, text, saved: false })
      }
      return
    }
    if (event === 'question') {
      currentSeq = msg.seq
      seq.value = msg.seq
      const reaction = msg.reaction || ''
      lastQuestionText = composeSpokenQuestion(reaction, msg.question || '')
      closing.value = false
      noticeText.value = ''
      resetPlaybackState()
      speechActive = false
      silenceRemainingMs.value = 0
      vadGate.reset()
      if (vad) vad.reset()
      if (errorInfo.value?.fallback === 'retry_next') errorInfo.value = null
      const existed = findQuestion(msg.seq)
      if (existed) {
        existed.text = msg.question || ''
        existed.reaction = reaction
        existed.meta = {
          question_type: msg.question_type || '',
          focus: msg.focus || '',
          is_followup: !!msg.is_followup,
        }
      } else {
        pushMessage({
          role: 'assistant',
          kind: 'question',
          seq: msg.seq,
          reaction,
          text: msg.question || '',
          meta: {
            question_type: msg.question_type || '',
            focus: msg.focus || '',
            is_followup: !!msg.is_followup,
          },
        })
      }
      return
    }
    if (event === 'audio_end') {
      awaitingPlaybackDone = true
      playbackDoneSent = false
      const fallbackText = msg.fallback_text || lastQuestionText
      if (msg.fallback && fallbackText) {
        stopPlayback()
        tts.stop()
        browserSpeaking.value = true
        if (!browserTtsNoticeShown) {
          browserTtsNoticeShown = true
          noticeText.value = '实时语音播报暂不可用，已切换为系统播报'
        }
        tts.speak(fallbackText, {
          onEnd: () => {
            browserSpeaking.value = false
            maybeSendPlaybackDone()
          },
        })
      } else {
        maybeSendPlaybackDone()
      }
      return
    }
    if (event === 'closing') {
      closing.value = true
      if (msg.text) pushMessage({ role: 'system', kind: 'notice', text: msg.text })
      return
    }
    if (event === 'turn_saved') {
      if (msg.answered !== undefined) answered.value = Number(msg.answered) || 0
      if (msg.total !== undefined) total.value = Number(msg.total) || total.value
      const target = [...messages.value]
        .reverse()
        .find((m) => m.role === 'user' && m.kind === 'answer' && m.seq === msg.seq)
      if (target) {
        target.saved = true
        target.skipped = !!msg.skipped
        target.duration = Number(msg.duration_s || 0)
      }
      return
    }
    if (event === 'feedback') {
      if (msg.feedback && !messages.value.some((m) => m.role === 'feedback' && m.seq === msg.seq)) {
        pushMessage({ role: 'feedback', kind: 'feedback', seq: msg.seq, feedback: msg.feedback })
      }
      return
    }
    if (event === 'evaluation_ready') {
      finished = true
      phase.value = 'finished'
      stopHeartbeat()
      stopPlayback()
      stopCapture()
      tts.stop()
      if (ws) {
        try { ws.close() } catch { /* ignore */ }
        ws = null
      }
      if (typeof onFinished === 'function' && msg.session) onFinished(msg.session)
      return
    }
    if (event === 'error') {
      handleError(msg)
      return
    }
  }

  const handleError = (msg) => {
    const code = msg.code || ''
    const message = msg.message || '出现异常，请重试'
    const fallback = msg.fallback || ''
    if (
      code === 'tts_unavailable' ||
      code === 'tts_failed' ||
      code === 'asr_empty' ||
      code === 'asr_unusable' ||
      code === 'turn_too_long'
    ) {
      noticeText.value = message
      return
    }
    if (code === 'asr_unavailable' || code === 'asr_push_failed' || code === 'asr_error') {
      noticeText.value = message
      return
    }
    if (code === 'next_question_failed') {
      errorInfo.value = { code, message, recoverable: true, fallback: fallback || 'retry_next' }
      return
    }
    if (code === 'invalid_ticket' || code === 'session_invalid' || code === 'internal_error' || code === 'load_failed') {
      fatalError = true
      errorInfo.value = { code, message, recoverable: false, fallback: '' }
      return
    }
    if (code === 'busy') {
      noticeText.value = message
      return
    }
    errorInfo.value = { code, message, recoverable: msg.recoverable !== false, fallback }
  }

  // ---------- 音频采集（AudioWorklet + 本地 VAD） ----------

  let captureCtx = null
  let captureStream = null
  let captureSource = null
  let captureNode = null
  let captureDisposed = false
  let frameBuf = null
  let frameFill = 0
  let frameSamples = 0
  let sourceRate = 48000
  let speechActive = false
  let speechStartedAt = 0
  let lastLoudAt = 0
  let interruptLoudSince = 0
  let postInterruptActive = false
  let postInterruptFrames = []

  const stopCapture = () => {
    captureDisposed = true
    try { if (captureNode?.port) captureNode.port.onmessage = null } catch { /* ignore */ }
    try { captureNode?.disconnect() } catch { /* ignore */ }
    try { captureSource?.disconnect() } catch { /* ignore */ }
    try { captureStream?.getTracks?.().forEach((t) => t.stop()) } catch { /* ignore */ }
    try { if (captureCtx && captureCtx.state !== 'closed') captureCtx.close() } catch { /* ignore */ }
    captureCtx = null
    captureStream = null
    captureSource = null
    captureNode = null
    frameBuf = null
    frameFill = 0
    micReady.value = false
    audioLevel.value = 0
    vadGate.reset()
    if (vad) vad.reset()
  }

  const captureSupported = () =>
    typeof window !== 'undefined' &&
    !!window.AudioContext &&
    !!navigator?.mediaDevices?.getUserMedia

  const ensureCapture = async () => {
    if (micReady.value || captureDisposed) return
    if (!captureSupported()) {
      micError.value = '当前浏览器不支持麦克风采集，可直接输入文字作答或改用文字/录音模式'
      return
    }
    try {
      captureStream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      })
      const AC = window.AudioContext || window.webkitAudioContext
      captureCtx = new AC()
      if (captureCtx.state === 'suspended') {
        try { await captureCtx.resume() } catch { /* ignore */ }
      }
      sourceRate = captureCtx.sampleRate || 48000
      frameSamples = Math.max(1, Math.round(sourceRate * FRAME_SECONDS))
      frameBuf = new Float32Array(frameSamples)
      frameFill = 0
      captureSource = captureCtx.createMediaStreamSource(captureStream)
      let useWorklet = false
      if (captureCtx.audioWorklet && typeof AudioWorkletNode !== 'undefined') {
        let url = null
        try {
          const blob = new Blob([WORKLET_SOURCE], { type: 'application/javascript' })
          url = URL.createObjectURL(blob)
          await captureCtx.audioWorklet.addModule(url)
          const node = new AudioWorkletNode(captureCtx, 'call-pcm-processor', {
            numberOfInputs: 1,
            numberOfOutputs: 1,
            channelCount: 1,
          })
          node.port.onmessage = (e) => {
            if (e.data) onPcmBlock(e.data)
          }
          captureSource.connect(node)
          node.connect(captureCtx.destination)
          captureNode = node
          useWorklet = true
        } catch {
          useWorklet = false
        } finally {
          if (url) URL.revokeObjectURL(url)
        }
      }
      if (!useWorklet) {
        captureNode = captureCtx.createScriptProcessor(4096, 1, 1)
        captureNode.onaudioprocess = (e) => {
          onPcmBlock(new Float32Array(e.inputBuffer.getChannelData(0)))
        }
        captureSource.connect(captureNode)
        captureNode.connect(captureCtx.destination)
      }
      micError.value = ''
      micReady.value = true
      initVad()
    } catch (err) {
      micError.value = '无法使用麦克风（可能未授权或被占用），可直接输入文字作答或改用文字/录音模式'
      stopCapture()
    }
  }

  const onPcmBlock = (block) => {
    if (!frameBuf || captureDisposed) return
    let offset = 0
    while (offset < block.length) {
      const n = Math.min(block.length - offset, frameSamples - frameFill)
      frameBuf.set(block.subarray(offset, offset + n), frameFill)
      frameFill += n
      offset += n
      if (frameFill >= frameSamples) {
        processFrame(frameBuf, sourceRate)
        frameFill = 0
      }
    }
  }

  const downsampleFrame = (frame, rate) => {
    const ratio = rate / TARGET_RATE
    const outLen = Math.max(1, Math.floor(frame.length / ratio))
    const out = new Int16Array(outLen)
    let energy = 0
    for (let i = 0; i < outLen; i++) {
      const pos = i * ratio
      const i0 = Math.floor(pos)
      const i1 = Math.min(frame.length - 1, i0 + 1)
      const frac = pos - i0
      const s = Math.max(-1, Math.min(1, frame[i0] * (1 - frac) + frame[i1] * frac))
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff
      energy += s * s
    }
    return { pcm: out, rms: Math.sqrt(energy / outLen) }
  }

  const canStreamNow = () =>
    phase.value === 'listening' &&
    !muted.value &&
    !playbackActive.value &&
    !browserSpeaking.value &&
    !postInterruptActive

  const initVad = () => {
    if (!vad || vadInitStarted) return
    vadInitStarted = true
    vad.ensure()
      .then((ok) => {
        vadReady = !!ok
      })
      .catch(() => {
        vadReady = false
      })
  }

  const sendPcmFrame = (pcm) => {
    if (!canStreamNow()) return
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(pcm.buffer)
  }

  const handleEnergyFrame = (pcm, rms, now) => {
    sendPcmFrame(pcm)
    if (rms > SPEECH_THRESHOLD) {
      if (!speechActive) {
        speechActive = true
        speechStartedAt = now
      }
      lastLoudAt = now
      silenceRemainingMs.value = 0
    } else if (speechActive) {
      if (now - speechStartedAt < MIN_SPEECH_MS) {
        silenceRemainingMs.value = 0
      } else {
        // 停顿计时：界面提示剩余自动提交时间，继续说话会清零
        const remaining = SILENCE_END_MS - (now - lastLoudAt)
        if (remaining <= 0) {
          speechActive = false
          silenceRemainingMs.value = 0
          sendJson({ event: 'speech_end' })
        } else {
          silenceRemainingMs.value = Math.round(remaining)
        }
      }
    }
  }

  const handleVadFrame = async (pcm, rms, now) => {
    if (!vad) return
    const prob = await vad.process(pcm)
    if (prob == null) {
      handleEnergyFrame(pcm, rms, now)
      return
    }
    if (prob < 0.3) {
      noiseFloor = Math.min(0.2, Math.max(0.002, noiseFloor * 0.95 + rms * 0.05))
    }
    if (!canStreamNow()) return
    const result = vadGate.step(pcm, prob, now)
    for (const f of result.upload || []) sendPcmFrame(f)
    speechActive = result.speechActive
    silenceRemainingMs.value = result.silenceRemainingMs
    if (result.speechEnd) {
      speechActive = false
      silenceRemainingMs.value = 0
      if (phase.value === 'listening') sendJson({ event: 'speech_end' })
    }
  }

  const processFrame = (frame, rate) => {
    const { pcm, rms } = downsampleFrame(frame, rate)
    audioLevel.value = Math.min(1, rms * 8)
    const now = performance.now()

    // 打断后的待发缓冲（播报已本地停止，此刻采集的是用户真实开口）
    if (postInterruptActive) {
      if (muted.value) return
      const copy = pcm.buffer.slice(0)
      postInterruptFrames.push(copy)
      if (postInterruptFrames.length > POST_INTERRUPT_BUFFER_FRAMES) postInterruptFrames.shift()
      if (phase.value === 'listening' && ws && ws.readyState === WebSocket.OPEN) {
        for (const f of postInterruptFrames) ws.send(f)
        postInterruptFrames = []
        postInterruptActive = false
      }
      return
    }

    if (phase.value === 'thinking' || phase.value === 'evaluating') {
      speechActive = false
      silenceRemainingMs.value = 0
      return
    }

    if (phase.value === 'speaking' || playbackActive.value || browserSpeaking.value) {
      // 播报期间不上传音频（避免录入面试官语音）；默认半双工不自动打断，开启“允许开口打断”后才检测
      speechActive = false
      silenceRemainingMs.value = 0
      const canInterrupt = !halfDuplex.value && !muted.value && phase.value === 'speaking'
      if (canInterrupt) {
        const adaptiveThreshold = Math.max(INTERRUPT_THRESHOLD, noiseFloor * 3.5)
        if (rms > adaptiveThreshold) {
          if (!interruptLoudSince) interruptLoudSince = now
          else if (now - interruptLoudSince >= INTERRUPT_HOLD_MS) triggerInterrupt()
        } else {
          interruptLoudSince = 0
        }
      } else {
        interruptLoudSince = 0
      }
      return
    }

    if (!canStreamNow()) {
      speechActive = false
      silenceRemainingMs.value = 0
      return
    }

    if (vadReady && vad) {
      const frameCopy = new Int16Array(pcm)
      vadChain = vadChain.then(() => handleVadFrame(frameCopy, rms, now)).catch(() => {})
      return
    }

    if (!speechActive) {
      noiseFloor = Math.min(0.2, Math.max(0.002, noiseFloor * 0.95 + rms * 0.05))
    }
    handleEnergyFrame(pcm, rms, now)
  }

  // ---------- 播放队列（服务端流式 TTS，24k PCM S16LE） ----------

  let playCtx = null
  let nextPlayTime = 0
  const activeSources = new Set()

  const ensurePlayCtx = () => {
    if (!playCtx) {
      const AC = window.AudioContext || window.webkitAudioContext
      try {
        playCtx = new AC({ sampleRate: 24000 })
      } catch {
        playCtx = new AC()
      }
    }
    if (playCtx.state === 'suspended') {
      try { playCtx.resume() } catch { /* ignore */ }
    }
    return playCtx
  }

  const enqueuePcm = (arrayBuffer) => {
    if (!arrayBuffer || !arrayBuffer.byteLength) return
    try {
      const ctx = ensurePlayCtx()
      const i16 = new Int16Array(arrayBuffer)
      if (!i16.length) return
      // 服务端 TTS 固定为 24k PCM；缓冲区必须按 24000 创建，由浏览器重采样到实际上下文采样率
      const f32 = new Float32Array(i16.length)
      for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768
      const buffer = ctx.createBuffer(1, f32.length, 24000)
      buffer.copyToChannel(f32, 0)
      const src = ctx.createBufferSource()
      src.buffer = buffer
      src.connect(ctx.destination)
      const startAt = Math.max(ctx.currentTime + 0.03, nextPlayTime)
      nextPlayTime = startAt + buffer.duration
      activeSources.add(src)
      playbackActive.value = true
      src.onended = () => {
        activeSources.delete(src)
        if (!activeSources.size) {
          playbackActive.value = false
          nextPlayTime = 0
          maybeSendPlaybackDone()
        }
      }
      src.start(startAt)
    } catch {
      /* 播放环境异常不阻塞文字对话 */
    }
  }

  const stopPlayback = () => {
    for (const src of activeSources) {
      try {
        src.onended = null
        src.stop()
      } catch { /* ignore */ }
    }
    activeSources.clear()
    nextPlayTime = 0
    playbackActive.value = false
  }

  // ---------- 控制动作 ----------

  function triggerInterrupt() {
    // 仅服务端仍在播报（含本地播放尾段）时允许打断；listening 阶段绝不本地切断播放
    if (phase.value !== 'speaking') return
    stopPlayback()
    tts.stop()
    browserSpeaking.value = false
    interruptLoudSince = 0
    speechActive = false
    silenceRemainingMs.value = 0
    awaitingPlaybackDone = false
    playbackDoneSent = true
    postInterruptFrames = []
    postInterruptActive = true
    vadGate.reset()
    if (vad) vad.reset()
    sendJson({ event: 'interrupt' })
  }

  const sendInterrupt = () => triggerInterrupt()

  const stopLocalPlayback = () => {
    stopPlayback()
    tts.stop()
    browserSpeaking.value = false
    postInterruptFrames = []
    postInterruptActive = false
    silenceRemainingMs.value = 0
    resetPlaybackState()
  }

  const sendSpeechEnd = () => {
    if (phase.value !== 'listening') return
    speechActive = false
    silenceRemainingMs.value = 0
    vadGate.reset()
    if (vad) vad.reset()
    sendJson({ event: 'speech_end' })
  }

  const sendSkip = () => {
    speechActive = false
    silenceRemainingMs.value = 0
    stopLocalPlayback()
    sendJson({ event: 'skip' })
  }

  const sendText = (text) => {
    const value = String(text || '').trim()
    if (!value) return false
    speechActive = false
    silenceRemainingMs.value = 0
    stopLocalPlayback()
    return sendJson({ event: 'text_submit', text: value })
  }

  const sendFinish = () => {
    stopLocalPlayback()
    return sendJson({ event: 'finish' })
  }

  const sendNext = () => sendJson({ event: 'next' })

  const toggleMute = () => {
    muted.value = !muted.value
    if (muted.value) {
      speechActive = false
      silenceRemainingMs.value = 0
      vadGate.reset()
      if (vad) vad.reset()
    }
    sendJson({ event: 'mute', muted: muted.value })
  }

  const toggleHalfDuplex = () => {
    halfDuplex.value = !halfDuplex.value
  }

  const retryCapture = async () => {
    micError.value = ''
    captureDisposed = false
    await ensureCapture()
  }

  // ---------- 启停 ----------

  const start = async () => {
    closedByUser = false
    finished = false
    fatalError = false
    reconnectAttempts = 0
    callSeconds.value = 0
    if (callTimer) clearInterval(callTimer)
    callTimer = setInterval(() => {
      callSeconds.value += 1
    }, 1000)
    // 首帧播放/采集需要用户手势解锁；进入通话页即尝试启动
    initVad()
    await Promise.allSettled([ensureCapture(), connect()])
  }

  const dispose = () => {
    closedByUser = true
    stopHeartbeat()
    if (reconnectTimer) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
    if (callTimer) {
      clearInterval(callTimer)
      callTimer = null
    }
    stopPlayback()
    stopCapture()
    tts.stop()
    browserSpeaking.value = false
    if (ws) {
      try { ws.close() } catch { /* ignore */ }
      ws = null
    }
    connected.value = false
    connecting.value = false
    reconnecting.value = false
  }

  onBeforeUnmount(dispose)

  return {
    // 状态
    connecting,
    connected,
    reconnecting,
    phase,
    uiPhase,
    seq,
    answered,
    total,
    maxSeconds,
    muted,
    halfDuplex,
    closing,
    messages,
    partialText,
    errorInfo,
    noticeText,
    micError,
    micReady,
    audioLevel,
    playbackActive,
    browserSpeaking,
    callSeconds,
    sendingText,
    silenceRemainingMs,
    ttsAvailable: tts.available,
    // 动作
    start,
    dispose,
    sendSpeechEnd,
    sendInterrupt,
    sendSkip,
    sendText,
    sendFinish,
    sendNext,
    toggleMute,
    toggleHalfDuplex,
    retryCapture,
    clearError,
  }
}
