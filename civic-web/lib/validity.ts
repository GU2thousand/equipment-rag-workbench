import type { Answer, DocumentSelection, Policy } from './schema.ts'

export function validityOn(doc: Pick<Policy, 'status' | 'effective_from' | 'effective_to'>, asOf: string) {
  if (doc.status === 'PENDING_REVIEW') return '待复核'
  if (!doc.effective_from) return '日期不全'
  if (asOf < doc.effective_from) return '尚未生效'
  if (doc.effective_to) return asOf > doc.effective_to ? '已到期' : '有效'
  return doc.status === 'ACTIVE' ? '有效' : '日期不全'
}

export function citationSelection(result: Answer, index: number, asOf: string): DocumentSelection | undefined {
  const target = result.citations[index]
  return target && { target, asOf: result.claims[index]?.effective_date ?? asOf }
}
