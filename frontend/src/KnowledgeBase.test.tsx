// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import KnowledgeBase from './KnowledgeBase'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

test('renders each status from the documents response', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json([
    { doc_id: 'a', filename: 'one.csv', format: 'csv', status: 'uploaded', block_count: 0, chunk_count: 0, error: null },
    { doc_id: 'b', filename: 'two.csv', format: 'csv', status: 'parsed', block_count: 8, chunk_count: 0, error: null },
  ])))

  render(<KnowledgeBase />)
  expect(await screen.findByText('已上传')).toBeTruthy()
  expect(screen.getByText('已解析')).toBeTruthy()
})
