import { z } from 'zod'
import { answer, type Answer } from './schema.ts'

const delta = z.object({ text: z.string() })

export async function readAnswer(body: ReadableStream<Uint8Array>, onText: (text: string) => void): Promise<Answer> {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let buffer = ''
  let result: Answer | undefined
  try {
    while (true) {
      const part = await reader.read()
      if (part.done) {
        if (!result || (buffer + decoder.decode()).trim()) throw new Error('Incomplete answer stream')
        return result
      }
      buffer += decoder.decode(part.value, { stream: true })
      let divider = /\r?\n\r?\n/.exec(buffer)
      while (divider) {
        const lines = buffer.slice(0, divider.index).split(/\r?\n/)
        buffer = buffer.slice(divider.index + divider[0].length)
        const event = lines.find(line => line.startsWith('event:'))?.slice(6).trim()
        const payload = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5)).join('\n')
        if (result && (event || payload)) throw new Error('Unexpected data after the final decision')
        if (event === 'final') result = answer.parse(JSON.parse(payload))
        if (event === 'delta') onText(delta.parse(JSON.parse(payload)).text)
        if (event === 'error') throw new Error('Answer interrupted')
        divider = /\r?\n\r?\n/.exec(buffer)
      }
    }
  } catch (error) {
    await reader.cancel()
    throw error
  } finally {
    reader.releaseLock()
  }
}
