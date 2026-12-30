import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readAnswer } from '../lib/stream.ts'
import { answer, detail } from '../lib/schema.ts'
import { passRate } from '../lib/metrics.ts'
import { position } from '../lib/locator.ts'
import { consult, request, message } from '../lib/api.ts'

const binding = { document_id: '云溪-1', document_version: 'v2', chunk_id: 'c', citation_id: '1' }
const source = {
  ...binding, title: '书屋示例', document_number: '示例〔2025〕1号', block_id: 'a1',
  locator: { page_number: 2 }, quote: '示例段落',
}
const response = {
  status: 'answered', verified: true, answer: '中文回复', reason_code: 'OK',
  request_id: 'req', trace_id: 'trace', run_id: 'run', cache_status: 'disabled', degraded: [],
  claims: [{ ...binding, claim_id: 'cl', text: '示例段落' }], citations: [source],
  debug: { variants: [], intents: [], exclusions: [] }, candidates: [], timings_ms: {},
}

function stream(content) {
  return new ReadableStream({
    start(controller) {
      for (const byte of new TextEncoder().encode(content)) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  })
}

test('SSE preserves UTF-8 across chunks and returns only the final decision', async () => {
  const received = []
  const events = ': ping\r\n\r\nevent: meta\r\ndata: {}\r\n\r\n' +
    'event: delta\r\ndata: {"text":"中文"}\r\n\r\nevent: delta\ndata: {"text":"回复"}\n\n' +
    'event: final\ndata: ' + JSON.stringify(response) + '\n\n'
  const result = await readAnswer(stream(events), text => received.push(text))
  assert.deepEqual(received, ['中文', '回复'])
  assert.deepEqual(result, response)
})

test('partial, invalid or interrupted streams never become a final answer', async () => {
  for (const payload of ['delta\ndata: {"text":"片段"}', 'delta\ndata: {"text":9}', 'error\ndata: {}', 'final\ndata: {}']) {
    await assert.rejects(readAnswer(stream('event: ' + payload + '\n\n'), () => {}))
  }
})

test('unverified claims, mismatched versions and invalid identifiers fail closed', () => {
  for (const bad of [
    { ...response, status: 'refused' },
    { ...response, verified: false },
    { ...response, citations: [] },
    { ...response, citations: [{ ...source, document_version: 'v1' }] },
    { ...response, citations: [{ ...source, document_id: '../private' }] },
    { ...response, citations: [{ ...source, locator: { page_number: 0 } }] },
  ]) assert.equal(answer.safeParse(bad).success, false)
  const clarification = { ...response, status: 'clarify', claims: [], citations: [], verified: false }
  assert.equal(answer.parse(clarification).status, 'clarify')
  assert.equal(detail.safeParse({ document: null }).success, false)
})

test('locators keep source numbering and distinguish unknown pages from paragraph zero', () => {
  assert.equal(position({ page_number: 2, page_range: [1, 2] }), '第 2 页 · 跨页 1 至 2')
  assert.equal(position({ slide_number: 3 }), '幻灯片 3')
  assert.equal(position({ sheet_name: '政策', row: 5, cell_range: 'B5' }), '政策 · 第 5 行 · B5')
  assert.equal(position({ paragraph_index: 0 }), '第 1 段')
  assert.equal(position({}), '原文片段')
})

test('authentication is sent in headers only; rejected credentials expire and do not appear in the error', async t => {
  const session = { token: 'fixture', canPublish: false, expire: t.mock.fn() }
  const denied = new Response('private details', { status: 401 })
  const http = t.mock.method(globalThis, 'fetch', async () => denied)
  await assert.rejects(request('documents', session, {}), error => {
    assert.equal(message(error), '令牌无效或已过期，请重新验证身份。')
    return true
  })
  assert.equal(denied.bodyUsed, true)
  assert.equal(session.expire.mock.callCount(), 1)
  const [url, init] = http.mock.calls[0].arguments
  assert.equal(url, '/v1/documents')
  assert.equal(init.headers.get('authorization'), 'Bearer fixture')
  assert.equal(init.credentials, 'omit')
  assert.equal(init.cache, 'no-store')
  assert.equal(init.redirect, 'error')
})

test('anonymous consultation does not forward credentials or put questions in the URL', async t => {
  const final = 'event: final\ndata: ' + JSON.stringify(response) + '\n\n'
  const http = t.mock.method(globalThis, 'fetch', async () =>
    new Response(stream(final), { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } }))
  const query = { question: '申请材料', region: '云溪区', applicable_object: '', as_of: null }
  const result = await consult(query, null, new AbortController().signal, () => {})
  const [url, init] = http.mock.calls[0].arguments
  assert.equal(url, '/v1/ask/stream')
  assert.equal(init.headers.has('authorization'), false)
  assert.deepEqual(JSON.parse(init.body), { ...query, domain: 'civic' })
  assert.equal(result.status, 'answered')
})

test('a final event must complete its connection without cancelling the response', async () => {
  let sent = false
  let cancelled = false
  const open = new ReadableStream({
    async pull(controller) {
      if (!sent) {
        sent = true
        controller.enqueue(new TextEncoder().encode('event: final\ndata: ' + JSON.stringify(response) + '\n\n'))
        return
      }
      await new Promise(resolve => setTimeout(resolve, 10))
      if (!cancelled) controller.close()
    },
    cancel() { cancelled = true },
  })
  assert.equal((await readAnswer(open, () => {})).status, 'answered')
  assert.equal(cancelled, false)
})

test('multiple decisions and text after a final event are invalid', async () => {
  const final = 'event: final\ndata: ' + JSON.stringify(response) + '\n\n'
  await assert.rejects(readAnswer(stream(final + final), () => {}))
  await assert.rejects(readAnswer(stream(final + 'event: delta\ndata: {"text":"ignored"}\n\n'), () => {}))
})

test('evaluation preserves denominators and rounds exact halfway percentages up', () => {
  assert.equal(passRate(51, 80), '63.8%')
  assert.equal(passRate(29, 80), '36.3%')
  assert.equal(passRate(0, 0), '未测')
  assert.equal(passRate(0, 10), '0.0%')
})
