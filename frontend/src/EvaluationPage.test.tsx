// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, test } from 'vitest'
import { MetricCell, filterCases } from './EvaluationPage'

afterEach(cleanup)

test('shows the reviewed denominator and pending count', () => {
  render(<MetricCell metric={{ value: 0.4, n: 5, total: 20, pending: 15 }} />)
  expect(screen.getByText('5/20')).toBeTruthy()
  expect(screen.getByText('待复核 15')).toBeTruthy()
})

test('regression filter keeps only regression cases', () => {
  const rows = [{ change: 'gain' }, { change: 'regression' }, { change: 'pending' }]
  expect(filterCases(rows, 'regression')).toEqual([rows[1]])
})
