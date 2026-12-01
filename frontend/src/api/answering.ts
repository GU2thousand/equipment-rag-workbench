export function allowedMarkers(text: string, ids: string[]) {
  return Array.from(text.matchAll(/\[(c\d+)\]/g), (match) => match[1]).filter((id) => ids.includes(id))
}

export function applyDraft(text: string, next: string, state: string) {
  return state === 'streaming' ? text + next : text
}

export async function streamEvents(question: string, history: { role: string; content: string }[],
  signal: AbortSignal, receive: (event: string, data: unknown) => void) {
  const response = await fetch('/api/ask/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question, history }),
    signal,
  })
  if (!response.ok || !response.body) throw new Error(`问答请求失败（HTTP ${response.status}）`)
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let terminal = false
  try {
    while (!signal.aborted) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let boundary = buffer.indexOf('\n\n')
      while (boundary >= 0) {
        const packet = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        const name = packet.split('\n').find((line) => line.startsWith('event: '))?.slice(7)
        const data = packet.split('\n').find((line) => line.startsWith('data: '))?.slice(6)
        if (name && data && !signal.aborted) {
          receive(name, JSON.parse(data))
          if (name === 'answer' || name === 'error') terminal = true
        }
        boundary = buffer.indexOf('\n\n')
      }
    }
    if (!terminal && !signal.aborted) throw new Error('问答连接中途断开')
  } finally {
    reader.releaseLock()
  }
}
