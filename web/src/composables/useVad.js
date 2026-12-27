// 前端 Silero VAD（ONNX Runtime Web / WASM）：16k 单声道，512 样本（32ms）一帧。
// 模型与 wasm 运行时放在 public/vad/ 下，本地加载不依赖外网；失败时由调用方回退能量 VAD。

const WINDOW_SIZE = 512
const CONTEXT_SIZE = 64
const INPUT_SIZE = WINDOW_SIZE + CONTEXT_SIZE
const SAMPLE_RATE = 16000
const MODEL_URL = '/vad/silero_vad.onnx'

export function isVadSupported() {
  return typeof window !== 'undefined' && typeof WebAssembly !== 'undefined' && typeof fetch === 'function'
}

export function createSileroVad() {
  let ort = null
  let session = null
  let state = new Float32Array(2 * 128)
  let context = new Float32Array(CONTEXT_SIZE)
  let pending = new Float32Array(0)
  let loading = null
  let failed = false

  const reset = () => {
    state = new Float32Array(2 * 128)
    context = new Float32Array(CONTEXT_SIZE)
    pending = new Float32Array(0)
  }

  const ensure = async () => {
    if (session) return true
    if (failed) return false
    if (loading) return loading
    loading = (async () => {
      try {
        ort = await import('onnxruntime-web/wasm')
        ort.env.wasm.wasmPaths = `${window.location.origin}/vad/`
        ort.env.wasm.numThreads = 1
        ort.env.wasm.simd = true
        session = await ort.InferenceSession.create(MODEL_URL, {
          executionProviders: ['wasm'],
          graphOptimizationLevel: 'all',
        })
        reset()
        return true
      } catch (err) {
        failed = true
        // 不阻塞通话：调用方检测到 null 会回退到能量 VAD
        console.warn('[vad] Silero VAD 加载失败，已回退能量检测', err?.message || err)
        return false
      }
    })()
    return loading
  }

  const runChunk = async (chunk) => {
    // 该 Silero 导出模型需要 64 样本上下文 + 512 样本当前帧（共 576）作为输入
    const inputData = new Float32Array(INPUT_SIZE)
    inputData.set(context, 0)
    inputData.set(chunk, CONTEXT_SIZE)
    const input = new ort.Tensor('float32', inputData, [1, INPUT_SIZE])
    const stateTensor = new ort.Tensor('float32', state, [2, 1, 128])
    const sr = new ort.Tensor('int64', BigInt64Array.from([BigInt(SAMPLE_RATE)]), [])
    const out = await session.run({ input, state: stateTensor, sr })
    const prob = Number(out.output?.data?.[0] ?? 0)
    if (out.stateN?.data) {
      state = new Float32Array(out.stateN.data)
    }
    context = chunk.slice(-CONTEXT_SIZE)
    return prob
  }

  const process = async (pcm16) => {
    if (!(await ensure())) return null
    try {
      const f32 = new Float32Array(pcm16.length)
      for (let i = 0; i < pcm16.length; i++) {
        f32[i] = pcm16[i] / 32768
      }
      const merged = new Float32Array(pending.length + f32.length)
      merged.set(pending, 0)
      merged.set(f32, pending.length)
      let offset = 0
      let maxProb = 0
      let count = 0
      while (offset + WINDOW_SIZE <= merged.length) {
        const chunk = merged.subarray(offset, offset + WINDOW_SIZE)
        const prob = await runChunk(chunk)
        maxProb = Math.max(maxProb, prob)
        count += 1
        offset += WINDOW_SIZE
      }
      pending = merged.slice(offset)
      return count ? maxProb : null
    } catch (err) {
      console.warn('[vad] Silero VAD 推理失败，本帧回退能量检测', err?.message || err)
      return null
    }
  }

  return {
    ensure,
    process,
    reset,
    get ready() {
      return !!session
    },
  }
}
