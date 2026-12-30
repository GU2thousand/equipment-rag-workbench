import { z } from 'zod'

const text = z.string()
const strings = z.array(text)
const count = z.int().nonnegative()
const index = z.int().positive()
const id = z.string().regex(/^\.*[\p{L}\p{Nd}_:-][\p{L}\p{Nd}_.:-]*$/u)
const documentId = id.brand<'DocumentId'>()
const blockId = id.brand<'BlockId'>()
const scores = z.record(text, z.number())

export const profile = z.object({ authenticated: z.literal(true), can_publish: z.boolean() })

const locator = z.object({
  page_number: index.nullish(),
  page_range: z.tuple([index, index]).nullish(),
  slide_number: index.nullish(),
  paragraph_index: count.nullish(),
  sheet_name: text.nullish(),
  row: index.nullish(),
  cell_range: text.nullish(),
  table_id: text.nullish(),
  row_id: text.nullish(),
  block_index: count.nullish(),
})

const identity = {
  document_id: documentId,
  title: text,
  document_number: text,
  document_version: text,
}
const policy = z.object({
  ...identity,
  document_family_id: id,
  domain: z.enum(['civic', 'equipment']),
  status: z.enum(['ACTIVE', 'EXPIRED', 'DEPRECATED', 'PENDING_REVIEW']),
  service_item: text,
  region: text,
  applicable_object: text,
  effective_from: z.iso.date().nullable(),
  effective_to: z.iso.date().nullable(),
  synthetic: z.boolean(),
  filename: text,
  publisher: text.optional(),
  visibility: z.enum(['public', 'restricted']).optional(),
  supersedes: documentId.nullish(),
})

export const catalog = z.object({ items: z.array(policy), total: count })
export const detail = z.object({
  document: policy,
  blocks: z.array(z.object({
    block_id: blockId,
    original_text: text,
    kind: text.optional(),
    locator,
    heading_path: strings,
    headers: strings.optional(),
    cells: strings.optional(),
    footnotes: strings.optional(),
  })),
})
export const submission = z.object({
  document: policy, blocks: count, needs_review: z.boolean(), warnings: strings, duplicate: z.boolean(),
})

const source = {
  document_id: documentId,
  block_id: blockId,
  locator,
  chunk_id: id,
}
const citation = z.object({ ...identity, ...source, citation_id: id, quote: text })
const candidate = z.object({
  ...source, title: text, score: z.number(), lanes: z.record(text, scores), rerank_score: z.number().nullable(),
  effective_dates: z.array(z.iso.date()).optional(),
})
const claim = z.object({
  claim_id: id,
  effective_date: z.iso.date().nullish(),
  citation_id: id,
  document_id: documentId,
  document_version: text,
  chunk_id: id,
  text,
})
const trace = {
  request_id: id,
  trace_id: id,
  run_id: id,
  status: z.enum(['answered', 'refused', 'clarify', 'system_error']),
  reason_code: text,
  timings_ms: scores,
  cache_status: text,
  degraded: strings,
}
export const traceReport = z.object({ ...trace, usage: z.record(text, z.union([z.number(), text])) })
export const answer = z.object({
  ...trace,
  answer: text,
  verified: z.boolean(),
  claims: z.array(claim),
  citations: z.array(citation),
  candidates: z.array(candidate),
  debug: z.object({
    variants: strings,
    intents: strings,
    exclusions: z.array(z.object({ reason: text, chunk_id: text.optional() })),
  }),
}).refine(result => {
  if (result.status !== 'answered') return !result.claims.length && !result.citations.length
  if (!result.verified || !result.claims.length || result.claims.length !== result.citations.length) return false
  return result.claims.every((item, index) => {
    const link = result.citations[index]
    return link && link.citation_id === item.citation_id && link.document_id === item.document_id &&
      link.document_version === item.document_version && link.chunk_id === item.chunk_id
  })
})

export const evaluation = z.object({
  mode: text,
  stages: z.array(z.object({
    stage: text,
    passed: count,
    total: count,
    pending: count,
    errors: count,
    recall5: z.number().nullable(),
    mrr5: z.number().nullable(),
    p95_ms: z.number().nullable(),
  })),
})

export type Policy = z.infer<typeof policy>
export type Detail = z.infer<typeof detail>
export type Locator = z.infer<typeof locator>
export type Submission = z.infer<typeof submission>
export type Answer = z.infer<typeof answer>
export type Source = Pick<z.infer<typeof citation>, 'document_id' | 'block_id' | 'locator'>
export type Target = Source | Pick<Policy, 'document_id'>
export type DocumentSelection = { target: Target, asOf: string }
export type OpenDocument = (selection: DocumentSelection) => void
export type Session = { token: string, canPublish: boolean, expire: () => void } | null
