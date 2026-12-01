import { expect, test } from 'vitest'
import { allowedMarkers, applyDraft } from './answering'

test('only validated citation IDs become markers', () => {
  expect(allowedMarkers('结果 [c1] [c9]', ['c1'])).toEqual(['c1'])
})

test('stopped requests ignore late drafts', () => {
  expect(applyDraft('partial', 'late', 'stopped')).toBe('partial')
  expect(applyDraft('partial', 'next', 'streaming')).toBe('partialnext')
})
