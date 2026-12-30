import { randomUUID } from 'node:crypto'
import { readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test as base } from '@playwright/test'
import { baseURL, compareLanding } from './browser.mjs'

const output = process.env.CIVIC_BROWSER_RUN
const test = base.extend({
  page: async ({ page }, use, info) => {
    const invalid = info.tags.includes('@invalid-login')
    const interrupted = info.tags.includes('@offline')
    const issues = []
    const counts = { responses: 0, api: 0, rejectedLogin: 0, interrupted: 0, warnings: 0, expectedConsole: 0 }
    await page.route(url => /^https?:$/.test(url.protocol) && url.origin !== baseURL,
      route => route.abort('accessdenied'))
    page.on('pageerror', () => issues.push('uncaught page exception'))
    page.on('console', message => {
      if (message.type() === 'warning') counts.warnings++
      if (message.type() !== 'error') return
      const url = message.location().url
      const login = invalid && url === baseURL + '/v1/me' && /\b401\b/.test(message.text())
      const offline = interrupted && url === baseURL + '/v1/ask/stream'
        && message.text().includes('ERR_INTERNET_DISCONNECTED')
      if ((login || offline) && message.text().startsWith('Failed to load resource:')) counts.expectedConsole++
      else issues.push('console error')
    })
    page.on('requestfailed', request => {
      if (interrupted && request.url() === baseURL + '/v1/ask/stream'
        && request.failure()?.errorText === 'net::ERR_INTERNET_DISCONNECTED') counts.interrupted++
      else issues.push('failed ' + request.resourceType())
    })
    page.on('response', response => {
      counts.responses++
      const path = new URL(response.url()).pathname
      const status = response.status()
      if (path.startsWith('/v1/')) {
        counts.api++
        const cache = response.headers()['cache-control'] || ''
        if (!cache.includes('private') || !cache.includes('no-store')) issues.push('cacheable API')
      }
      if (invalid && path === '/v1/me' && status === 401) counts.rejectedLogin++
      else if (status >= 400) issues.push('HTTP ' + status + ' ' + response.request().resourceType())
    })
    await use(page)
    const project = info.project.name
    if (counts.rejectedLogin !== Number(invalid)) issues.push('wrong number of login rejections')
    if (counts.interrupted !== Number(interrupted)) issues.push('wrong number of interruptions')
    if (counts.expectedConsole > counts.rejectedLogin + counts.interrupted) issues.push('repeated console errors')
    const status = issues.length ? 'failed' : info.status
    const entry = { project, title: info.title, status, counts, issues }
    await writeFile(join(output, project + '-' + info.testId + '.json'), JSON.stringify(entry) + '\n')
    expect(issues).toEqual([])
  },
})

const button = (root, name) => root.getByRole('button', { name, exact: true })
const field = (root, name) => root.getByLabel(name, { exact: true })
const combo = (root, name) => root.getByRole('combobox', { name, exact: true })
const reader = page => page.getByRole('dialog', { name: '政策详情' })

async function checkWidth(page) {
  const overflow = await page.evaluate(() => [document.documentElement, ...document.querySelectorAll('dialog[open]')]
    .map(node => node.scrollWidth - node.clientWidth))
  expect(Math.max(...overflow)).toBeLessThanOrEqual(1)
}

async function capture(page, name) {
  await checkWidth(page)
  await expect(page.locator('header')).toContainText('公开访问')
  const path = join(output, test.info().project.name + '-' + name + '.png')
  await page.screenshot({ path, fullPage: !await reader(page).isVisible(), animations: 'disabled' })
}

async function download(page) {
  const pending = page.waitForEvent('download')
  await button(reader(page), '下载原件').click()
  const file = await pending
  expect(await file.failure()).toBeNull()
  return readFile(await file.path())
}

test('public ISR and SSR show the same visible landing page with distinct cache policies', async ({ page }) => {
  await compareLanding(page)
  await expect(button(page, '上传文档')).toHaveCount(0)
  await capture(page, 'landing')
})

async function signIn(page, token, status = 200) {
  if (!token) throw new Error('Both synthetic test tokens are required')
  await button(page, '身份验证').click()
  const dialog = page.getByRole('dialog', { name: '身份验证' })
  const password = field(dialog, '访问令牌')
  await expect(password).toHaveAttribute('type', 'password')
  await password.focus()
  await page.keyboard.insertText(token)
  const response = page.waitForResponse('**/v1/me')
  await button(dialog, '验证并登录').click()
  expect((await response).status()).toBe(status)
  if (status === 200) {
    await expect(button(page, '退出登录')).toBeVisible()
    const persisted = await page.evaluate(() => localStorage.length + sessionStorage.length)
    expect(persisted).toBe(0)
    expect((await page.context().cookies()).length).toBe(0)
  }
}

test('invalid credentials produce a visible error without granting access', {
  tag: '@invalid-login',
}, async ({ page }) => {
  await page.goto('/')
  await signIn(page, randomUUID(), 401)
  await expect(page.getByRole('dialog', { name: '身份验证' }).getByRole('alert')).toContainText('令牌无效')
  await checkWidth(page)
  await page.keyboard.press('Escape')
  await expect(button(page, '身份验证')).toBeVisible()
  await expect(button(page, '上传文档')).toHaveCount(0)
})

test('publisher uploads and reads restricted text, anonymous and out-of-region staff cannot', async ({ page }) => {
  const key = 'civice2e-' + test.info().project.name
  const title = '云溪区临时书展测试指南' + key
  const content = '临时书展首次申请须提交场地平面图。合成上传测试 ' + key
  const buffer = Buffer.from(content)
  await page.goto('/')
  await signIn(page, process.env.CIVIC_PUBLISH_TOKEN)
  await button(page, '上传文档').click()
  await field(page, '选择文件').setInputFiles({ name: 'demo.txt', mimeType: 'text/plain', buffer })
  await field(page, '标题').fill(title)
  await field(page, '文号').fill('岚测〔2026〕' + key + '号')
  await field(page, '版本号').fill('v1')
  await field(page, '政策系列编号').fill('demo-' + key)
  await field(page, '办理事项').fill('临时书展' + key)
  await expect(combo(page, '所属地区')).toHaveValue('云溪区')
  await expect(field(page, '允许公开访问')).not.toBeChecked()
  await checkWidth(page)
  const posted = page.waitForResponse(r => r.url() === baseURL + '/v1/documents' && r.request().method() === 'POST')
  await button(page, '上传并解析').click()
  const upload = await posted
  expect(upload.status()).toBe(200)
  const parsed = await upload.json()
  expect(parsed.document.visibility).toBe('restricted')
  expect(parsed.document.synthetic).toBe(true)
  expect(parsed.blocks).toBeGreaterThan(0)
  expect(parsed.needs_review).toBe(false)
  await expect(page.getByRole('heading', { name: '解析完成' })).toBeVisible()
  await button(page, '查看解析结果').click()
  await expect(reader(page)).toContainText(content)
  await checkWidth(page)
  expect((await download(page)).equals(buffer)).toBe(true)
  await button(reader(page), '关闭').click()
  await button(page, '政策检索').click()
  const own = await search(page, title)
  expect(own.items.map(doc => doc.document_id)).toEqual([parsed.document.document_id])
  await expect(page.getByRole('button', { name: new RegExp(title) })).toBeVisible()
  await button(page, '退出登录').click()
  await expect(page.locator('body')).not.toContainText(title)
  const path = '/v1/documents/' + encodeURIComponent(parsed.document.document_id)
  for (const token of [null, process.env.CIVIC_STAFF_TOKEN]) {
    if (token !== null) await signIn(page, token)
    await expect(button(page, '上传文档')).toHaveCount(0)
    await button(page, '政策检索').click()
    const matches = await search(page, title)
    expect(matches.total).toBe(0)
    await expect(page.getByRole('button', { name: new RegExp(title) })).toHaveCount(0)
    const headers = token ? { Authorization: 'Bearer ' + token } : {}
    for (const suffix of ['', '/original']) {
      const denied = await page.request.get(path + suffix, { headers, maxRedirects: 0 })
      expect(denied.status()).toBe(404)
    }
  }
  await page.reload()
  await expect(button(page, '身份验证')).toBeVisible()
})

const policy = '云溪区社区书屋资助办理指南'
const question = '云溪区社会组织首次申请社区书屋资助需要哪些材料？'

async function search(page, term) {
  await expect(page.getByRole('region', { name: '检索结果' })).toBeVisible()
  await field(page, '关键词').fill(term)
  const pending = page.waitForResponse(response => {
    const url = new URL(response.url())
    return url.pathname === '/v1/documents' && url.searchParams.get('search') === term
  })
  await button(page, '搜索').click()
  const response = await pending
  expect(response.status()).toBe(200)
  const found = await response.json()
  if (!found.total) await expect(page.getByRole('heading', { name: '没有找到相关政策' })).toBeVisible()
  return found
}

test('search, inspect superseded and current versions, and show empty results', async ({ page }) => {
  await page.goto('/')
  await button(page, '政策检索').click()
  const listed = await search(page, policy)
  expect(listed.items.map(row => row.document_version)).toEqual(['v2'])
  const rows = page.getByRole('region', { name: '检索结果' }).getByRole('button')
  await expect(rows).toHaveCount(1)
  await expect(rows).toContainText('岚服〔2025〕1号')
  const version = combo(page, '政策版本')
  await version.selectOption('history')
  await expect(rows).toContainText('岚服〔2024〕1号')
  await expect(rows).toContainText('v1')
  await expect(rows).toContainText('v1 · 已到期')
  await rows.click()
  await expect(reader(page)).toContainText('v1 · 已到期')
  await expect(reader(page)).toContainText('2025-06-30')
  await expect(reader(page)).toContainText('藏书目录')
  await button(reader(page), '关闭').click()
  await version.selectOption('all')
  await expect(rows).toHaveCount(2)
  await capture(page, 'versions')
  await version.selectOption('current')
  await expect(rows).toHaveCount(1)
  await expect(rows).toContainText('v2')
  await field(page, '查询日期').fill('2025-06-30')
  await button(page, '搜索').click()
  await expect(rows).toContainText('v1')
  await expect(rows).toContainText('v1 · 有效')
  await rows.click()
  await expect(reader(page)).toContainText('v1 · 有效')
  await expect(reader(page).getByText('2025-06-30', { exact: true })).toBeVisible()
  await button(reader(page), '关闭').click()
  await field(page, '查询日期').fill('2025-07-01')
  await button(page, '搜索').click()
  await expect(rows).toContainText('v2 · 有效')
  const empty = await search(page, '合成资料无匹配标题' + randomUUID())
  expect(empty.total).toBe(0)
  await checkWidth(page)
})

async function submit(page, status) {
  const pending = page.waitForResponse('**/v1/ask/stream')
  await button(page, '提交问题').click()
  const response = await pending
  expect(response.status()).toBe(200)
  expect(response.headers()['content-type']).toMatch(/^text\/event-stream/)
  const events = (await response.text()).trim().split(/\r?\n\r?\n/).map(record => {
    const lines = record.split(/\r?\n/)
    const name = lines.find(line => line.startsWith('event:')).slice(6).trim()
    const data = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5))
    return { name, data: JSON.parse(data.join('\n')) }
  })
  expect(events[0].name).toBe('meta')
  expect(events.at(-1).name).toBe('final')
  const final = events.at(-1).data
  const deltas = events.slice(1, -1)
  expect(deltas.length).toBeGreaterThan(0)
  expect(deltas.every(item => item.name === 'delta' && item.data.text)).toBe(true)
  expect(deltas.map(item => item.data.text).join('')).toBe(final.answer)
  expect(events[0].data.request_id).toBe(final.request_id)
  expect(final.status).toBe(status)
  const result = page.getByRole('region', { name: '问答结果' })
  await expect(result).toHaveAttribute('data-status', status)
  if (status !== 'answered') {
    expect(final.citations).toEqual([])
    await expect(result.getByRole('button', { name: /^查看原文/ })).toHaveCount(0)
    await expect(result).toContainText(final.answer)
  }
  return final
}

test('example streams a verified answer and opens its source at the cited page', async ({ page }) => {
  await page.goto('/')
  const input = field(page, '咨询问题')
  await expect(button(page, '提交问题')).toBeDisabled()
  await page.getByRole('button', { name: /申请材料.*社区书屋资助/ }).click()
  await expect(input).toHaveValue(question)
  const gate = Promise.withResolvers()
  await page.route('**/v1/ask/stream', async route => {
    await gate.promise
    await route.continue()
  }, { times: 1 })
  const response = submit(page, 'answered')
  try {
    await expect(page.getByRole('status')).toContainText('正在检索政策')
    await expect(input).toBeDisabled()
    await expect(button(page, '停止')).toBeVisible()
    await capture(page, 'loading')
  } finally {
    gate.resolve()
  }
  const final = await response
  expect(final.verified).toBe(true)
  expect(final.answer).toContain('开馆排班表')
  const index = final.citations.findIndex(source => source.title === policy
    && source.document_version === 'v2' && source.locator.page_number === 1
    && source.quote.includes('开馆排班表'))
  expect(index).toBeGreaterThanOrEqual(0)
  const result = page.getByRole('region', { name: '问答结果' })
  await expect(result.getByRole('heading', { name: '政策解答' })).toBeVisible()
  await expect(result.getByText('引用已核验')).toBeVisible()
  await expect(result).toContainText('开馆排班表')
  await capture(page, 'answer')
  await result.getByText('检索调试', { exact: true }).click()
  await expect(result.getByText(final.trace_id, { exact: true })).toBeVisible()
  await expect(result.getByRole('heading', { name: /^候选片段/ })).toBeVisible()
  await checkWidth(page)
  const source = result.getByRole('button', { name: /^查看原文/ }).nth(index)
  await expect(source).toContainText('第 1 页')
  await source.click()
  const dialog = reader(page)
  await expect(dialog).toContainText('岚服〔2025〕1号')
  const selected = dialog.locator('[data-selected=true]')
  await expect(selected).toContainText('开馆排班表')
  await expect(selected).toContainText('第 1 页')
  await expect(selected).toBeInViewport()
  await capture(page, 'citation')
  await combo(dialog, '跳转页码').selectOption({ label: '第 2 页' })
  await expect(dialog.locator('article:focus')).toContainText('第 2 页')
  await expect(dialog.locator('article:focus')).toBeInViewport()
  expect((await download(page)).subarray(0, 5).toString()).toBe('%PDF-')
  await button(dialog, '关闭').click()
  await expect(dialog).toHaveCount(0)
})

test('a comparison opens both citations at their own effective dates', async ({ page }) => {
  await page.goto('/')
  await field(page, '咨询问题').fill('比较2024年和2026年' + question)
  const answer = await submit(page, 'answered')
  expect(answer.verified).toBe(true)
  const sources = page.getByRole('region', { name: '问答结果' }).getByRole('button', { name: /^查看原文/ })
  await page.getByText('检索调试', { exact: true }).click()
  for (const [version, day] of [['v1', '2024-01-01'], ['v2', '2026-01-01']]) {
    const index = answer.citations.findIndex(c => c.title === policy && c.document_version === version)
    expect(index).toBeGreaterThanOrEqual(0)
    expect(answer.claims[index].effective_date).toBe(day)
    await sources.nth(index).click()
    const dialog = reader(page)
    await expect(dialog).toContainText(version + ' · 有效')
    await expect(dialog.getByText(day, { exact: true })).toBeVisible()
    await expect(dialog.locator('[data-selected=true]')).toBeInViewport()
    await capture(page, 'comparison-' + version)
    await button(dialog, '关闭').click()
    const candidates = page.getByRole('button').filter({ hasText: policy }).filter({ hasText: day })
    await candidates.first().click()
    await expect(dialog).toContainText(version + ' · 有效')
    await expect(dialog.getByText(day, { exact: true })).toBeVisible()
    await button(dialog, '关闭').click()
  }
})

test('repeating a comparison keeps dated evidence without inventing cached rankings', async ({ page }) => {
  await page.goto('/')
  await field(page, '咨询问题').fill('比较2024年和2026年' + question)
  const first = await submit(page, 'answered')
  const again = await submit(page, 'answered')
  expect(again.request_id).not.toBe(first.request_id)
  expect(again.citations).toEqual(first.citations)
  expect(again.cache_status).toBe(first.cache_status === 'disabled' ? 'disabled' : 'hit')
  const debug = page.locator('details.debug')
  await debug.getByText('检索调试', { exact: true }).click()
  if (again.cache_status === 'hit') {
    expect(again.candidates).toEqual([])
    await expect(debug).toContainText('缓存命中，已重新核验引用')
    await expect(debug).not.toContainText('融合分')
  } else {
    expect(again.candidates.length).toBeGreaterThan(0)
    await expect(debug).toContainText('融合分')
  }
  for (const [day, version] of [['2024-01-01', 'v1'], ['2026-01-01', 'v2']]) {
    const row = debug.getByRole('button').filter({ hasText: policy }).filter({ hasText: day }).first()
    await expect(row).toBeVisible()
    await row.click()
    await expect(reader(page)).toContainText(version + ' · 有效')
    await expect(reader(page).getByText(day, { exact: true })).toBeVisible()
    await expect(reader(page).locator('[data-selected=true]')).toBeInViewport()
    await button(reader(page), '关闭').click()
  }
  await checkWidth(page)
})

test('missing region prompts clarification and the supplied region resolves it', async ({ page }) => {
  await page.goto('/')
  await field(page, '咨询问题').fill('社会组织首次申请社区书屋资助需要哪些材料？')
  const final = await submit(page, 'clarify')
  expect(final.reason_code).toBe('MISSING_REGION')
  await expect(page.getByRole('heading', { name: '请补充信息' })).toBeVisible()
  await capture(page, 'clarify')
  await button(page, '补充咨询条件').click()
  await combo(page, '咨询地区').selectOption('云溪区')
  const answered = await submit(page, 'answered')
  expect(answered.answer).toContain('开馆排班表')
  await expect(page.getByRole('heading', { name: '政策解答' })).toBeVisible()
})

test('unknown source refuses without inventing a citation', async ({ page }) => {
  await page.goto('/')
  await field(page, '咨询问题').fill('根据《火星航线通勤资助办法》，首次申请需要哪些材料？')
  const final = await submit(page, 'refused')
  expect(final.reason_code).toBe('UNCOVERED')
  await expect(page.getByRole('heading', { name: '暂无法作答' })).toBeVisible()
  await capture(page, 'refusal')
})

test('evaluation shows all five published stages with their original denominators', async ({ page }) => {
  await page.goto('/')
  const pending = page.waitForResponse('**/v1/evaluation')
  await button(page, '评测结果').click()
  const summary = await (await pending).json()
  expect(summary.mode).toMatch(/^offline-synthetic-(dev|test)$/)
  expect(summary.stages.map(row => row.stage)).toEqual(['S0', 'S1', 'S2', 'S3', 'S4'])
  const panel = page.getByRole('region', { name: '阶段评测' })
  await expect(panel).toContainText(summary.mode)
  for (const row of summary.stages) {
    expect(row.total).toBe(summary.mode === 'offline-synthetic-dev' ? 80 : 160)
    const article = panel.getByRole('article').filter({ hasText: row.stage })
    await expect(article).toContainText('通过 ' + row.passed + ' / ' + row.total)
    await expect(article).toContainText((100 * row.passed / row.total).toFixed(1) + '%')
    await expect(article).toContainText('Recall@5')
    await expect(article).toContainText('MRR@5')
  }
  await capture(page, 'evaluation')
})

test('interrupted request shows an error and retries against the real server', {
  tag: '@offline',
}, async ({ page }) => {
  await page.goto('/')
  await field(page, '咨询问题').fill(question)
  await page.route('**/v1/ask/stream', route => route.abort('internetdisconnected'), { times: 1 })
  await button(page, '提交问题').click()
  await expect(page.getByRole('main').getByRole('alert')).toContainText('未能收到完整结果')
  await capture(page, 'offline')
  await expect(field(page, '咨询问题')).toHaveValue(question)
  const final = await submit(page, 'answered')
  expect(final.answer).toContain('开馆排班表')
  await expect(page.getByRole('heading', { name: '政策解答' })).toBeVisible()
})
