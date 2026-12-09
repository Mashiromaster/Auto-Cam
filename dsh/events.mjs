/** Normalize durable SDK events, preserving actual runtime outcomes. */
export function resultState(events) {
  const reason = events.filter(e => e.type === 'turn/end').at(-1)?.data?.reason
  const error = reason?.kind === 'error' ? String(reason.error?.message || reason.error || '模型请求失败')
    : reason?.kind === 'max-tokens' ? '模型输出达到 token 上限，请重试；若仍失败，请缩短建议内容。' : undefined
  return { ok: reason?.kind === 'completed', reason: reason?.kind || 'no_turn_end',
    error }
}

export function toolResults(event) {
  const message = event.data?.message
  // DSH 0.2.2: error identity is on the durable tool message itself.
  if (message?.role === 'tool' && typeof message.toolCallId === 'string' && typeof message.isError === 'boolean') {
    return [{ toolCallId: message.toolCallId, isError: message.isError }]
  }
  // Older SDK histories stored tool-result blocks inside message.content.
  return (message?.content || []).filter(b => b.type === 'tool-result' && typeof b.toolCallId === 'string')
    .map(b => ({ toolCallId: b.toolCallId, isError: !!b.isError }))
}
