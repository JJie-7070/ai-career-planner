// SSE 解析工具（从 AgentPanel.vue 抽取）：兼容 sse-starlette 在 Windows 下的 CRLF 事件分隔。
// createSseParser 为纯增量解析器（可单测）；readSse 封装 fetch Response 的流式读取。

export function createSseParser(onEvent) {
  let buffer = ''
  const handleBlock = (block) => {
    for (const line of block.split(/\r?\n/)) {
      if (!line.startsWith('data:')) continue
      const data = line.slice(5).trim()
      if (!data || data === '[DONE]') continue
      try {
        onEvent(JSON.parse(data))
      } catch {
        /* 忽略非 JSON 心跳 */
      }
    }
  }
  const feed = (chunk) => {
    buffer += chunk
    const blocks = buffer.split(/\r?\n\r?\n/)
    buffer = blocks.pop() || ''
    for (const block of blocks) handleBlock(block)
  }
  const flush = () => {
    if (buffer.trim()) handleBlock(buffer)
    buffer = ''
  }
  return { feed, flush }
}

export async function readSse(resp, onEvent) {
  const parser = createSseParser(onEvent)
  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    parser.feed(decoder.decode(value, { stream: true }))
  }
  parser.feed(decoder.decode())
  parser.flush()
}
