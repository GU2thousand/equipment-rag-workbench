import type { z } from 'zod'
import type { Session } from './schema.ts'
import { readAnswer } from './stream.ts'

const errors: Record<number, string> = {
  401: '令牌无效或已过期，请重新验证身份。',
  403: '当前身份没有此项权限。',
  404: '未找到可访问的资料，请检查文档和访问权限。',
  409: '此版本与已有文档冲突，请核对系列编号与版本号。',
  413: '文件过大，请选择不超过 5 MiB 的文件。',
  415: '暂不支持此文件格式。',
  422: '无法处理这次请求，请检查填写的内容或文件格式。',
  429: '请求过于频繁，请稍后再试。',
}

class RequestError extends Error {}

export function message(error: unknown): string {
  return error instanceof RequestError ? error.message : '未能收到完整结果，请检查连接后重试。'
}

export async function request(path: string, session: Session, init: RequestInit): Promise<Response> {
  const headers = new Headers(init.headers)
  if (session) headers.set('Authorization', 'Bearer ' + session.token)
  const response = await fetch('/v1/' + path, {
    ...init, headers, credentials: 'omit', cache: 'no-store', redirect: 'error',
  })
  if (!response.ok) {
    try {
      await response.arrayBuffer()
    } finally {
      if (response.status === 401 && !init.signal?.aborted) session?.expire()
    }
    throw new RequestError(errors[response.status] ?? '服务暂时不可用，请稍后重试。')
  }
  return response
}

export async function data<T>(path: string, session: Session, schema: z.ZodType<T>, init: RequestInit) {
  const result = await request(path, session, init)
  return schema.parse(await result.json())
}

export type Question = { question: string, region: string, applicable_object: string, as_of: string | null }

export async function consult(query: Question, session: Session, signal: AbortSignal, onText: (text: string) => void) {
  const result = await request('ask/stream', session, {
    signal,
    method: 'POST',
    headers: { Accept: 'text/event-stream', 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...query, domain: 'civic' }),
  })
  if (!result.body || !result.headers.get('Content-Type')?.startsWith('text/event-stream')) {
    throw new RequestError('问答服务没有返回有效的数据流，请重试。')
  }
  return readAnswer(result.body, onText)
}
