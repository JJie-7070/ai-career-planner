// 实时通话播报文本拼接：口语回应 + 下一题（与服务端 compose_spoken_text 保持一致）。
export function composeSpokenQuestion(reaction, question) {
  const r = String(reaction || '').trim().replace(/\s+/g, ' ')
  const q = String(question || '').trim().replace(/\s+/g, ' ')
  if (!r) return q
  let head = r
  if (!/[。！？!?…]$/.test(head)) head += '。'
  return q ? `${head} ${q}` : head
}
