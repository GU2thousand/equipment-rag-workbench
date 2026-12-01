// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import AnswerChat from './AnswerChat'
import { streamEvents } from './api/answering'

vi.mock('./api/answering', { spy: true })

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

function startQuestion() {
  render(<AnswerChat question="测试问题" setQuestion={() => {}}>开始</AnswerChat>)
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
}

test('creates citation buttons only for validated source IDs', async () => {
  vi.mocked(streamEvents).mockImplementation(async (_question, _history, _signal, receive) => {
    receive('answer', {
      status: 'answered', answer: '结果 [c1] [c9]', missing: '',
      run_id: '1'.repeat(32),
      citations: [{ citation_id: 'c1', doc_id: 'd1', filename: '原件.pdf', locator: {}, text: '证据' }],
    })
  })
  startQuestion()
  expect(await screen.findByRole('button', { name: 'c1' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'c9' })).toBeNull()
})

test('ignores late events after stopping the active request', () => {
  let receive: Parameters<typeof streamEvents>[3] | undefined
  let signal: AbortSignal | undefined
  vi.mocked(streamEvents).mockImplementation(async (_question, _history, activeSignal, onEvent) => {
    receive = onEvent
    signal = activeSignal
    await new Promise<void>((resolve) => activeSignal.addEventListener('abort', () => resolve(), { once: true }))
  })
  startQuestion()
  act(() => receive?.('draft', { text: '{"answer":"当前' }))
  fireEvent.click(screen.getByRole('button', { name: '停止接收' }))
  act(() => receive?.('draft', { text: '迟到内容' }))
  expect(signal?.aborted).toBe(true)
  expect(screen.getByText('已停止接收')).toBeTruthy()
  expect(screen.queryByText('迟到内容', { exact: false })).toBeNull()
})

test('labels an unverified visual transcript in the source panel', async () => {
  vi.mocked(streamEvents).mockImplementation(async (_question, _history, _signal, receive) => {
    receive('answer', {
      status: 'answered', answer: '固定响应 [c1]', missing: '', run_id: '2'.repeat(32),
      citations: [{
        citation_id: 'c1', doc_id: 'fixture', filename: '测试图.png', locator: {}, text: '箭头从 A 指向 B',
        metadata: { source_kind: 'vision_transcript', unverified: true },
      }],
    })
  })
  startQuestion()
  expect(await screen.findByText('视觉转写，未经人工核验')).toBeTruthy()
})
