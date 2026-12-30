import type { Locator } from './schema.ts'

export function position(where: Locator): string {
  const labels: string[] = []
  if (where.page_number) labels.push('第 ' + where.page_number + ' 页')
  if (where.page_range && where.page_range[0] !== where.page_range[1]) {
    labels.push('跨页 ' + where.page_range.join(' 至 '))
  }
  if (where.slide_number) labels.push('幻灯片 ' + where.slide_number)
  if (where.sheet_name) labels.push(where.sheet_name)
  if (where.row) labels.push('第 ' + where.row + ' 行')
  if (where.cell_range) labels.push(where.cell_range)
  if (where.paragraph_index != null) labels.push('第 ' + (where.paragraph_index + 1) + ' 段')
  if (!labels.length && where.block_index != null) labels.push('片段 ' + (where.block_index + 1))
  return labels.join(' · ') || '原文片段'
}
