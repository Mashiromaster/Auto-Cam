/** Normalize durable SDK events, preserving actual runtime outcomes. */
export function resultState(events) {
  const reason = events.filter(e => e.type === 'turn/end').at(-1)?.data?.reason
  return { ok: reason?.kind === 'completed', reason: reason?.kind || 'no_turn_end',
    error: reason?.kind === 'error' ? String(reason.error?.message || reason.error || '模型请求失败') : undefined }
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
