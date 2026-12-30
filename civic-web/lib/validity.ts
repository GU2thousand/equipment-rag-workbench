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

export function candidateDates(result: Answer, hit: Answer['candidates'][number], asOf: string): string[] {
  const dates = new Set<string>()
  for (const claim of result.claims) {
    if (claim.chunk_id === hit.chunk_id && claim.document_id === hit.document_id && claim.effective_date) {
      dates.add(claim.effective_date)
    }
  }
  if (dates.size) return [...dates]
  return hit.effective_dates?.length ? [...new Set(hit.effective_dates)] : [asOf]
}
