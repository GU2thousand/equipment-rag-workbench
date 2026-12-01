// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import App from './App'
import { streamEvents } from './api/answering'

vi.mock('./api/answering', { spy: true })
vi.mock('./api/health', () => ({ fetchHealth: async () => 'connected' }))

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  localStorage.clear()
  window.history.replaceState(null, '', '/')
})

test('switches workspace pages immediately and keeps Chinese answer text', async () => {
  window.history.replaceState(null, '', '/chat')
  vi.mocked(streamEvents).mockImplementation(async (_question, _history, _signal, receive) => {
    receive('answer', { status: 'answered', answer: '额定功率是 260 W。', missing: '',
      run_id: '1'.repeat(32), citations: [] })
  })
  render(<App />)
  expect(await screen.findByRole('heading', { name: '你好，有什么可以帮你？' })).toBeTruthy()
  fireEvent.change(screen.getByLabelText('界面语言'), { target: { value: 'en' } })
  expect(screen.getByRole('heading', { name: 'How can I help?' })).toBeTruthy()
  fireEvent.change(screen.getByRole('textbox', { name: 'Ask the knowledge base' }), { target: { value: 'What is the power rating?' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  expect(await screen.findByText('额定功率是 260 W。')).toBeTruthy()
  expect(vi.mocked(streamEvents).mock.calls[0][0]).toBe('What is the power rating?')
  fireEvent.change(screen.getByLabelText('Language'), { target: { value: 'zh' } })
  expect(screen.getByText('额定功率是 260 W。')).toBeTruthy()
  expect(screen.getByRole('link', { name: '质量评估' })).toBeTruthy()
})

test('restores English preference on a direct route and localizes navigation', async () => {
  localStorage.setItem('rag-ui-language', 'en')
  window.history.replaceState(null, '', '/eval')
  render(<App />)
  expect(await screen.findByRole('heading', { name: 'Evaluation' })).toBeTruthy()
  expect(screen.getByRole('link', { name: 'Retrieval debugger' })).toBeTruthy()
  expect(document.documentElement.lang).toBe('en')
})
