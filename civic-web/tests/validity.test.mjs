import { test } from 'node:test'
import assert from 'node:assert/strict'
import { answer } from '../lib/schema.ts'
import { candidateDates, citationSelection, validityOn } from '../lib/validity.ts'

const term = { status: 'ACTIVE', effective_from: '2025-01-01', effective_to: '2025-01-31' }

test('debug dates stay bound to the cited chunk, document and available query dates', () => {
  const hit = { document_id: 'old', chunk_id: 'id' }
  const claims = [
    { ...hit, effective_date: '2024-02-29' },
    { ...hit, effective_date: '2024-02-29' },
    { ...hit, chunk_id: 'alternate', effective_date: '2024-02-15' },
    { ...hit, document_id: 'other', effective_date: '2026-10-01' },
  ]
  const fallback = '2026-10-01'
  assert.deepEqual(candidateDates({ claims }, hit, fallback), ['2024-02-29'])
  assert.deepEqual(candidateDates({ claims: [] }, { ...hit, effective_dates: ['2025-03-04'] }, fallback), ['2025-03-04'])
  assert.deepEqual(candidateDates({ claims: [] }, hit, fallback), [fallback])
  assert.deepEqual(candidateDates({ claims: [...claims, { ...hit, effective_date: '2024-01-02' }] }, hit, fallback),
    ['2024-02-29', '2024-01-02'])
})

test('published policies are not necessarily in force on the query date', () => {
  assert.equal(validityOn(term, '2026-10-01'), '已到期')
  const future = { ...term, effective_from: '2027-01-01', effective_to: null }
  assert.equal(validityOn(future, '2026-10-01'), '尚未生效')
  assert.equal(validityOn(future, '2027-01-01'), '有效')
  assert.equal(validityOn(future, '2030-07-15'), '有效')
})

test('historical dates include the first and last days even for retired versions', () => {
  for (const status of ['ACTIVE', 'DEPRECATED', 'EXPIRED']) {
    const policy = { ...term, status }
    assert.equal(validityOn(policy, '2024-12-31'), '尚未生效')
    assert.equal(validityOn(policy, '2025-01-01'), '有效')
    assert.equal(validityOn(policy, '2025-01-31'), '有效')
    assert.equal(validityOn(policy, '2025-02-01'), '已到期')
  }
})

test('pending or incomplete civic policies cannot claim validity', () => {
  assert.equal(validityOn({ ...term, status: 'PENDING_REVIEW' }, '2025-01-15'), '待复核')
  assert.equal(validityOn({ ...term, effective_from: null }, '2025-01-15'), '日期不全')
  for (const status of ['DEPRECATED', 'EXPIRED']) {
    assert.equal(validityOn({ ...term, status, effective_to: null }, '2025-01-15'), '日期不全')
  }
})

test('each verified citation retains its own policy date in a comparison', () => {
  const dates = ['2025-01-31', '2026-10-01', null]
  const links = dates.map((_, i) => ({
    document_id: 'doc-' + i, document_version: 'v' + i, chunk_id: 'chunk-' + i, citation_id: 'c' + i,
  }))
  const result = answer.parse({
    request_id: 'req', trace_id: 'trace', run_id: 'run', status: 'answered', verified: true,
    answer: '对照', reason_code: 'OK', timings_ms: {}, cache_status: 'miss', degraded: [], candidates: [],
    debug: { variants: [], intents: [], exclusions: [] },
    claims: links.map((link, i) => ({ ...link, claim_id: 'f' + i, text: '依据', effective_date: dates[i] })),
    citations: links.map((link, i) => ({
      ...link, title: '示例', document_number: '示例文号', block_id: 'b' + i, locator: {}, quote: '依据',
    })),
  })
  const selections = dates.map((_, i) => citationSelection(result, i, '2025-06-30'))
  assert.deepEqual(selections.map(s => [s.target.block_id, s.asOf]), [
    ['b0', '2025-01-31'], ['b1', '2026-10-01'], ['b2', '2025-06-30'],
  ])
})
